"""Point-in-time research views derived from canonical decisions and actual daily membership."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from typing import Any, Sequence

from ai_value_scanner.market_calendar import latest_completed_session, session_open_utc
from ai_value_scanner.fundamentals.accounting import finite_number
from .action import H3_PRE_EARNINGS_PRIORITY_PENALTY, assign_action_priorities_v2
from .attention import DAILY_ATTENTION_STABILITY_POLICY_VERSION, decision_metric_value, is_hard_damage_for_retention
from .entry import ENTRY_POLICY_VERSION, defensive_confirmation_gates
from .integrated import select_daily_attention
from .model import ActionState, EntryState, QualityGrade, StockDecision
from .review import issuer_cik

PRIORITY = ActionState.PRIORITY_REVIEW
DISCOVERY_SLOTS = 3


@dataclass
class ResearchArchive:
    manifest: dict
    decisions: tuple[StockDecision, ...]
    digest: str
    manifest_digest: str = ""
    decisions_digest: str = ""
    exclusions: tuple[dict, ...] = ()

    @property
    def day(self) -> str:
        return self.manifest["decision_date"]

    @property
    def daily(self) -> list[str]:
        return self.manifest["daily_symbols"]


def prior_session(day: str) -> str:
    return latest_completed_session(session_open_utc(date.fromisoformat(day))).isoformat()


def comparable_archives(current: ResearchArchive, previous: ResearchArchive | None) -> bool:
    if previous is None or previous.day != prior_session(current.day):
        return False
    fields = ("strategy_style", "quality_policy_version", "entry_policy_version",
              "decision_policy_version", "stability_policy_version")
    if not all(current.manifest.get(k) and current.manifest[k] == previous.manifest.get(k) for k in fields):
        return False
    for item in (current, previous):
        source = item.manifest.get("input_provenance", {})
        if (source.get("market_data_mode"), source.get("market_data_feed")) != ("sip_eod", "sip"):
            return False
    try:
        times = [datetime.fromisoformat(a.manifest["generated_at_utc"].replace("Z", "+00:00"))
                 for a in (previous, current)]
        return all(t.utcoffset() is not None for t in times) and times[0] <= times[1]
    except (AttributeError, KeyError, ValueError):
        return False


def filing(d: StockDecision) -> str | None:
    return d.provenance.get("fundamental_latest_periodic_accession") or None


def _codes(items) -> tuple[str, ...]:
    return tuple(sorted({item.code for item in items}))


def _risk_signature(d: StockDecision) -> tuple:
    gates = {(g.gate_key, g.status) for g in d.entry.gate_results if g.blocking}
    return _codes(d.quality.risks), _codes(d.quality.missing), _codes(d.entry.risks), tuple(sorted(gates))


def _stable(d: StockDecision, old: StockDecision) -> bool:
    return bool(filing(d) and filing(d) == filing(old) and d.quality.grade == old.quality.grade
                and d.entry.state == old.entry.state and d.action_state == old.action_state
                and _risk_signature(d) == _risk_signature(old))


def _changes(d: StockDecision, old: StockDecision | None) -> dict[str, Any]:
    if old is None:
        return {"comparable": False}
    parts = d.quality.component_scores
    before = old.quality.component_scores
    changed = {k: [before.get(k), parts.get(k)] for k in sorted(before.keys() | parts.keys())
               if before.get(k) != parts.get(k)}
    accession, prior_accession = filing(d), filing(old)
    new_filing = bool(accession and prior_accession and accession != prior_accession)
    # A changed accession identifies a new filing. A digest alone can also change on
    # parser updates; describe the change in the recorded evidence, not its cause.
    evidence = d.provenance.get("fundamental_effective_sha256")
    prior_evidence = old.provenance.get("fundamental_effective_sha256")
    return {
        "comparable": True, "from": old.decision_date, "parts": changed, "newFiling": new_filing,
        "filingComparable": bool(accession and prior_accession), "oldFiling": prior_accession,
        "evidenceComparable": bool(evidence and prior_evidence),
        "financialEvidence": bool(evidence and prior_evidence and evidence != prior_evidence),
        "grade": [old.quality.grade.value, d.quality.grade.value],
        "confidence": [old.quality.confidence, d.quality.confidence],
        "entry": [old.entry.state.value, d.entry.state.value],
        "action": [old.action_state.value, d.action_state.value],
        "coverage": _codes(old.quality.missing) != _codes(d.quality.missing),
        "risks": _risk_signature(old) != _risk_signature(d),
        "oldBlockers": [g.gate_key for g in old.entry.gate_results if g.blocking],
    }


def entry_explanation(d: StockDecision) -> tuple[list[dict], list[dict]]:
    gates = {g.gate_key: g for g in d.entry.gate_results}
    blockers = [{"key": g.gate_key, "status": g.status, "label": g.gate_label,
                 "observed": g.observed, "target": g.target} for g in gates.values() if g.blocking]
    regime = gates.get("market_regime")
    if regime is None:
        return blockers, []
    legs = regime.components
    if not legs and regime.policy_version == ENTRY_POLICY_VERSION and any(
        r.code == "defensive_market_regime" for r in d.entry.risks
    ):
        # Restore only the constituents for which the old archive saved an observation.
        metrics = {g.metric: g.observed for g in gates.values() if isinstance(g.observed, (int, float))}
        legs = defensive_confirmation_gates(metrics.get("relative_strength_60d_qqq"), metrics.get("return_20d"),
                                           archived_rounded=True)
    return blockers, [{"metric": leg.metric, "observed": leg.observed, "target": leg.target,
                       "status": leg.status, "date": d.entry.market_asof} for leg in legs]


def _record(d: StockDecision, old: StockDecision | None, reason: str) -> dict:
    blockers, legs = entry_explanation(d)
    valuation = d.quality.component_scores.get("valuation_context")
    p = d.provenance
    cash = finite_number(p.get("review_ocf_growth"))
    cash_basis = p.get("review_ocf_direction")
    if not isinstance(cash_basis, str):
        cash_basis = None
    if cash is None:
        cash = decision_metric_value(d, "operating_cash_flow_yoy")
        for item in (*d.quality.positives, *d.quality.risks):
            if item.metric == "operating_cash_flow_yoy":
                if item.code.endswith(("_strong", "_weak")) and "negative" not in item.message:
                    cash_basis = "positive_base"
                elif item.code.endswith(("_loss_widened", "_loss_narrowed")):
                    cash_basis = "both_negative"
                break
    return {
        "symbol": d.symbol, "name": d.company_name, "cik": issuer_cik(p.get("cik")), "rank": d.priority,
        "grade": d.quality.grade.value, "entry": d.entry.state.value, "action": d.action_state.value,
        "reason": reason, "trigger": d.review_trigger, "change": _changes(d, old),
        "filing": filing(d), "filingDate": p.get("fundamental_latest_periodic_filing_date") or d.quality.data_asof,
        "marketDate": d.entry.market_asof, "confidence": d.quality.confidence,
        "operating": {k: v for k, v in d.quality.component_scores.items() if k != "valuation_context"},
        "valuation": valuation, "close": finite_number(p.get("official_sip_close")),
        "pe": finite_number(p.get("review_adjusted_pe_base")), "valuationBasis": p.get("review_valuation_basis"),
        "cashGrowth": cash, "cashBasis": cash_basis,
        "unavailable": (d.quality.grade is QualityGrade.UNRATED or d.entry.state is EntryState.INSUFFICIENT_DATA
                        or d.entry.market_asof != d.decision_date),
        "hard": is_hard_damage_for_retention(d) or d.action_state is ActionState.AVOID,
        "coverageGaps": list(_codes(d.quality.missing)), "blockers": blockers, "marketLegs": legs,
        "qualityEvidence": [item.message for item in d.quality.positives[:2]],
        "actionBlockers": [{"label": g.label, "observed": g.observed, "target": g.target}
                           for g in d.review_conditions if g.blocking and g.route in {"quality_b_route", "priority_review"}],
        "risks": [item.message for item in (*d.quality.risks, *d.entry.risks)[:3]],
    }


def _selection_impact(current: ResearchArchive, previous_daily: list[str], cap: int,
                      penalty: float, decisions: Sequence[StockDecision]) -> dict:
    ranked = assign_action_priorities_v2(decisions, pre_earnings_penalty=penalty)
    after = select_daily_attention(ranked, cap=cap, previous_daily_symbols=previous_daily)
    selected = [d.symbol for d in after]
    before = current.daily
    lookup = {d.symbol: d for d in decisions}
    def cash(symbols):
        return cap - sum(lookup[s].action_state is PRIORITY and lookup[s].entry.state is EntryState.ENTRY_READY
                         for s in symbols)
    return {"penalty": penalty, "before": before, "after": selected, "added": [s for s in selected if s not in before],
            "removed": [s for s in before if s not in selected], "cap": cap, "cashBefore": cash(before),
            "cashAfter": cash(selected), "pool": len(decisions),
            "rankChanged": sum(d.priority != lookup[d.symbol].priority for d in ranked)}


def build_research_day(current: ResearchArchive, previous: ResearchArchive | None,
                       penalties: Sequence[float] = ()) -> dict:
    """Build the two equal-capacity reading views with no prices or decisions after this session."""
    if not comparable_archives(current, previous):
        previous = None
    prior = {d.symbol: d for d in previous.decisions} if previous else {}
    incumbents = set(previous.daily) if previous else set()
    daily = current.daily
    daily_set = set(daily)
    exclusions = current.exclusions
    retained = daily_set & incumbents
    inputs = current.manifest.get("input_provenance", {})
    observed_cap = max(1, len(daily), len(current.manifest["weekly_symbols"]))
    recorded_cap = inputs.get("decision_attention_cap")
    cap = recorded_cap if type(recorded_cap) is int and recorded_cap >= observed_cap else observed_cap
    reasons: dict[str, str] = {}
    baseline_matches = False
    if previous and current.manifest.get("stability_policy_version") == DAILY_ATTENTION_STABILITY_POLICY_VERSION:
        baseline = select_daily_attention(current.decisions, cap=cap, previous_daily_symbols=previous.daily, reasons=reasons)
        baseline_matches = [d.symbol for d in baseline] == daily
        if not baseline_matches:
            reasons.clear()
    upgrades, stable, records = [], [], []
    ranked = sorted(current.decisions, key=lambda d: (d.priority, d.symbol))
    for d in ranked:
        old = prior.get(d.symbol)
        cik = issuer_cik(d.provenance.get("cik"))
        if old and (not cik or issuer_cik(old.provenance.get("cik")) != cik):
            old = None
        if old and old.action_state is not PRIORITY and d.action_state is PRIORITY:
            upgrades.append(d.symbol)
        if old and d.symbol in retained and _stable(d, old):
            stable.append(d.symbol)
        reason = reasons.get(d.symbol, "archived_member" if d.symbol in daily_set else "unverified_position")
        if d.symbol in incumbents and old is None:
            reason = "unverified_position"
        records.append(_record(d, old, reason))
    additions = [s for s in upgrades if s not in daily_set][:min(DISCOVERY_SLOTS, len(stable))]
    moved = list(reversed(stable))[:len(additions)]
    discovery_set = (daily_set - set(moved)) | set(additions)
    discovery = [d.symbol for d in ranked if d.symbol in discovery_set] if additions else list(daily)
    universe = current.manifest.get("candidate_universe")
    if universe is None:
        universe = {}
    complete = (universe.get("contract_version") == "candidate_universe_v1_2026-10-11"
                and universe.get("discovery_unique_symbols") == len(records) + len(exclusions)
                and universe.get("excluded_symbols") == len(exclusions))
    known_policy = (current.manifest.get("decision_policy_version") == "v2" and
                    [(d.symbol, d.priority) for d in assign_action_priorities_v2(ranked)] ==
                    [(d.symbol, d.priority) for d in ranked])
    scenarios = []
    if previous and baseline_matches and known_policy:
        for penalty in dict.fromkeys((H3_PRE_EARNINGS_PRIORITY_PENALTY, 0.0, 0.12, *penalties)):
            if not isfinite(penalty) or not 0 <= penalty <= 1:
                raise ValueError("pre-earnings penalty must be between 0 and 1")
            scenarios.append(_selection_impact(current, previous.daily, cap, penalty, ranked))
    prior_daily = previous.daily if previous else []
    identified = {r["symbol"] for r in records if r["change"]["comparable"]}
    topic_paused = current.manifest.get("input_provenance", {}).get("legacy_lists_paused")
    short_summary = current.manifest.get("short_research") or {}
    return {
        "schemaVersion": 1, "day": current.day, "digest": current.digest, "manifestDigest": current.manifest_digest,
        "decisionsDigest": current.decisions_digest, "previousDay": prior_session(current.day),
        "previousDigest": previous.digest if previous else None,
        "configChanged": bool(previous and previous.manifest.get("config_fingerprint") != current.manifest.get("config_fingerprint")),
        "previousDaily": prior_daily,
        "newMembers": [s for s in daily if s not in incumbents] if previous else [],
        "departed": [s for s in prior_daily if s not in daily_set] if previous else [],
        "identityUnknown": [s for s in daily if s in incumbents and s not in identified] if previous else [],
        "previousPriorityCount": sum(prior[s].action_state is PRIORITY for s in prior_daily) if previous else None,
        "priorityCount": sum(d.symbol in daily_set and d.action_state is PRIORITY for d in ranked),
        "poolPriority": sum(d.action_state is PRIORITY for d in ranked),
        "topicPaused": topic_paused, "topicCounts": {
            k: sum(k in d.source_lists for d in ranked) for k in ("low_value", "momentum", "industry_trend")},
        "downside": short_summary.get("status"), "downsideCount": short_summary.get("selected_count"),
        "generated": current.manifest.get("generated_at_utc"), "prefilter": {
            k: universe.get(k) for k in ("min_price", "min_dollar_volume")},
        "capRecorded": type(recorded_cap) is int and recorded_cap == cap,
        "momentumByChannel": inputs.get("momentum_min_return_20d_by_channel"),
        "policy": [current.manifest.get(k) for k in ("decision_policy_version", "quality_policy_version",
                                                      "entry_policy_version", "stability_policy_version")],
        "daily": daily, "weekly": current.manifest["weekly_symbols"], "discovery": discovery,
        "upgrades": upgrades, "added": additions, "moved": moved, "records": records,
        "completeUniverse": complete,
        "exclusions": [{"symbol": x["symbol"], "stage": x.get("exclusion_stage"), "reason": x.get("reason_code"),
                        "price": finite_number(x.get("price")), "volume": finite_number(x.get("dollar_volume")),
                        "cik": issuer_cik(x.get("cik"))} for x in exclusions],
        "scenarios": scenarios,
    }
