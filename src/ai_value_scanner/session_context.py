"""Apply existing review and downside rules to session decision evidence."""

from dataclasses import replace
from datetime import date, datetime

import pandas as pd

from .config import ScanConfig
from .decision.medium_term import build_medium_reviews, market_profile
from .decision.model import StockDecision
from .decision.review import FollowedSecurity, build_followed_rows, issuer_cik, with_review_evidence
from .market_calendar import session_close_utc, session_open_utc
from .research.short_research_v1 import (
    REQUIRED_COLUMNS, ShortResearchInputError, ShortResearchResult, build_short_cross_section,
    build_short_feature_frame, disabled_short_research_result, unavailable_short_research_result,
)
from .session_medium import bound_medium_profiles, medium_peer_inputs, medium_peer_names
from .session_replay import _time, capture_receipts
from .session_universe import UNIVERSE_VERSION, session_eligible_symbols
from .swing.events import Event, known_events
from .swing.setups import evaluate_close, factor_between, number, price_space, split_factors

SESSION_DOWNSIDE_SCOPE_VERSION = "session_sip_downside_scope_v1"


def session_downside_scope(dataset: dict, market: dict, archive: dict) -> dict:
    """A complete capture scope does not imply every covered stock had a valid quote or filing."""
    universe = dataset["universe"]
    securities = universe["symbols"]
    eligible = session_eligible_symbols(securities, market["phase"])
    captured = {row["symbol"] for row in market["rows"]}
    expected_ids = {s: securities[s].get("security_id") for s in eligible}
    history = archive["history"]
    observed_ids = history.get("security_ids") or {}
    matched = {s for s in eligible & captured if isinstance(expected_ids[s], str) and expected_ids[s]
               and expected_ids[s] == observed_ids.get(s)}
    frozen = (dataset.get("mode") == "frozen_listed_universe" and universe.get("contract") == UNIVERSE_VERSION
              and market.get("frozen_universe_sha256") == dataset.get("universe_source_sha256")
              and bool(market.get("frozen_universe_sha256")) and bool(history.get("capture_slices"))
              and _time(universe["available_at_utc"]) <= _time(history["start"]))
    complete = frozen and bool(eligible) and captured == eligible and matched == eligible and observed_ids == expected_ids
    if complete and market["mode"] != "recorded_capture":
        try:
            capture_receipts(archive, start=_time(history["start"]), cutoff=_time(history["end"]),
                             symbols=captured | {"QQQ"})
        except (ValueError, KeyError, TypeError, AttributeError):
            complete = False
    return {"contract": SESSION_DOWNSIDE_SCOPE_VERSION, "eligible": len(eligible), "captured": len(eligible & captured),
            "quoted": sum(row["symbol"] in matched and row.get("current_quote") is not None for row in market["rows"]),
            "matching_ids": len(matched), "frozen_capture_bound": frozen, "complete": complete}


def session_short_research(
    frame: pd.DataFrame, *, enabled: bool, adjusted: bool, full_market_frame: bool,
    signal_date: str, feed: str, available: datetime | None = None,
) -> ShortResearchResult:
    if not enabled:
        return disabled_short_research_result()
    reasons = []
    if feed != "sip":
        reasons.append("SESSION_SHORT_REQUIRES_SIP")
    if not adjusted:
        reasons.append("CONFIG_ADJUSTED_NET_INCOME_REQUIRED")
    if not full_market_frame or frame.empty:
        reasons.append("SESSION_PEER_CROSS_SECTION_INCOMPLETE")
    if not reasons:
        try:
            missing = [column for column in REQUIRED_COLUMNS if column != "signal_date" and column not in frame]
            adapted = build_short_feature_frame(frame.reindex(columns=[*frame.columns, *missing]),
                signal_date=signal_date, market_data_feed=feed, watchlist_source="full_session_market")
            # No broker borrow evidence is manufactured from the asset flags.
            result = build_short_cross_section(adapted, report_generated_at_utc=available)
            # A full request containing no usable comparison basis is not evidence
            # of zero signals. Return a real empty screen when all rows were
            # definitively below a price/liquidity threshold.
            failed_gates = {"PRICE_BELOW_MIN", "DOLLAR_VOLUME_BELOW_MIN", "AVG_DOLLAR_VOLUME_BELOW_MIN",
                            "SIC_FINANCIAL_EXCLUDED"}
            if result.funnel.get("u_rows") == 0 and any(
                not failed_gates.intersection(record.reason_codes) for record in result.records
            ):
                return unavailable_short_research_result(
                    ("SESSION_SHORT_COMPARABLE_EVIDENCE_MISSING",), signal_date=signal_date, market_data_feed=feed,
                    funnel=result.funnel, status_counts=result.status_counts, reason_counts=result.reason_counts,
                    generated_at_utc=result.generated_at_utc,
                )
            return result
        except ShortResearchInputError as exc:
            reasons.extend(exc.reason_codes)
        except (KeyError, TypeError, ValueError, OverflowError):
            reasons.append("SESSION_SHORT_FEATURES_UNAVAILABLE")
    return unavailable_short_research_result(reasons, signal_date=signal_date, market_data_feed=feed)


def _risk_card(context: dict, price: dict, split_evidence: list, *,
               session: date, phase: str, feed: str, actual_open: dict | None, available: datetime,
               actual_close: dict | None = None) -> dict:
    through = date.fromisoformat(context["session"])
    factor = factor_between(split_factors(split_evidence, through=session), through, session)
    quote = number(price["price"])
    reference = context.get("close")
    opening = None
    if (isinstance(actual_open, dict) and actual_open.get("feed") == "sip" and actual_open.get("source")
            and actual_open.get("kind") == "opening_trade"):
        try:
            stamp = _time(actual_open["event_at_utc"])
            if (session_open_utc(session) <= stamp < session_close_utc(session)
                    and stamp <= _time(actual_open["available_at_utc"]) <= available
                    and stamp <= _time(price["event_at_utc"])):
                opening = number(actual_open["price"])
        except (TypeError, KeyError, ValueError):
            pass
    patterns = {}
    for label, evidence in context["patterns"].items():
        item = evidence["state"]
        stop = item.get("stop")
        resistance = (item.get("resistance") or {}).get("price")
        patterns[label] = price_space(
            quote, stop * factor, resistance * factor if resistance is not None else None,
        ) if item.get("status") == "confirmed" and stop is not None else None
    return {
        "trade_date": session.isoformat(), "close_session": context["session"], "phase": phase,
        "quote_kind": "double_sided_midpoint", "feed": feed,
        "quote_at_utc": price["event_at_utc"], "quote_price": quote,
        "quote_vs_completed_close": quote / (reference * factor) - 1 if reference is not None else None,
        "regular_open_price": opening, "regular_open_evidence": actual_open if opening is not None else None,
        **({"closing_auction_evidence": actual_close} if actual_close is not None else {}),
        "split_factor": factor, "patterns": patterns,
    }


def attach_session_reviews(
    decisions: tuple[StockDecision, ...], dataset: dict, market: dict, *,
    config: ScanConfig, session: date, closed_through: date, available: datetime, auction_evidence: dict,
) -> tuple[tuple[StockDecision, ...], dict, dict]:
    records = dataset["daily_history"]
    observed = {row["symbol"]: row.get("current_quote") for row in market["rows"]}
    calendar = {}
    calendar_issue = None if "event_calendar" in dataset else dataset.get(
        "event_calendar_unavailable", "session_event_calendar_unavailable",
    )
    if config.enable_swing_review:
        for item in dataset.get("event_calendar", ()):
            event = Event(**item)
            calendar.setdefault((event.symbol, event.cik), []).append(event)
    reviewed, risk_cards, profiles = [], {}, {}
    for item in decisions:
        decision = with_review_evidence(item, None)
        row = records[item.symbol]
        if config.enable_swing_review:
            swing = evaluate_close(row["bars"], closed_through, splits=row["splits"])
            swing["calendar"] = known_events(calendar, item.symbol, issuer_cik(item.provenance.get("cik")),
                                             decision_day=session, asof=available,
                                             unavailable=calendar_issue)
            decision = replace(decision, swing_review=swing)
            risk_cards[item.symbol] = _risk_card(
                swing, observed[item.symbol], row["splits"], session=session, phase=market["phase"],
                feed=market["feed"], available=available,
                actual_open=auction_evidence.get(item.symbol) if market["phase"] == "regular" else None,
                actual_close=auction_evidence.get(item.symbol) if market["phase"] == "post_market" else None,
            )
        if config.enable_medium_review:
            profiles[item.symbol] = market_profile(row["bars"], closed_through, splits=row["splits"])
        reviewed.append(decision)

    peer_status = "unavailable" if config.enable_medium_review else "disabled"
    if config.enable_medium_review and reviewed:
        refs = records["QQQ"]
        benchmark = market_profile(refs["bars"], closed_through, splits=refs["splits"])
        source = "published peer reference unavailable"
        peers, groups, peer_profiles = {}, {}, {}
        try:
            peers, groups = medium_peer_inputs(dataset, available)
            names = medium_peer_names(dataset, (item.symbol for item in reviewed), available)
            peer_profiles = bound_medium_profiles(dataset, peers, names, session=closed_through, available=available)
            if peers:
                source = f"SEC SIC · published peer pool {dataset['medium_peer_reference']['trade_date']}"
        except (ValueError, TypeError, KeyError, AttributeError):
            peers, groups, peer_profiles = {}, {}, {}
        summaries = build_medium_reviews(
            reviewed, profiles, benchmark, groups, peer_issuers=peers, peer_profiles=peer_profiles,
            session=closed_through.isoformat(),
            classification_asof=available.isoformat(), classification_source=source,
        )
        reviewed = [replace(d, medium_review=summaries[d.symbol]) for d in reviewed]
        peer_status = "ready" if any(value["peer_return"] is not None for summary in summaries.values()
                                     for value in summary["horizons"].values()) else "unavailable"
    return tuple(reviewed), risk_cards, {
        "swing": "ready" if config.enable_swing_review and risk_cards else "unavailable" if config.enable_swing_review else "disabled",
        "medium": "ready" if config.enable_medium_review and profiles else "unavailable" if config.enable_medium_review else "disabled",
        "medium_peers": peer_status,
    }


def followed_session_rows(dataset: dict, decisions: tuple[StockDecision, ...], shortlist: tuple[StockDecision, ...],
                          coverage: dict[str, str], available: datetime) -> list[dict]:
    entries = []
    for raw in dataset.get("followed_securities", ()):
        entry = FollowedSecurity(**raw)
        if _time(entry.added_at_utc) <= available:
            entries.append(entry)
    return build_followed_rows(
        entries, decisions, {}, (item.symbol for item in shortlist),
        ({"symbol": symbol, "reason_code": reason} for symbol, reason in coverage.items() if reason != "scored"),
    )
