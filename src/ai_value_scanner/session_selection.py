"""Build canonical StockDecisions from a point-in-time session cross-section."""

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from .config import ScanConfig
from .decision.discovery import TICKER_PATTERN
from .decision.integrated import build_stock_decisions, select_weekly_attention
from .decision.model import ActionState, EntryState, QualityGrade, StockDecision
from .decision.review import issuer_cik
from .features.peer_valuation import compute_peer_relative_valuation
from .features.valuation import compute_current_valuation, compute_historical_valuation_percentile
from .fundamentals.accounting import finite_number
from .market_calendar import latest_completed_session
from .market_data import SIP_PUBLICATION_DELAY
from .research.session_baseline import DATASET_CLOCK, RESEARCH_SCOPES, session_config_sha256, validate_research_baseline
from .research.short_research_v1 import ShortResearchResult, unavailable_short_research_result
from .scanner import extract_close_history_from_bars, parse_history_pairs, price_dimension_from_bars
from .session_auction import auction_prints
from .session_capture import load_market_archive
from .session_context import attach_session_reviews, followed_session_rows, session_downside_scope, session_short_research
from .session_enrichment_cache import ENRICHMENT_CACHE_VERSION
from .session_discovery import DEFAULT_THRESHOLDS, DiscoveryThresholds
from .session_phase_handoff import compatible_security_ids, validate_phase_handoff
from .session_medium import session_peer_movements
from .session_replay import _replay_loaded_discovery, _time
from .session_topics import completed_topic_returns, recalculate_session_topics, topic_capture_scope
from .session_trigger_history import _replay_loaded_first_triggers
from .session_volume_catalog import validate_frozen_volume_input
from .swing.setups import completed_sip_bars, factor_between, split_factors

SESSION_SELECTION_VERSION = "session_selection_v1"
VALUATION_FIELDS = (
    "shares_outstanding", "total_debt", "cash_and_equivalents", "revenue", "adjusted_net_income",
    "net_income", "adjusted_ebit", "ebit", "free_cash_flow",
)


@dataclass(frozen=True)
class SessionSelection:
    market: dict
    input_sha256: str
    universe_mode: str
    attention_cap: int
    decisions: tuple[StockDecision, ...]
    shortlist: tuple[StockDecision, ...]
    coverage: dict[str, str]
    origins: dict[str, str]
    admission: dict[str, str]
    baseline_session: str | None
    baseline_symbols: tuple[str, ...]
    repriced_baseline: tuple[StockDecision, ...]
    risk_cards: dict
    review_status: dict
    short_research: ShortResearchResult
    followed: list[dict]
    followed_issue: str | None
    official_topics: dict
    trigger_history: dict | None = None
    discovery_comparison: dict | None = None
    baseline_evidence: dict | None = None
    enrichment_receipt: dict | None = None
    volume_input: dict | None = None
    phase_handoff: dict | None = None
    downside_scope: dict | None = None
    session_topics: dict | None = None


def _known(record: dict, available: datetime) -> bool:
    return bool(record.get("source") and record.get("available_at_utc")
                and _time(record["available_at_utc"]) <= available)


def _history(
    record: dict, *, closed_through: date, session: date, available: datetime, lookback: int,
) -> tuple[list[dict], dict] | None:
    if record.get("feed") != "sip" or not _known(record, available) or "splits" not in record:
        return None
    # No stored later revision or duplicate can leak into the completed history.
    raw = record.get("bars", [])
    splits = split_factors(record["splits"], through=session)
    start = closed_through - timedelta(days=lookback)
    verified = [bar for bar in completed_sip_bars(raw, closed_through, splits=record["splits"])
                if bar.session >= start]
    if not verified or verified[-1].session != closed_through:
        return None
    extra = factor_between(splits, closed_through, session)
    adjusted = [{"t": bar.session.isoformat(), "c": bar.close * extra, "h": bar.high * extra,
                 "l": bar.low * extra, "v": bar.volume / extra} for bar in verified]
    return adjusted, splits


def _market_features(price: float, bars: list[dict], session: date) -> dict:
    features = price_dimension_from_bars(price, bars)
    if bars[-1]["t"] != session.isoformat():
        # Only momentum needs an index for the nascent session. The new
        # quote contributes neither a daily H/L, volatility sample nor volume.
        provisional = price_dimension_from_bars(price, [*bars, {"t": session.isoformat(), "c": price}])
        for key in ("return_20d", "return_60d"):
            features[key] = provisional[key]
    return features


def _filing_metrics(filing: dict, *, cik: str, available: datetime, session: date, splits: dict) -> dict | None:
    if (not _known(filing, available) or not filing.get("accession")
            or cik != issuer_cik(filing.get("cik"))):
        return None
    filed = date.fromisoformat(filing["filing_date"])
    metrics = dict(filing["metrics"])
    if filed > session or metrics.get("fundamental_facts_cover_latest_periodic") is not True:
        return None
    for key in VALUATION_FIELDS:
        metrics[key] = finite_number(metrics.get(key))
    shares_date = metrics.get("shares_asof_end")
    if metrics["shares_outstanding"] and shares_date:
        base = date.fromisoformat(shares_date)
        if base > filed:
            return None
        shares = finite_number(metrics["shares_outstanding"] / factor_between(splits, base, session))
        if shares is None:
            return None
        metrics["shares_outstanding"] = shares
    elif splits:
        metrics["shares_outstanding"] = None
        metrics["shares_stale"] = True
    metrics["fundamental_data_asof"] = filed.isoformat()
    metrics["fundamental_latest_periodic_accession"] = filing["accession"]
    metrics["cik"] = cik
    return metrics


def _valuation_history(row: dict, history: dict, *, closed_through: date, config: ScanConfig) -> dict:
    # Raw cash share history and raw closes must stay in their original
    # share basis. An adjusted live share count is not a fallback for old dates.
    raw_bars = [bar for bar in history["bars"] if str(bar["t"])[:10] <= closed_through.isoformat()]
    closes = extract_close_history_from_bars(raw_bars)
    shares = parse_history_pairs(row.get("shares_history_json"))
    metrics = {}
    for prefix, numerator in (("ps", "revenue"), ("pe", "net_income")):
        percentile, count = compute_historical_valuation_percentile(
            current_multiple=finite_number(row[prefix]), closes=closes,
            denominator_history=parse_history_pairs(row.get(f"{numerator}_ttm_history_json")),
            shares_history=shares, current_shares=None,
            window_days=config.own_history_valuation_window_days, min_observations=3,
        )
        metrics[f"{prefix}_hist_percentile"] = percentile
        metrics[f"{prefix}_hist_observation_count"] = count
    return metrics


def build_session_selection(
    market_path: Path, input_path: Path, config: ScanConfig, *,
    delay_seconds: int, cap: int = 15, capture_clock: bool = False,
    discovery_version: str = "v1", prior_market_path: Path | None = None,
    auto_prior_market: bool = False,
    thresholds: DiscoveryThresholds = DEFAULT_THRESHOLDS,
    include_observations: bool = False,
) -> SessionSelection:
    if not 1 <= cap <= 15:
        raise ValueError("session attention cap must be between 1 and 15")
    data_bytes = input_path.read_bytes()
    dataset = json.loads(data_bytes)
    if not isinstance(dataset, dict) or dataset.get("schema_version") != 1:
        raise ValueError("unsupported session cross-section input")
    scoped_security_ids = (
        {symbol: identity["security_id"] for symbol, identity in dataset["universe"]["symbols"].items()}
        if dataset.get("scope_plan_sha256") else None
    )
    raw_market, archive = load_market_archive(market_path)
    opening = {}
    diagnostic_opening = {} if include_observations else None
    market, normalized = _replay_loaded_discovery(
        raw_market, archive, delay_seconds=delay_seconds, input_basis=dataset["price_basis"],
        volume_history=dataset.get("volume_history"), capture_clock=capture_clock, scoped_security_ids=scoped_security_ids,
        discovery_version=discovery_version, prior_market_path=prior_market_path, daily_history=dataset["daily_history"],
        auto_prior_from=market_path if auto_prior_market else None,
        thresholds=thresholds, opening=opening, diagnostic_opening=diagnostic_opening,
        securities=dataset["universe"]["symbols"],
    )
    if dataset.get("market_archive_sha256", market["input_sha256"]) != market["input_sha256"]:
        raise ValueError("market archive differs from the frozen cross-section reference")
    if (market.get("frozen_universe_sha256")
            and market["frozen_universe_sha256"] != dataset.get("universe_source_sha256")):
        raise ValueError("market archive and enrichment use different frozen universes")
    if market.get("scope_plan_sha256") != dataset.get("scope_plan_sha256"):
        raise ValueError("market archive and enrichment use different frozen research scopes")
    session = date.fromisoformat(market["trade_date"])
    cutoff = _time(market["cutoff_utc"])
    available = _time(market["available_at_utc"])
    volume_input = dataset.get("volume_input")
    if volume_input is not None:
        validate_frozen_volume_input(volume_input, market, active=dataset.get("volume_history"),
                                     prior=dataset.get("volume_history_by_clock"))
    enrichment = dataset.get("enrichment_receipt")
    if enrichment is not None and (
        not capture_clock or not isinstance(enrichment, dict)
        or enrichment.get("contract") != ENRICHMENT_CACHE_VERSION
        or _time(enrichment.get("market_receive_cutoff_utc")) != available
    ):
        raise ValueError("enrichment receipt differs from the captured market clock")
    closed_through = latest_completed_session(min(cutoff, available - SIP_PUBLICATION_DELAY))
    if not _known(dataset["universe"], available):
        raise ValueError("universe was not known at the decision clock")
    symbols = dataset["universe"]["symbols"]
    if any(not TICKER_PATTERN.fullmatch(symbol) for symbol in symbols):
        raise ValueError("invalid symbol in frozen universe")
    if market.get("frozen_universe_sha256"):
        captured_names = {row["symbol"] for row in market["rows"]}
        ids = archive["history"].get("security_ids") or {}
        if set(ids) != captured_names or any(
            not identity or identity != symbols.get(symbol, {}).get("security_id") for symbol, identity in ids.items()
        ):
            raise ValueError("captured market identity differs from the frozen security universe")
    phase_handoff = dataset.get("prior_phase_handoff")
    if phase_handoff is not None:
        validate_phase_handoff(phase_handoff, market, compatible_security_ids(archive["history"], symbols))
    baseline = dataset.get("official_baseline") or {}
    if baseline and (not _known(baseline, available) or date.fromisoformat(baseline["trade_date"]) > closed_through):
        raise ValueError("official comparison snapshot was not available")
    baseline_evidence = baseline.get("baseline_evidence")
    if dataset.get("mode") in RESEARCH_SCOPES:
        generated = validate_research_baseline(baseline_evidence, scope=dataset["mode"], asof=available)
        if (capture_clock or not market.get("scope_plan_sha256")
                or generated != _time(baseline["available_at_utc"])
                or baseline_evidence["manifest_sha256"] != baseline.get("manifest_sha256")):
            raise ValueError("reconstructed comparison must use the matching historical scope")
        if baseline_evidence["clock"] == DATASET_CLOCK:
            if (baseline_evidence["signal_date"] != baseline["trade_date"]
                    or any(issuer_cik(item.get("cik")) != issuer_cik(baseline.get("universe", {}).get(symbol))
                           for symbol, item in symbols.items())):
                raise ValueError("frozen dataset scope cannot contain outside-pool securities")
            effective = session_config_sha256(config)
            if effective != baseline.get("effective_config_sha256"):
                raise ValueError("session config differs from frozen dataset enrichment")
            baseline_evidence = {**baseline_evidence, "effective_config_sha256": effective}
    elif baseline_evidence is not None:
        raise ValueError("reconstructed comparison evidence cannot be used in an ordinary snapshot")
    prior_pool = baseline.get("universe", {})
    baseline_symbols = tuple(baseline.get("daily_symbols", ()))
    if (any(not TICKER_PATTERN.fullmatch(symbol) for symbol in baseline_symbols)
            or len(set(baseline_symbols)) != len(baseline_symbols)
            or any(symbol not in prior_pool for symbol in baseline_symbols)):
        raise ValueError("official baseline contains invalid, duplicate or unbound symbols")
    prior_list = set(baseline_symbols)
    price_history = dataset["daily_history"]
    benchmark_history = _history(price_history.get("QQQ", {}), closed_through=closed_through,
                                 session=session, available=available, lookback=config.price_lookback_days)
    benchmark_quote = market["benchmark_quote"]
    qqq = (_market_features(benchmark_quote["price"], benchmark_history[0], session)
           if benchmark_quote and benchmark_history else {})
    qqq_return = qqq.get("return_60d")
    benchmark_trend = qqq.get("price_to_sma200")
    discovery = {row["symbol"]: row for row in market["rows"]}
    if discovery_version == "v2":
        market["peer_movements"] = session_peer_movements(dataset, market["rows"], available, feed=market["feed"])
    try:
        theme_scores, theme_scope = topic_capture_scope(dataset["universe"], archive, dataset.get("universe_source_sha256"))
    except (KeyError, AttributeError, TypeError, ValueError):
        theme_scores, theme_scope = pd.DataFrame(columns=["symbol"]), {
            "complete_capture": False, "theme_names": 0, "matched_capture": 0, "feed": market["feed"],
        }
    topic_names = set(theme_scores["symbol"]) if theme_scope["complete_capture"] else set()
    topic_price_checks, topic_completed_returns = {}, {}
    downside_scope = (session_downside_scope(dataset, market, archive)
                      if config.enable_short_research else None)
    use_short = bool(downside_scope and downside_scope["complete"] and market["feed"] == "sip"
                     and config.use_adjusted_quality_metrics)
    auctions = (auction_prints(archive, market, symbols, price_history.keys() & dataset["filings"].keys())
                if config.enable_swing_review else {})
    trigger_history = None
    if market["sampling_mode"] == "continuous_phase_prefix":
        try:
            # Optional earlier-clock baselines are independently time- and source-bound.
            current_volume = dataset.get("volume_history")
            volumes = dict(dataset.get("volume_history_by_clock") or {})
            if current_volume:
                volumes[current_volume["clock_et"]] = current_volume
            replayed = _replay_loaded_first_triggers(
                raw_market, archive, delay_seconds=delay_seconds, capture_clock=capture_clock,
                input_basis=dataset["price_basis"], input_volumes=tuple(volumes.values()),
                include_lifecycle=True, scoped_security_ids=scoped_security_ids, normalized=normalized,
                opening=opening, diagnostic_opening=diagnostic_opening,
                discovery_version=discovery_version, thresholds=thresholds,
                include_observations=include_observations,
            )
            trigger_history = replayed["lifecycle"]
            if include_observations:
                trigger_history["observations"] = replayed["observations"]
            current = {s: r["state"] for s, r in discovery.items() if r["state"] in {"research_lead", "confirmed"}}
            tracked = {s: info["last"]["state"] for s, info in trigger_history["tracked"].items() if info["active"]}
            if current != tracked:
                raise ValueError("trigger replay disagrees with current snapshot")
        except (KeyError, TypeError, ValueError):
            trigger_history = {"status": "unavailable", "reason": "historical_trigger_evidence_unverified"}
    del raw_market, archive, normalized
    coverage, origins, rows, reference_liquidity, short_rows = {}, {}, [], {}, []
    for symbol, identity in sorted(symbols.items()):
        if symbol == "QQQ":
            continue
        cik = issuer_cik(identity.get("cik"))
        short_row = None
        if use_short and symbol in discovery:
            # Keep a row even when quote/price/SEC evidence is missing. The
            # shared short screen assigns the scope and missing reasons itself.
            short_row = {"symbol": symbol, "cik": cik, "company_name": identity.get("company_name")}
            short_rows.append(short_row)
        in_pool = bool(cik and cik == issuer_cik(prior_pool.get(symbol)))
        origins[symbol] = ("official_shortlist" if symbol in prior_list else "official_pool") if in_pool else (
            "outside_official_pool" if baseline else "baseline_unknown"
        )
        if identity.get("security_type") != "common_stock" or not cik or not identity.get("security_id"):
            coverage[symbol] = "security_identity_unverified"
            continue
        if market["phase"] == "overnight" and identity.get("overnight_halted") is True:
            coverage[symbol] = "brokerage_overnight_halt"
            continue
        if market["phase"] == "overnight" and identity.get("overnight_tradable") is False:
            coverage[symbol] = "brokerage_overnight_ineligible"
            continue
        if symbol not in discovery:
            coverage[symbol] = "not_in_session_scope"
            continue
        event = discovery[symbol]
        quote = event.get("current_quote")
        if not quote:
            coverage[symbol] = "session_quote_unavailable"
            continue
        if short_row is not None:
            short_row.update(price=quote["price"], market_asof=session.isoformat())
        bars = _history(price_history.get(symbol, {}), closed_through=closed_through,
                        session=session, available=available, lookback=config.price_lookback_days)
        if bars is not None and event.get("close_return") is None:
            event["close_return"] = quote["price"] / bars[0][-1]["c"] - 1
            event["reference_close_session"] = closed_through.isoformat()
        if bars is not None and len(bars[0]) >= 20:
            reference_liquidity[symbol] = sum(bar["c"] * bar["v"] for bar in bars[0][-20:]) / 20
        if symbol in topic_names:
            last = bars[0][-1] if bars is not None else None
            topic_price_checks[symbol] = {"symbol": symbol, "price": quote["price"],
                                          "dollar_volume": last["c"] * last["v"] if last else None}
            if bars is not None:
                topic_completed_returns[symbol] = completed_topic_returns(bars[0])
        if bars is None:
            coverage[symbol] = "daily_history_unavailable"
            continue
        have_benchmark_features = qqq_return is not None and benchmark_trend is not None
        if not have_benchmark_features and short_row is None:
            coverage[symbol] = "daily_history_unavailable"
            continue
        financial = _filing_metrics(dataset["filings"].get(symbol, {}), cik=cik, available=available,
                                    session=session, splits=bars[1])
        features = None
        regular = bars[0][-1]
        if short_row is not None:
            features = _market_features(quote["price"], bars[0], session)
            short_row.update(financial or {})
            short_row.update(features, dollar_volume=regular["c"] * regular["v"])
        if not have_benchmark_features:
            coverage[symbol] = "daily_history_unavailable"
            continue
        if financial is None:
            issue = dataset.get("fundamental_evidence_errors", {}).get(symbol)
            coverage[symbol] = (
                "financial_issuer_unverified" if issue == "sec_issuer_identity_mismatch" else
                "financial_provider_unavailable" if issue else "financial_evidence_pending"
            )
            continue
        if not financial["shares_outstanding"] or financial["shares_outstanding"] <= 0:
            coverage[symbol] = "shares_unverified"
            continue
        if features is None:
            features = _market_features(quote["price"], bars[0], session)
        trailing_return = features["return_60d"]
        rows.append({
            **financial, **features,
            "symbol": symbol, "company_name": identity.get("company_name"),
            "price": quote["price"], "market_asof": session.isoformat(),
            "dollar_volume": regular["c"] * regular["v"],
            "qqq_trailing_return_60d": qqq_return,
            "relative_strength_60d_qqq": trailing_return - qqq_return if trailing_return is not None else None,
            "regime": "up" if qqq_return >= 0 else "down",
            "benchmark_trend_ok": benchmark_trend >= 1,
        })
        coverage[symbol] = "scored"

    decisions, frame = (), pd.DataFrame()
    if rows:
        frame = pd.DataFrame(rows)
        if "sic" not in frame:
            frame["sic"] = None
        for name, values in compute_current_valuation(frame, adjusted=config.use_adjusted_quality_metrics).items():
            frame[name] = values
        enriched = frame.to_dict(orient="records")
        for row in enriched:
            row.update(_valuation_history(row, price_history[row["symbol"]], closed_through=closed_through,
                                          config=config))
        frame = pd.DataFrame(enriched)
        for name, values in compute_peer_relative_valuation(frame, min_peer_count=5).items():
            frame[name] = values
        decisions = build_stock_decisions(
            frame, decision_date=session, generated_at_utc=available.isoformat(),
            policy_version=config.decision_policy_version,
            run_provenance={"market_data_mode": "session_research", "market_data_feed": market["feed"],
                            "market_data_session": session.isoformat(), "session_cutoff_utc": market["cutoff_utc"],
                            "regular_history_through": closed_through.isoformat()},
        )
        decisions = tuple(replace(d, provenance={
            **d.provenance, "security_id": symbols[d.symbol]["security_id"],
            "session_origin": origins[d.symbol], "session_quote_at_utc": discovery[d.symbol]["current_quote"]["event_at_utc"],
        }) for d in decisions)
    decisions, risk_cards, review_status = attach_session_reviews(
        decisions, dataset, market, config=config, session=session, closed_through=closed_through, available=available,
        auction_evidence=auctions,
    )
    try:
        downside_frame = pd.DataFrame(short_rows)
        if not downside_frame.empty:
            for key in ("price", *VALUATION_FIELDS):
                downside_frame[key] = pd.to_numeric(downside_frame.get(key, float("nan")), errors="coerce")
            downside_frame["pe"] = compute_current_valuation(downside_frame, adjusted=True)["pe"]
        short = session_short_research(
            downside_frame, enabled=config.enable_short_research, adjusted=config.use_adjusted_quality_metrics,
            full_market_frame=bool(downside_scope and downside_scope["complete"]), signal_date=session.isoformat(),
            feed=market["feed"], available=available,
        )
    except Exception:
        short = unavailable_short_research_result(
            ("SESSION_DOWNSIDE_FEATURE_BUILD_FAILED",), signal_date=session.isoformat(), market_data_feed=market["feed"],
        )
    eligible, admission = [], coverage.copy()
    for decision in decisions:
        symbol = decision.symbol
        trigger = discovery[symbol]
        if (decision.action_state is ActionState.AVOID or decision.entry.state is EntryState.INSUFFICIENT_DATA
                or decision.quality.grade is QualityGrade.UNRATED):
            admission[symbol] = "quality_or_entry_not_eligible"
        elif (origins[symbol] not in {"official_pool", "official_shortlist"}
                and (trigger["state"] != "confirmed" or trigger["direction"] != "up")):
            admission[symbol] = "outside_pool_discovery_unconfirmed"
        else:
            eligible.append(decision)
            admission[symbol] = "beyond_attention_cap"
    shortlist = select_weekly_attention(eligible, cap=cap)
    repriced_baseline = select_weekly_attention(
        [decision for decision in eligible if origins[decision.symbol] in {"official_pool", "official_shortlist"}],
        cap=cap,
    )
    admission.update((decision.symbol, "selected") for decision in shortlist)
    controls = build_discovery_comparison(
        discovery, origins, coverage, eligible, baseline.get("quality_scores", {}), reference_liquidity,
    ) if baseline else None
    followed = followed_session_rows(dataset, decisions, shortlist, coverage, available)
    source_lists = baseline.get("topics")
    topics = {
        "session": baseline.get("trade_date"),
        "status": (
            "paused" if baseline.get("topics_paused") is True else
            "ready" if baseline.get("topics_paused") is False and isinstance(source_lists, dict) else "unavailable"
        ),
        "source_lists": source_lists if isinstance(source_lists, dict) else {},
    }
    live_topics = recalculate_session_topics(
        frame, config, dataset=dataset, coverage=coverage, scope=theme_scope, scores=theme_scores,
        price_checks=topic_price_checks, completed_returns=topic_completed_returns,
        closed_through=closed_through, available=available,
    )
    return SessionSelection(market, hashlib.sha256(data_bytes).hexdigest(),
                            str(dataset.get("mode") or "frozen_input_cross_section"), cap, decisions,
                            shortlist, coverage, origins, admission, baseline.get("trade_date"),
                            baseline_symbols[:cap], repriced_baseline, risk_cards, review_status, short, followed,
                            dataset.get("followed_securities_unavailable"), topics, trigger_history, controls,
                            baseline_evidence, enrichment, volume_input, phase_handoff, downside_scope, live_topics)


def build_discovery_comparison(
    market_rows, origins, coverage, eligible, prior_quality, regular_liquidity,
) -> dict:
    """Freeze equal-slot controls on the same observed outside-shortlist scope."""
    allowed = {"official_pool", "outside_official_pool"}
    candidates = {
        symbol: finite_number(row.get("price_only_phase_return")) for symbol, row in market_rows.items()
        if origins.get(symbol) in allowed and row.get("current_quote") and coverage.get(symbol) not in {
            "security_identity_unverified", "brokerage_overnight_halt", "brokerage_overnight_ineligible",
        }
    }
    candidates = {s: move for s, move in candidates.items() if move is not None}
    result = {}
    for scope in ("outside_shortlist", "official_pool", "outside_official_pool"):
        names = {s for s in candidates if scope == "outside_shortlist" or origins[s] == scope}
        price = sorted(names, key=lambda s: (-candidates[s], s))
        quality = {
            s: (finite_number(prior_quality.get(s)), finite_number(regular_liquidity.get(s)))
            for s in names if origins[s] == "official_pool"
        }
        quality = {s: value for s, value in quality.items()
                   if value[0] is not None and value[1] is not None and value[1] > 0}
        ranked = sorted(quality, key=lambda s: (-quality[s][0], -quality[s][1], s))
        confirmed = [d for d in eligible if d.symbol in names and market_rows[d.symbol].get("state") == "confirmed"
                     and market_rows[d.symbol].get("direction") == "up"]
        result[scope] = {
            "observed_candidates": sorted(names), "prior_quality_coverage": len(quality),
            "research_leads_up": sorted(s for s in names if market_rows[s].get("state") == "research_lead"
                                      and market_rows[s].get("direction") == "up"),
            "groups": {"D": price[:5], "E": ranked[:5],
                       "F": [d.symbol for d in select_weekly_attention(confirmed, cap=5)]},
        }
    return result


def discovery_funnel(selection: SessionSelection) -> dict:
    from collections import Counter

    result = {}
    for row in selection.market["rows"]:
        name = row["symbol"]
        origin = selection.origins.get(name, "baseline_unknown")
        counts = result.setdefault(origin, Counter({key: 0 for key in (
            "queried", "quoted", "price_gate", "liquidity", "comparable_volume", "confirmed",
            "scored", "eligible", "selected", "cumulative_close_move",
        )}))
        branches = row.get("discovery_branches", {}).values()
        thresholds = selection.market["discovery_thresholds"]
        close_return = row.get("close_return")
        counts["queried"] += 1
        counts["quoted"] += row["current_quote"] is not None
        counts["price_gate"] += any(abs(interval["excess"]) >= thresholds["min_excess"]
                                    for interval in row.get("interval_returns", {}).values())
        counts["liquidity"] += any(item.get("dollars") is not None and item["dollars"] >= thresholds["min_dollars"]
                                   and item.get("spread") is not None and item["spread"] <= thresholds["max_spread"]
                                   for item in branches)
        counts["comparable_volume"] += any(item.get("volume_multiple") is not None for item in branches)
        counts["confirmed"] += row["state"] == "confirmed"
        counts["cumulative_close_move"] += close_return is not None and abs(close_return) >= thresholds["min_excess"]
        counts["scored"] += selection.coverage.get(name) == "scored"
        counts["eligible"] += selection.admission.get(name) in {"selected", "beyond_attention_cap"}
        counts["selected"] += selection.admission.get(name) == "selected"
    return {origin: dict(counts) for origin, counts in result.items()}
