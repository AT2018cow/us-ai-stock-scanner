from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import date
from typing import Any

import pandas as pd

from .action import (
    H3_B_MIN_QUALITY_CONFIDENCE,
    H3_B_MIN_QUALITY_SCORE,
    H3_READY_MIN_ENTRY_SCORE,
    assign_action_priorities_v2,
    map_action_state,
    map_action_state_v2,
)
from .attention import (
    DEFAULT_ATTENTION_CAP,
    is_soft_exit_grace_eligible,
)
from .entry import (
    ENTRY_POLICY_VERSION,
    ENTRY_V2_POLICY_VERSION,
    build_entry_quality_v1,
    build_entry_quality_v2,
)
from ..fundamentals.provenance import fingerprint_scoring_inputs
from .review import issuer_cik
from .review_context import build_review_context
from .model import (
    DECISION_SCHEMA_VERSION,
    ActionState,
    EvidenceItem,
    QualityGrade,
    StockDecision,
)
from .quality import (
    QUALITY_POLICY_VERSION,
    QUALITY_V2_POLICY_VERSION,
    build_company_quality_v1,
    build_company_quality_v2,
)


_ACTION_ORDER = {
    ActionState.PRIORITY_REVIEW: 0,
    ActionState.WATCH_PULLBACK: 1,
    ActionState.WATCH_BREAKOUT: 2,
    ActionState.HOLD_MONITOR: 3,
    ActionState.AVOID: 4,
}

_QUALITY_ORDER = {
    QualityGrade.A: 0,
    QualityGrade.B: 1,
    QualityGrade.C: 2,
    QualityGrade.UNRATED: 3,
}


def _text(value: Any) -> str | None:
    if value is None:
        return None
    token = str(value).strip()
    if not token or token.lower() == "nan":
        return None
    return token


def _number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if pd.notna(number) else None


def build_source_list_membership(
    frames: Mapping[str, pd.DataFrame],
) -> dict[str, tuple[str, ...]]:
    """Build deterministic compatibility-list provenance without affecting decisions."""
    by_symbol: dict[str, set[str]] = {}
    for list_name, frame in frames.items():
        if frame is None or frame.empty or "symbol" not in frame.columns:
            continue
        for symbol in frame["symbol"].dropna().astype(str):
            token = symbol.strip().upper()
            if token:
                by_symbol.setdefault(token, set()).add(str(list_name))
    return {
        symbol: tuple(sorted(names))
        for symbol, names in sorted(by_symbol.items())
    }


def _dedupe_evidence(items: Iterable[EvidenceItem]) -> tuple[EvidenceItem, ...]:
    seen: set[str] = set()
    out: list[EvidenceItem] = []
    for item in items:
        if item.code in seen:
            continue
        seen.add(item.code)
        out.append(item)
    return tuple(out)


def _rationale(
    *,
    quality_positives: tuple[EvidenceItem, ...],
    quality_risks: tuple[EvidenceItem, ...],
    quality_missing: tuple[EvidenceItem, ...],
    entry_positives: tuple[EvidenceItem, ...],
    entry_risks: tuple[EvidenceItem, ...],
) -> tuple[EvidenceItem, ...]:
    """Compress canonical evidence to 2–4 positives and 1–3 counter-signals."""
    positive_candidates = [
        item
        for item in (*quality_positives, *entry_positives)
        if item.code not in {"fundamental_data_fresh", "market_data_fresh"}
    ]
    if len(positive_candidates) < 2:
        positive_candidates.extend(
            item
            for item in (*quality_positives, *entry_positives)
            if item not in positive_candidates
        )

    risk_candidates = [
        item
        for item in (*quality_risks, *entry_risks, *quality_missing)
        if item.code not in {"fundamental_data_fresh", "market_data_fresh"}
    ]

    positives = _dedupe_evidence(positive_candidates)[:4]
    risks = _dedupe_evidence(risk_candidates)[:3]
    return _dedupe_evidence((*positives, *risks))


def _review_trigger(
    action: ActionState,
    *,
    quality: Any = None,
    action_version: str = "v1",
) -> str:
    if action is ActionState.PRIORITY_REVIEW:
        if (
            action_version == "v2"
            and quality is not None
            and getattr(quality, "grade", None) is QualityGrade.B
        ):
            # R06: the promotion path (B+READY) must not be told to downgrade
            # because Quality is "below A"; state the actual exit conditions
            # shared with map_action_state_v2.
            return (
                "Review now; promotion holds while Company Quality B stays "
                f">= {H3_B_MIN_QUALITY_SCORE:.2f} (confidence "
                f">= {H3_B_MIN_QUALITY_CONFIDENCE:.2f}) and Entry stays "
                f"ENTRY_READY (score >= {H3_READY_MIN_ENTRY_SCORE:.2f})."
            )
        return (
            "Review now; downgrade if Company Quality falls below A or "
            "Entry Quality leaves ENTRY_READY."
        )
    if action is ActionState.WATCH_PULLBACK:
        return (
            "Re-review when price normalizes toward the SMA50 readiness band "
            "without long-term trend damage."
        )
    if action is ActionState.WATCH_BREAKOUT:
        return (
            "Re-review when market structure confirms ENTRY_READY or "
            "deteriorates into TREND_DAMAGED."
        )
    if action is ActionState.HOLD_MONITOR:
        return (
            "Re-review on a Quality or Entry state change; prioritize only if "
            "Quality A reaches ENTRY_READY."
        )
    return (
        "Re-review after stale/missing evidence clears or Quality/Entry "
        "materially improves."
    )


def _state_change_reason(
    previous: StockDecision | None,
    *,
    quality_grade: QualityGrade,
    entry_state: Any,
    action_state: ActionState,
) -> str | None:
    if previous is None:
        return "New prospective decision snapshot."

    changes: list[str] = []
    if previous.quality.grade is not quality_grade:
        changes.append(
            f"Company Quality {previous.quality.grade.value}→{quality_grade.value}"
        )
    if previous.entry.state is not entry_state:
        changes.append(
            f"Entry Quality {previous.entry.state.value}→{entry_state.value}"
        )
    if previous.action_state is not action_state:
        changes.append(
            f"Action {previous.action_state.value}→{action_state.value}"
        )
    if not changes:
        return None
    return "; ".join(changes) + "."


def _priority_sort_key(decision: StockDecision) -> tuple[Any, ...]:
    quality_score = decision.quality.score
    entry_score = decision.entry.score
    return (
        _ACTION_ORDER[decision.action_state],
        _QUALITY_ORDER[decision.quality.grade],
        -(quality_score if quality_score is not None else -1.0),
        -(entry_score if entry_score is not None else -1.0),
        -float(decision.quality.confidence),
        -float(decision.entry.confidence),
        decision.symbol,
    )


def _resolve_stage_versions(
    policy_version: str,
    quality_version: str | None,
    entry_version: str | None,
    action_version: str | None,
) -> tuple[str, str, str]:
    """Resolve per-stage policy versions with a "v1" default (M3 wiring).

    policy_version "v1" (default) keeps every stage on v1; "v2" promotes
    unspecified stages to v2. Explicit stage versions always win. Anything
    outside {"v1", "v2"} raises ValueError.
    """
    if policy_version == "v2":
        quality = quality_version or "v2"
        entry = entry_version or "v2"
        action = action_version or "v2"
    elif policy_version == "v1":
        quality = quality_version or "v1"
        entry = entry_version or "v1"
        action = action_version or "v1"
    else:
        raise ValueError(f"unknown policy_version={policy_version!r}")
    for stage, value in (
        ("quality_version", quality),
        ("entry_version", entry),
        ("action_version", action),
    ):
        if value not in ("v1", "v2"):
            raise ValueError(f"unknown {stage}={value!r}")
    return quality, entry, action


def build_stock_decisions(
    frame: pd.DataFrame,
    *,
    decision_date: str | date,
    generated_at_utc: str,
    previous_by_symbol: Mapping[str, StockDecision] | None = None,
    source_lists_by_symbol: Mapping[str, tuple[str, ...]] | None = None,
    run_provenance: Mapping[str, str | int | float | bool | None] | None = None,
    official_closes: Mapping[str, float] | None = None,
    policy_version: str = "v1",
    quality_version: str | None = None,
    entry_version: str | None = None,
    action_version: str | None = None,
    runtime_reference_date: str | date | None = None,
) -> tuple[StockDecision, ...]:
    """Build one canonical StockDecision per enriched scanner row.

    ``runtime_reference_date`` is only supplied by live scans (R03); it is
    threaded to the Entry freshness logic and never used by historical
    replay, so replay results stay wall-clock independent.
    """
    previous_map = previous_by_symbol or {}
    source_map = source_lists_by_symbol or {}
    base_provenance = dict(run_provenance or {})
    decision_day = (
        decision_date.isoformat() if isinstance(decision_date, date) else str(decision_date)
    )
    resolved_quality, resolved_entry, resolved_action = _resolve_stage_versions(
        policy_version, quality_version, entry_version, action_version
    )
    quality_policy = (
        QUALITY_V2_POLICY_VERSION if resolved_quality == "v2" else QUALITY_POLICY_VERSION
    )
    entry_policy = (
        ENTRY_V2_POLICY_VERSION if resolved_entry == "v2" else ENTRY_POLICY_VERSION
    )

    provisional: list[StockDecision] = []
    for _, row in frame.iterrows():
        symbol = str(row.get("symbol", "") or "").strip().upper()
        if not symbol:
            continue

        quality = build_company_quality_v1(
            row,
            decision_date=decision_day,
            data_asof=_text(row.get("fundamental_data_asof")),
        )
        if resolved_quality == "v2":
            quality = build_company_quality_v2(
                row,
                decision_date=decision_day,
                data_asof=_text(row.get("fundamental_data_asof")),
            )
        entry = build_entry_quality_v1(
            row,
            decision_date=decision_day,
            market_asof=_text(row.get("market_asof")),
            runtime_reference_date=runtime_reference_date,
        )
        if resolved_entry == "v2":
            entry = build_entry_quality_v2(
                row,
                decision_date=decision_day,
                market_asof=_text(row.get("market_asof")),
                runtime_reference_date=runtime_reference_date,
            )
        action = map_action_state(quality.grade, entry.state)
        action_rationale: tuple[EvidenceItem, ...] = ()
        if resolved_action == "v2":
            action, rationale_notes = map_action_state_v2(quality, entry)
            if rationale_notes:
                action_rationale = (
                    EvidenceItem(
                        code="h3_b_ready_promotion",
                        label="High-conviction B+READY promotion",
                        polarity="positive",
                        metric="action_state",
                        value=action.value,
                        threshold="B score>=0.68, conf>=0.80, READY score>=0.80",
                        message="; ".join(rationale_notes),
                    ),
                )
        previous = previous_map.get(symbol)

        provenance = dict(base_provenance)
        provenance.update(build_review_context(row))
        provenance.update(
            {
                "quality_policy_version": quality_policy,
                "entry_policy_version": entry_policy,
            }
        )
        if (resolved_quality, resolved_entry, resolved_action) != ("v1", "v1", "v1"):
            provenance["decision_policy_version"] = (
                f"q={resolved_quality},e={resolved_entry},a={resolved_action}"
            )
        for key in (
            "sic",
            "sic_description",
            "sector",
            "accounting_version",
            "watchlist_bucket",
            "watchlist_etfs",
            "cik",
            "filing_entity_name",
            "fundamental_submissions_sha256",
            "fundamental_companyfacts_raw_sha256",
            "fundamental_companyfacts_sha256",
            "fundamental_effective_sha256",
            "fundamental_operating_entity_detail",
            "fundamental_latest_periodic_filing_date",
            "fundamental_latest_periodic_form",
            "fundamental_latest_periodic_raw_form",
            "fundamental_latest_periodic_report_date",
            "fundamental_latest_periodic_accession",
            "fundamental_reporting_currency",
            "fundamental_source",
            "fundamental_edgartools_fallback_status",
            "fundamental_edgartools_fallback_version",
            "share_count_basis",
            "share_count_tag",
            "share_count_source_tag",
        ):
            value = _text(row.get(key))
            if value is not None:
                provenance[key] = value
        for key in (
            "fundamental_facts_cover_latest_periodic",
            "fundamental_currency_supported",
            "fundamental_edgartools_fallback_used",
            "fundamental_operating_entity_verified",
        ):
            value = row.get(key)
            if isinstance(value, bool):
                provenance[key] = value
        cik = issuer_cik(provenance.get("cik"))
        provenance.pop("previous_action_cik", None)
        if (
            previous and previous.symbol == symbol and previous.decision_date < decision_day
            and cik and cik == issuer_cik(previous.provenance.get("cik"))
        ):
            provenance["previous_action_cik"] = cik
        etf_count = _number(row.get("watchlist_etf_count"))
        official_close = _number((official_closes or {}).get(symbol))
        if (
            official_close is not None and official_close > 0
            and provenance.get("market_data_feed") == "sip"
            and provenance.get("market_data_mode") == "sip_eod"
            and entry.market_asof == decision_day
        ):
            provenance["official_sip_close"] = official_close
        if etf_count is not None:
            provenance["watchlist_etf_count"] = int(etf_count)
        # L2 scoring-inputs fingerprint: the full evidence row exactly as
        # scored, so equal grades from different inputs can never compare
        # SAME. Record-only; never influences the decision itself.
        try:
            scoring_sha = fingerprint_scoring_inputs(dict(row))
        except Exception:
            scoring_sha = None
        if scoring_sha is not None:
            provenance["identity_scoring_sha"] = scoring_sha
        fallback_fact_count = _number(
            row.get("fundamental_edgartools_fallback_fact_count")
        )
        if fallback_fact_count is not None:
            provenance["fundamental_edgartools_fallback_fact_count"] = int(
                fallback_fact_count
            )

        provisional.append(
            StockDecision(
                schema_version=DECISION_SCHEMA_VERSION,
                symbol=symbol,
                company_name=(
                    _text(row.get("company_name")) or _text(row.get("name"))
                ),
                decision_date=decision_day,
                generated_at_utc=str(generated_at_utc),
                quality=quality,
                entry=entry,
                action_state=action,
                priority=0,
                rationale=_dedupe_evidence(
                    (
                        *_rationale(
                            quality_positives=quality.positives,
                            quality_risks=quality.risks,
                            quality_missing=quality.missing,
                            entry_positives=entry.positives,
                            entry_risks=entry.risks,
                        ),
                        *action_rationale,
                    )
                ),
                review_trigger=_review_trigger(
                    action,
                    quality=quality,
                    action_version=resolved_action,
                ),
                source_lists=tuple(source_map.get(symbol, ())),
                provenance=provenance,
                previous_action_state=(
                    previous.action_state if previous is not None else None
                ),
                state_change_reason=_state_change_reason(
                    previous,
                    quality_grade=quality.grade,
                    entry_state=entry.state,
                    action_state=action,
                ),
            )
        )

    if resolved_action == "v2":
        return tuple(assign_action_priorities_v2(provisional))
    ordered = sorted(provisional, key=_priority_sort_key)
    return tuple(
        replace(decision, priority=index)
        for index, decision in enumerate(ordered, start=1)
    )


def select_weekly_attention(
    decisions: Iterable[StockDecision],
    *,
    cap: int = DEFAULT_ATTENTION_CAP,
) -> tuple[StockDecision, ...]:
    """Weekly list: current actionable/watch states plus explicit downgrades to AVOID."""
    ordered = sorted(tuple(decisions), key=lambda d: (d.priority, d.symbol))
    selected = [
        decision
        for decision in ordered
        if decision.action_state is not ActionState.AVOID
        or (
            decision.previous_action_state is not None
            and decision.previous_action_state is not ActionState.AVOID
        )
    ]
    return tuple(selected[: max(1, int(cap))])


def select_daily_attention(
    decisions: Iterable[StockDecision],
    *,
    cap: int = DEFAULT_ATTENTION_CAP,
    previous_daily_symbols: Iterable[str] | None = None,
    reasons: dict[str, str] | None = None,
) -> tuple[StockDecision, ...]:
    """Daily list: S2 confirm_1_2_safe when prior-list context is supplied.

    ``previous_daily_symbols is None`` keeps the legacy behaviour exactly
    (state-change emphasis, weekly fallback without history). Passing the
    previous daily list enables the asymmetric policy: N=1 entries, soft
    exits held for one grace day, and hard damage removed immediately.
    """
    ordered = sorted(tuple(decisions), key=lambda d: (d.priority, d.symbol))
    resolved_cap = max(1, int(cap))

    prior_symbols = previous_daily_symbols if previous_daily_symbols is not None else ()
    incumbents = {str(s).strip().upper() for s in prior_symbols if str(s).strip()}
    if reasons is not None:
        reasons.update((d.symbol, "conditions_not_met") for d in ordered)
    if not incumbents:
        has_history = any(d.previous_action_state is not None for d in ordered)
        if previous_daily_symbols is not None or not has_history:
            fallback = select_weekly_attention(ordered, cap=cap)
            if reasons is not None:
                eligible = select_weekly_attention(ordered, cap=len(ordered))
                reasons.update((d.symbol, "outside_capacity") for d in eligible)
                reasons.update((d.symbol, "weekly_fallback") for d in fallback)
            return fallback
        selected = [
            decision
            for decision in ordered
            if decision.action_state is ActionState.PRIORITY_REVIEW
            or decision.state_change_reason is not None
        ]
        if reasons is not None:
            reasons.update((d.symbol, "outside_capacity") for d in selected[resolved_cap:])
            reasons.update((d.symbol, "priority_or_change") for d in selected[:resolved_cap])
        return tuple(selected[:resolved_cap])

    keep: list[StockDecision] = []
    for decision in ordered:
        if decision.symbol not in incumbents:
            continue
        if (
            decision.action_state is ActionState.PRIORITY_REVIEW
            or is_soft_exit_grace_eligible(decision, incumbents)
        ):
            keep.append(decision)

    candidates = [
        decision
        for decision in ordered
        if decision.symbol not in incumbents
        and decision.action_state is ActionState.PRIORITY_REVIEW
    ]
    selected = (keep + candidates)[:resolved_cap]
    if reasons is not None:
        reasons.update((d.symbol, "outside_capacity") for d in keep + candidates)
        for decision in selected:
            if decision.symbol not in incumbents:
                reason = "new_priority_slot"
            elif decision.action_state is ActionState.PRIORITY_REVIEW:
                reason = "retained_priority"
            else:
                reason = "grace"
            reasons[decision.symbol] = reason
    return tuple(
        sorted(
            selected,
            key=lambda d: (
                0 if d.action_state is ActionState.PRIORITY_REVIEW else 1,
                d.priority,
                d.symbol,
            ),
        )
    )


def decisions_by_symbol(
    decisions: Iterable[StockDecision],
) -> dict[str, StockDecision]:
    return {decision.symbol: decision for decision in decisions}
