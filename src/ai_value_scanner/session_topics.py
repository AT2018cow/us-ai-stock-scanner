"""Recompute thematic lists only on their complete, identity-bound session basis."""

from datetime import date, datetime
import hashlib
import json
from statistics import median

import pandas as pd

from .config import resolve_channel_profile
from .decision.discovery import TICKER_PATTERN
from .decision.universe import apply_price_liquidity_prefilter
from .features.ai_link import ai_etf_consensus_score, ai_market_link_score, compute_ai_link_score
from .features.derived import compute_cross_section_derived_features
from .features.peer_valuation import compute_peer_relative_valuation
from .fundamentals.accounting import finite_number
from .scanner import bars_return_from_lookback, watchlist_rows_to_scores
from .session_replay import _time, capture_receipts
from .session_universe import UNIVERSE_VERSION, frozen_universe_bytes, session_eligible_symbols
from .strategy.filtering import apply_scored_or_hard_filters
from .strategy.rules import build_filter_steps, build_industry_trend_steps, build_momentum_steps, watchlist_member_mask
from .strategy.topics import TOPIC_ORDER, merge_topic_channels, rank_research_pool, rank_topic_channel, resolve_topic_top_n
from .swing.setups import completed_sip_bars

SESSION_TOPIC_VERSION = "session_topic_research_v1"
SESSION_TOPIC_BENCHMARKS = "session_topic_completed_sip_benchmarks_v1"


def topic_benchmark_symbols(config) -> set[str]:
    return {symbol.strip().upper() for symbol in config.ai_link_benchmark_etfs or () if symbol.strip()}


def topic_capture_scope(universe: dict, archive: dict, universe_sha256: str | None) -> tuple[pd.DataFrame, dict]:
    history = archive["history"]
    symbols = universe["symbols"]
    source_sha = (universe.get("source_sha256") or {}).get("watchlist.csv")
    rows = [{"symbol": name, "bucket": bucket, "etfs": etfs, "etf_count": 0, "enabled": 1}
            for name in sorted(session_eligible_symbols(symbols, history.get("phase_at_start", "")))
            for bucket, etfs in symbols[name].get("theme_memberships", ())]
    scores = watchlist_rows_to_scores(pd.DataFrame(rows))
    scores = scores.loc[watchlist_member_mask(scores)].reset_index(drop=True)
    expected, obtained = set(scores["symbol"]), set(archive["quotes"]) - {"QQQ"}
    seen_ids = history.get("security_ids") or {}
    matched = {name for name in expected & obtained if seen_ids.get(name)
               and seen_ids[name] == symbols[name].get("security_id")}
    certified = (universe.get("contract") == UNIVERSE_VERSION and isinstance(source_sha, str)
                 and len(source_sha) == 64 and bool(universe_sha256)
                 and history.get("universe_sha256") == universe_sha256 and bool(history.get("capture_slices"))
                 and hashlib.sha256(frozen_universe_bytes(universe)).hexdigest() == universe_sha256
                 and _time(universe["available_at_utc"]) <= _time(history["start"]))
    complete = certified and bool(expected) and matched == expected
    if complete:
        try:
            capture_receipts(archive, start=_time(history["start"]), cutoff=_time(history["end"]),
                             symbols=set(archive["quotes"]))
        except (ValueError, KeyError, TypeError, AttributeError):
            complete = False
    return scores, {"watchlist_sha256": source_sha, "theme_names": len(expected), "matched_capture": len(matched),
                    "complete_capture": complete, "feed": history["feed"]}


def _etf_medians(raw, config, *, closed_through: date, available: datetime) -> tuple[float | None, float | None]:
    expected = topic_benchmark_symbols(config)
    if not expected:
        return None, None
    if (not isinstance(raw, dict) or raw.get("contract") != SESSION_TOPIC_BENCHMARKS or raw.get("feed") != "sip"
            or raw.get("adjustment") != "raw" or raw.get("completed_through") != closed_through.isoformat()
            or set(raw["daily_history"]) != expected or _time(raw["available_at_utc"]) > available):
        raise ValueError("missing contemporaneous completed ETF benchmark evidence")
    values = {20: [], 60: []}
    for name in sorted(expected):
        row = raw["daily_history"][name]
        bars = completed_sip_bars(row["bars"], closed_through, splits=row["splits"])
        if len(bars) < 61 or bars[-1].session != closed_through:
            raise ValueError("incomplete benchmark history")
        for horizon in values:
            values[horizon].append(bars[-1].close / bars[-horizon - 1].close - 1)
    return median(values[20]), median(values[60])


def completed_topic_returns(bars: list[dict]) -> tuple[float | None, float | None]:
    return bars_return_from_lookback(bars, 20), bars_return_from_lookback(bars, 60)


def _topic_frames(frame, config) -> dict[str, pd.DataFrame]:
    profiles = config.channel_profiles or {"core_ai": {}}
    rankers = {"industry_trend": build_industry_trend_steps, "momentum": build_momentum_steps}
    limits = {"low_value": config.top_n_per_channel_low_value, "industry_trend": config.top_n_per_channel_trend,
              "momentum": config.top_n_per_channel_momentum}
    out, previous = {}, set()
    for topic in TOPIC_ORDER:
        ranked = []
        for channel, profile in profiles.items():
            if topic == "low_value":
                steps = build_filter_steps(config, channel, profile)
                weights = resolve_channel_profile(config, channel, profile)["score_weights"]
            else:
                steps, weights = rankers[topic](config, channel, profile)
            raw, _ = apply_scored_or_hard_filters(frame, steps, channel, config)
            values, _, _ = rank_topic_channel(raw, weights, config, topic=topic, channel=channel,
                                              limit=resolve_topic_top_n(limits[topic]))
            ranked.append(values)
        out[topic], _, _ = merge_topic_channels(ranked, frame.columns, config, previous_symbols=previous)
        out[topic] = out[topic].sort_values(["channel", "composite_score"], ascending=[True, False])
        previous.update(out[topic]["symbol"])
    return out


def _official_topic_pause(dataset, baseline) -> bool | None:
    """Re-ranking cannot silently turn a coarse archived status into an open gate."""
    raw = dataset.get("topic_policy_manifest")
    if not isinstance(raw, str) or hashlib.sha256(raw.encode("utf-8")).hexdigest() != baseline.get("manifest_sha256"):
        return None
    try:
        manifest = json.loads(raw)
        paused = manifest["input_provenance"]["legacy_lists_paused"]
        if (manifest["decision_date"] != baseline["trade_date"] or manifest["strategy_style"] != "production"
                or type(paused) is not bool or paused is not baseline.get("topics_paused")):
            return None
        return paused
    except (ValueError, KeyError, TypeError):
        return None


def recalculate_session_topics(frame, config, *, dataset, coverage, scope, scores, price_checks,
                               completed_returns, closed_through, available) -> dict:
    """Return explicit states; no membership is used by the long selection path."""
    baseline = dataset.get("official_baseline") or {}
    paused = baseline.get("topics_paused")
    trusted_status = (baseline.get("source") == "validated production publication"
                      and bool(baseline.get("manifest_sha256")) and baseline.get("baseline_evidence") is None)
    paused = paused if trusted_status and type(paused) is bool else None
    if scope["complete_capture"] and trusted_status:
        paused = _official_topic_pause(dataset, baseline)
    lists = {topic: {"status": "paused" if paused is True else "unavailable", "symbols": []}
             for topic in TOPIC_ORDER}
    lists["research_pool"] = {"status": "unavailable", "symbols": []}
    out = {"contract": SESSION_TOPIC_VERSION, "reference_session": baseline.get("trade_date") if trusted_status else None,
           "reference_manifest_sha256": baseline.get("manifest_sha256") if trusted_status else None,
           "official_paused": paused, "scope": dict(scope), "lists": lists, "reason_codes": []}
    if scope["feed"] != "sip" or not scope["complete_capture"]:
        out["reason_codes"].append("SESSION_TOPIC_SCOPE_INCOMPLETE")
        return out
    names = set(scores["symbol"])
    observed = sorted(set(price_checks) & names)
    if not observed:
        out["reason_codes"].append("SESSION_TOPIC_NO_USABLE_QUOTES")
        return out
    base, excluded = apply_price_liquidity_prefilter(
        pd.DataFrame([price_checks[name] for name in observed]), min_price=config.min_price,
        min_dollar_volume=config.min_dollar_volume, market_data_feed="sip",
    )
    kept = set(base["symbol"])
    incomplete = sum(item["reason_code"] in {"PRICE_MISSING", "DOLLAR_VOLUME_MISSING"} for item in excluded)
    incomplete += sum(coverage.get(name) != "scored" for name in kept)
    out["scope"].update(quoted_theme_names=len(observed), eligible_theme_names=len(kept), missing_required_rows=incomplete)
    if incomplete:
        out["reason_codes"].append("SESSION_TOPIC_COMPARABLE_ROWS_INCOMPLETE")
        return out
    if paused is None:
        out["reason_codes"].append("SESSION_TOPIC_OFFICIAL_TREND_UNKNOWN")
    if not kept:
        lists["research_pool"]["status"] = "no_candidates"
        if paused is False:
            for topic in TOPIC_ORDER:
                lists[topic]["status"] = "no_candidates"
        return out
    try:
        mid20, mid60 = _etf_medians(dataset.get("topic_benchmarks"), config, closed_through=closed_through, available=available)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        out["reason_codes"].append("SESSION_TOPIC_BENCHMARK_EVIDENCE_UNAVAILABLE")
        return out
    try:
        work = frame.loc[frame["symbol"].isin(kept)].drop(columns=list(scores.columns.drop("symbol")), errors="ignore")
        if set(work["symbol"]) != kept or len(work) != len(kept):
            raise ValueError("scored topic scope differs from the proven eligible scope")
        work = work.merge(scores, on="symbol", how="inner", validate="one_to_one")
        work["benchmark_trend_ok"] = paused is not True
        earnings = "adjusted_net_income_yoy" if config.use_adjusted_quality_metrics else "net_income_yoy"
        for column, values in compute_cross_section_derived_features(
            work, earnings_yoy_col=earnings, assumed_position_usd=config.assumed_position_usd,
        ).items():
            work[column] = values
        for column, values in compute_peer_relative_valuation(work, min_peer_count=5).items():
            work[column] = values
        work["ai_etf_consensus_score"] = work["watchlist_etf_count"].apply(
            lambda value: ai_etf_consensus_score(value, config.ai_link_etf_count_saturation)
        )
        work["ai_market_link_score"] = [ai_market_link_score(
            symbol_return_20d=returns[0], symbol_return_60d=returns[1], benchmark_return_20d=mid20, benchmark_return_60d=mid60,
            tol_20d=config.ai_link_market_return_tolerance_20d, tol_60d=config.ai_link_market_return_tolerance_60d,
        ) for name in work["symbol"] for returns in (completed_returns.get(name, (None, None)),)]
        work["ai_link_score"] = work.apply(lambda row: compute_ai_link_score(
            config, ai_etf_score=row.get("ai_etf_consensus_score"), ai_market_score=row.get("ai_market_link_score"),
            ai_disclosure_score=finite_number(row.get("ai_disclosure_score")) or 0.,
            ai_backlog_signal=finite_number(row.get("ai_backlog_signal")) or 0.,
        ), axis=1)
    except (KeyError, AttributeError, OverflowError, TypeError, ValueError):
        out["reason_codes"].append("SESSION_TOPIC_ADAPTER_FAILED")
        return out

    def pick_state(picked):
        selected = list(dict.fromkeys(picked["symbol"]))
        if not all(isinstance(item, str) and TICKER_PATTERN.fullmatch(item) for item in selected):
            raise ValueError("unexpected topic output symbol")
        return {"status": "recomputed" if selected else "no_candidates", "symbols": selected}

    if paused is False:
        try:
            lists.update({topic: pick_state(picked) for topic, picked in _topic_frames(work, config).items()})
        except (KeyError, AttributeError, OverflowError, TypeError, ValueError):
            out["reason_codes"].append("SESSION_TOPIC_RANKING_FAILED")
    try:
        lists["research_pool"] = pick_state(rank_research_pool(work, config, config.channel_profiles or {"core_ai": {}}))
    except (KeyError, AttributeError, OverflowError, TypeError, ValueError):
        out["reason_codes"].append("SESSION_RESEARCH_POOL_RANKING_FAILED")
    return out
