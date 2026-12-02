from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from html import escape

from ai_value_scanner.decision.model import EvidenceItem, ReviewCondition, StockDecision
from ai_value_scanner.decision.view_model import (
    StockCardViewModel,
    build_snapshot_view_model,
    build_stock_card_view_model,
    format_metric_value,
    sanitize_relative_display,
)
from ai_value_scanner.reporting.review_brief import judgment, report_decision
from ai_value_scanner.reporting.revisions import (
    MEDIUM_FINANCIAL_RENDERER_REVISIONS,
    JUDGMENT_RENDERER_REVISIONS,
    GROUPED_RESEARCH_RENDERER_REVISIONS,
    REPORT_RENDERER_REVISION,
)
from ai_value_scanner.reporting.short_research import (
    SHORT_CSV_LINK,
    render_short_snapshot_section,
    render_unavailable_short_snapshot_section,
)
from ai_value_scanner.research.short_research_v1 import (
    STATUS_UNAVAILABLE,
    ShortResearchResult,
)


def render_scan_list_context(*, legacy_lists_paused: bool = False) -> list[str]:
    lines = [
        "- **How to read the lists** · The Action List prioritizes the eligible scan pool by "
        "Company Quality and Entry Quality. Low-Value, Industry-Trend and Momentum run separately "
        "and provide source tags."
    ]
    if legacy_lists_paused:
        lines.append(
            "- **Legacy lists paused** · The benchmark closed below its configured moving average. "
            "All three screens share this gate. The Action List applies stricter defensive entry rules to individual stocks."
        )
    return lines


def _display(value: object | None) -> str:
    if value is None or value == "":
        return "n/a"
    return str(value).replace("\n", " ")


def _render_decision_summary(decision: StockDecision, *, heading_level: int) -> list[str]:
    heading = "#" * heading_level
    company = f" — {decision.company_name}" if decision.company_name else ""
    lines = [f"{heading} {decision.symbol}{company}", ""]
    lines.extend(
        [
            f"- Decision date: {decision.decision_date}",
            f"- Company Quality: {decision.quality.grade.value}",
            f"- Entry Quality: {decision.entry.state.value}",
            f"- Action State: {decision.action_state.value}",
            f"- Priority: {decision.priority}",
            f"- Fundamental data as-of: {_display(decision.quality.data_asof)}",
            f"- Market data as-of: {_display(decision.entry.market_asof)}",
            f"- Review trigger: {_display(decision.review_trigger)}",
            f"- Previous action: {_display(decision.previous_action_state.value if decision.previous_action_state else None)}",
            f"- State change reason: {_display(decision.state_change_reason)}",
        ]
    )
    return lines


def _render_evidence(items: Iterable[EvidenceItem]) -> list[str]:
    rendered: list[str] = []
    for item in items:
        details: list[str] = [f"polarity={item.polarity}"]
        if item.metric is not None:
            details.append(f"metric={item.metric}")
        if item.value is not None:
            details.append(f"value={item.value}")
        if item.threshold is not None:
            details.append(f"threshold={item.threshold}")
        rendered.append(
            f"- `{item.code}` — {item.label}: {item.message} ({'; '.join(details)})"
        )
    if not rendered:
        rendered.append("- none")
    return rendered


def _rationale_by_polarity(
    decision: StockDecision,
) -> tuple[tuple[EvidenceItem, ...], tuple[EvidenceItem, ...]]:
    positives = tuple(
        item for item in decision.rationale if item.polarity == "positive"
    )
    counter = tuple(
        item
        for item in decision.rationale
        if item.polarity in {"negative", "missing", "neutral"}
    )
    return positives, counter


# Static, policy-derived one-line structural meanings. They name metrics,
# never numbers: concrete values always come from the decision's own
# evidence, so these lines cannot drift when thresholds change.
_ENTRY_STATE_ONE_LINERS = {
    "ENTRY_READY": (
        "Price holds above its long-term trend inside the readiness band "
        "with non-negative momentum — a healthy structure that is not "
        "overextended."
    ),
    "WATCH_PULLBACK": (
        "Price is extended above trend after a strong run — healthy, but "
        "chasing it here means paying up; wait for normalization toward "
        "the band."
    ),
    "WATCH_BREAKOUT": (
        "A mixed remainder, not a single chart story: not damaged and not "
        "overextended, but missing at least one readiness condition — read "
        "the unmet conditions below instead of assuming a basing pattern."
    ),
    "TREND_DAMAGED": (
        "Price is below its long-term trend with weak momentum — the "
        "structure is damaged; do not time an entry on price alone."
    ),
    "INSUFFICIENT_DATA": (
        "Market evidence is insufficient to judge structure — no timing "
        "call can be made from this state."
    ),
}

_ENTRY_STATE_WATCH = {
    "ENTRY_READY": "Watch for loss of the readiness band or momentum breakdown.",
    "WATCH_PULLBACK": "Watch for normalization toward the band without trend damage.",
    "WATCH_BREAKOUT": "Watch for confirmation into ENTRY_READY or deterioration into TREND_DAMAGED.",
    "TREND_DAMAGED": "Watch for trend repair (reclaim of long-term average with momentum).",
    "INSUFFICIENT_DATA": "Watch for market-data coverage to be restored.",
}

_IDENTITY_CODE = "operating_entity_unverified"
_SEVERE_STALE_CODES = {"fundamental_data_severely_stale", "market_data_severely_stale"}
_STALE_CODES = {
    "fundamental_data_severely_stale",
    "fundamental_data_stale",
    "market_data_severely_stale",
    "market_data_stale",
}

# Generic applicability caveat. It names model FAMILIES from the research
# protocol, never individual tickers, and never assigns a business model:
# the decision object carries no verified classification to do so.
_APPLICABILITY_CAVEAT = (
    "Company Quality v1 is one common financial-quality core. Specialist "
    "accounting semantics (banks, brokers, insurers, REITs, foreign or "
    "unsupported reporting models) are pending independent review; until "
    "then, cross-model comparability is UNVERIFIED for every decision, "
    "and this grade must not be read as sector-relative quality."
)


def _top(items: tuple[EvidenceItem, ...], n: int) -> tuple[EvidenceItem, ...]:
    return tuple(items[: max(0, n)])


def _codes(items: tuple[EvidenceItem, ...]) -> set[str]:
    return {item.code for item in items}


def _attention_flags(decision: StockDecision) -> list[str]:
    """Human-review warnings derived ONLY from the decision's own evidence."""
    flags: list[str] = []
    if _IDENTITY_CODE in _codes(decision.quality.missing):
        flags.append(
            "Filing-entity identity UNVERIFIED: the ticker->CIK binding does "
            "not verifiably represent the operating issuer. Do not treat "
            "this grade as a reliable company judgement."
        )
    severe = sorted(
        (_codes(decision.quality.risks) | _codes(decision.entry.risks))
        & _SEVERE_STALE_CODES
    )
    if severe:
        flags.append(
            "Data severely stale (" + ", ".join(severe) + "): treat all "
            "levels below as indicative, not current."
        )
    elif any(
        c in _STALE_CODES
        for c in (_codes(decision.quality.risks) | _codes(decision.entry.risks))
    ):
        flags.append("Data ageing: check as-of dates before acting on this review.")
    if decision.quality.grade.value == "UNRATED":
        flags.append(
            "Company Quality UNRATED: no reliable company judgement exists; "
            "see Missing Evidence for what to supplement."
        )
    if decision.entry.state.value == "INSUFFICIENT_DATA":
        flags.append("Entry evidence insufficient: no timing call can be made.")
    if "market_asof_missing" in _codes(decision.entry.risks) or (
        "fundamental_data_asof_missing" in _codes(decision.quality.missing)
    ):
        flags.append(
            "Data as-of MISSING: a required date is absent, so freshness "
            "cannot be verified — do not read this review as current."
        )
    return flags


def _next_review_lines(decision: StockDecision) -> list[str]:
    lines = [f"- Trigger: {_display(decision.review_trigger)}"]
    for item in decision.quality.missing[:3]:
        lines.append(f"- Supplement: {item.label} ({item.code}).")
    if any(
        c in _STALE_CODES
        for c in (_codes(decision.quality.risks) | _codes(decision.entry.risks))
    ):
        lines.append("- Refresh after the next periodic filing / market session.")
    watch = _ENTRY_STATE_WATCH.get(decision.entry.state.value)
    if watch:
        lines.append(f"- Structure: {watch}")
    return lines


_READY_AGE_REASONS = {
    "archive_boundary": "archive starts in this Ready spell",
    "missing_prior_session": "prior trading session missing or unavailable",
    "security_missing_in_prior_snapshot": "security absent from prior snapshot",
    "security_identity_unverified_or_changed": "security identity changed or could not be verified",
    "feed_or_policy_changed": "feed or decision policy changed",
    "feed_or_policy_unverified": "feed or decision policy could not be verified",
    "prior_entry_data_unavailable": "prior Entry data unavailable",
}


def _ready_age_text(decision: StockDecision) -> str:
    age = decision.ready_age
    if age is None:
        return "not recorded"
    if age.first_ready_session is not None:
        return f"{age.sessions} trading session(s) · confirmed {age.first_ready_session}"
    if age.sessions:
        reason = _READY_AGE_REASONS.get(age.reason, age.reason)
        return f"at least {age.sessions} trading session(s) · observed since {age.observed_since} · {reason}"
    if age.reason.startswith("ready_reset_to_"):
        return f"reset this session · {decision.entry.state.value}"
    if age.reason == "current_entry_data_unavailable":
        return "unavailable for this session"
    return "inactive"


def _review_observed(condition: ReviewCondition) -> str:
    if condition.route == "quality_b_route" and isinstance(condition.observed, (int, float)):
        return f"{condition.observed:.4g}"
    return format_metric_value(condition.metric, condition.observed)


def _review_lines(decision: StockDecision, *, compact: bool) -> list[str]:
    if not decision.review_conditions and decision.ready_age is None:
        return []
    lines = [f"- **Ready age** · {_ready_age_text(decision)}"]
    if compact:
        conditions = [item for item in decision.review_conditions if item.blocking]
        if not conditions and decision.quality.grade.value == "B":
            conditions = [item for item in decision.review_conditions if item.route == "quality_b_route"]
        for item in conditions[:3]:
            lines.append(f"- **{_plain(item.label)}** · {_review_observed(item)} / {_plain(item.target)} · {item.status}")
        return lines
    if decision.review_conditions:
        lines.extend([
            "", "| Condition | Direction | Observed | Comparison | Target | Margin¹ | Result | As of | Evidence |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ])
        for item in decision.review_conditions:
            margin = None if item.margin is None else f"{item.margin:+.6g}"
            status = f"{item.status} (blocking)" if item.blocking else item.status
            cells = (item.label, item.direction, _review_observed(item), item.comparison, item.target,
                     margin, status, item.data_asof, item.reason)
            lines.append("| " + " | ".join(_tcell(value) for value in cells) + " |")
        lines.extend(["", "¹ Margin uses the underlying metric unit (decimal values for percentages)."])
    lines.append("")
    return lines


def _swing_lines(decision: StockDecision, *, compact: bool) -> list[str]:
    review = decision.swing_review
    if review is None:
        return []
    labels = {
        "confirmed": "Confirmed", "watching": "Watching", "invalidated": "Invalidated",
        "insufficient": "Evidence unavailable",
    }
    lines = [] if compact else ["", "## SIP Close Swing Review", ""]
    for key, title in (("breakout", "Breakout"), ("pullback", "Pullback reclaim")):
        item = review["patterns"][key]
        state = item["state"]
        line = f"- **{title}** · {labels[state['status']]} · `{state['reason']}`"
        if state["confirmed"]:
            line += f" · confirmed {state['confirmed']}"
        if state["ended"]:
            line += f" · ended {state['ended']}"
        if state["stop"] is not None:
            line += f" · S {state['stop']:.2f}"
        if state["resistance"]:
            line += f" · R {state['resistance']['price']:.2f}"
        elif state["status"] == "confirmed":
            line += " · R unavailable"
        lines.append(line)
        if compact:
            continue
        if state["reference_price"] is not None:
            lines.append(f"  - Confirmation close {state['reference_price']:.2f}.")
        if state["resistance"]:
            ref = state["resistance"]
            lines.append(
                f"  - Resistance formed {ref['formed_session']} and confirmed {ref['confirmed_session']} · `{ref['source']}`."
            )
        if item["space"]:
            space = item["space"]
            upside = f"{space['upside']:.2f}" if space["upside"] is not None else "n/a"
            ratio = f"{space['reward_risk']:.2f}" if space["reward_risk"] is not None else "n/a"
            lines.append(f"  - Close {space['price']:.2f} · P−S {space['risk']:.2f} · R−P {upside} · reward/risk {ratio} · `{space['status']}`.")
    if not compact:
        weekly = review["weekly"]
        if weekly:
            change = f"{weekly['change']:+.2%}" if weekly["change"] is not None else "n/a"
            lines.append(f"- Completed week ending {weekly['completed_week_end']} · close {weekly['close']:.2f} · weekly change {change}.")
        fundamental_day = review.get("fundamental_asof")
        age = ""
        if fundamental_day:
            try:
                age_days = (date.fromisoformat(decision.decision_date) - date.fromisoformat(fundamental_day)).days
                if age_days >= 0:
                    age = f" · {age_days} calendar days old"
            except ValueError:
                pass
        lines.append(f"- Latest filing {_plain(review.get('latest_filing_date'))} · fundamental evidence as of {_plain(fundamental_day)}{age}.")
    calendar = review.get("calendar") or {}
    events = calendar.get("events") or []
    if events:
        for event in events[:1] if compact else events:
            lines.append(
                f"- **Scheduled event** · {escape(_plain(event['event_type']))} · {_plain(event['event_date'])}"
                f" · {event['session']} · {event['certainty']}"
                + ("" if compact else f" · first known {event['first_known_at_utc']} · {escape(_plain(event['source']))}")
            )
    else:
        lines.append("- **Scheduled event** · unknown")
    if not compact:
        for event in calendar.get("elapsed_events", ()):
            lines.append(f"- **Elapsed event window** · {escape(_plain(event['event_type']))} · {event['event_date']} · {event['session']}")
        lines.append("")
    return lines


def _medium_lines(decision: StockDecision, *, compact: bool) -> list[str]:
    review = decision.medium_review
    if review is None:
        return []

    def pct(value) -> str:
        return "unavailable" if value is None else f"{value:+.2%}"

    lines = [] if compact else ["", "## Midterm and SIC Peer Context", ""]
    weekly = review["completed_week"]
    lines.append(
        f"- **20–60 session context** · SIC {review['sic2'] or 'unknown'} · "
        f"completed weekly close vs 10-week SMA {pct(weekly['relative_to_sma10'] if weekly else None)} · "
        f"60d vs QQQ {pct(review['relative_to_qqq_60d'])}"
    )
    if review["divergence"]:
        lines.append("- Short setup confirmed while the last completed weekly close is below its 10-week SMA.")
    if compact:
        return lines
    lines.extend([
        "", "| Window | Stock vs peers | Peers vs QQQ | Positive peers | Valid / eligible issuers | Coverage | Evidence gap |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ])
    for horizon in ("5", "20"):
        item = review["horizons"][horizon]
        lines.append(
            f"| {horizon}d | {pct(item['stock_minus_peer'])} | {pct(item['peer_minus_qqq'])} | "
            f"{pct(item['peer_positive_share'])} | {item['effective_peers']} / {item['eligible_peers']} | "
            f"{pct(item['coverage'])} | {_tcell(item['reason'])} |"
        )
    lines.extend(["", f"- SIC observed by {review['classification_asof']} · {review['classification_source']}.", ""])
    return lines


def _financial_review_lines(decision: StockDecision) -> list[str]:
    from ai_value_scanner.fundamentals.coverage import business_context

    review = decision.financial_review
    lines = []
    if review:
        lines.extend([
            "", "## Exact Filing Research", "",
            f"- {review['form']} · accession {review['accession']} · period ended {review['period_end']} · {review['currency']}.",
            f"- Shadow coverage status `{review['status']}` · reason `{review['reason'] or 'same_period_core_recovered'}`.",
        ])
        labels = (
            ("fcf_per_current_share", "FCF per period-end share"),
            ("dilution_yoy", "Share change vs year-ago period"),
            ("nonoperating_gain", "Disclosed nonoperating gain"),
            ("enterprise_value_to_normalized_ebitda", "EV / normalized EBITDA"),
        )
        for field, label in labels:
            value = review["metrics"][field]
            shown = "unavailable" if value is None else f"{value:+.2%}" if field == "dilution_yoy" else f"{value:,.2f}"
            lines.append(f"- {label} · {shown}")
        lines.append("")
    if review is not None or decision.medium_review is not None:
        context = review["business_context"] if review else business_context(decision.provenance.get("sic"))
        if context["review_metrics"]:
            lines.extend(["", f"- **Specialist financial review** · `{context['model']}` · {', '.join(context['review_metrics'])}.", ""])
    return lines


FOLLOWED_OUTCOMES = {
    "trend_damaged": "trend damaged",
    "quality_weakened": "Company Quality grade weakened",
    "quality_data_unavailable": "Company Quality could no longer be rated",
    "entry_data_unavailable": "Entry data became unavailable",
    "left_daily_hard_damage": "left daily list after hard damage",
    "left_daily_ranking_cutoff": "left daily list at the ranking cutoff",
    "left_daily_ineligible": "left daily list after loss of eligibility or end of grace",
    "grace_retained": "retained for one session under S2 grace",
    "entered_daily": "entered daily list",
    "off_daily_capacity": "eligible for Priority Review · no slot under daily list retention and ranking",
}


def _followed_stock_lines(
    followed_stocks: Iterable[Mapping[str, object]] | None,
    detailed_subdir: str,
    decisions: Iterable[StockDecision],
    unavailable: str | None = None,
) -> list[str]:
    if unavailable is not None:
        return ["## Followed Stocks", "", f"- Unavailable · `{unavailable}`", ""]
    if followed_stocks is None:
        return []
    by_symbol = {decision.symbol: decision for decision in decisions}
    lines = ["## Followed Stocks", ""]
    for row in followed_stocks:
        symbol = row["symbol"]
        if row["detail"]:
            link = f"[{symbol}](./{detailed_subdir.strip('/')}/{symbol}.md)"
            state = f"{row['action']} · {row['entry']} · Quality {row['quality']} · rank {row['priority']}"
            state += " · on daily list" if row["in_daily"] else " · off daily list"
        else:
            link = f"**{symbol}**"
            if row["status"] == "excluded":
                state = f"[Excluded](./universe_exclusions.jsonl) · `{row['exclusion_reason']}`"
            elif row["status"] == "missing_from_scan":
                state = "Missing from scan · no decision or exclusion record"
            else:
                state = "Security identity changed or could not be verified"
            aliases = row.get("same_issuer_symbols", [])
            if aliases:
                state += " · same issuer seen under " + ", ".join(aliases)
        outcomes = [FOLLOWED_OUTCOMES[code] for code in row["changes"]]
        if outcomes:
            state += " · " + " · ".join(outcomes)
        reason = escape(_plain(row["reason"]), quote=False)
        lines.append(f"- {link} · {state} · Following since {str(row['added_at_utc'])[:10]} · {reason}")
        decision = by_symbol.get(symbol) if row["detail"] else None
        if decision is not None and not row["in_daily"]:
            lines.extend(f"  {line}" for line in _review_lines(decision, compact=True))
    if len(lines) == 2:
        lines.append("- No followed securities as of this snapshot.")
    return [*lines, ""]


def _applicability_lines(decision: StockDecision) -> list[str]:
    lines = ["- " + _APPLICABILITY_CAVEAT]
    unverified = (
        _IDENTITY_CODE in _codes(decision.quality.missing)
        or decision.quality.grade.value == "UNRATED"
        or float(decision.quality.confidence or 0.0) < 0.5
    )
    if unverified:
        lines.append(
            "- Applicability for THIS decision: UNVERIFIED — do not compare "
            "this grade across business models or against sector peers."
        )
    else:
        lines.append(
            "- Applicability for THIS decision: not disproven, but still "
            "unverified across business models — compare with caution."
        )
    return lines


def _data_state_lines(decision: StockDecision) -> list[str]:
    if decision.quality.data_asof is None or decision.entry.market_asof is None:
        state = "as-of MISSING"
    elif _codes(decision.quality.risks) & _SEVERE_STALE_CODES or _codes(
        decision.entry.risks
    ) & _SEVERE_STALE_CODES:
        state = "SEVERELY STALE"
    elif any(
        c in _STALE_CODES
        for c in (_codes(decision.quality.risks) | _codes(decision.entry.risks))
    ):
        state = "ageing"
    else:
        state = "fresh"
    if decision.quality.missing:
        state += f"; {len(decision.quality.missing)} missing evidence items"
    return [
        f"- Fundamental as-of: {_display(decision.quality.data_asof)}",
        f"- Market as-of: {_display(decision.entry.market_asof)}",
        f"- Data state: {state}",
        f"- Detailed report: detailed/{decision.symbol}.md",
    ]


def render_action_list(
    decisions: Iterable[StockDecision],
    *,
    title: str = "Action List",
    cadence: str | None = None,
    layout_version: str = "v1",
    all_decisions: Iterable[StockDecision] | None = None,
    offline_review_link: str | None = None,
    detailed_subdir: str = "detailed",
    streaks_by_symbol: Mapping[str, int] | None = None,
    legacy_lists_paused: bool | None = None,
    renderer_revision: str | None = REPORT_RENDERER_REVISION,
    short_research: ShortResearchResult | None = None,
    short_csv_rel: str | None = None,
    short_section: list[str] | None = None,
    followed_stocks: Iterable[Mapping[str, object]] | None = None,
    followed_unavailable: str | None = None,
) -> str:
    """Render the compact attention surface from canonical StockDecision objects."""
    if layout_version == "v2":
        return render_action_list_v2(
            decisions,
            offline_review_link=offline_review_link,
            title=title,
            cadence=cadence,
            all_decisions=all_decisions,
            detailed_subdir=detailed_subdir,
            streaks_by_symbol=streaks_by_symbol,
            legacy_lists_paused=legacy_lists_paused,
            renderer_revision=renderer_revision,
            short_research=short_research,
            short_csv_rel=short_csv_rel,
            short_section=short_section,
            followed_stocks=followed_stocks,
            followed_unavailable=followed_unavailable,
        )
    if layout_version != "v1":
        raise ValueError(f"unsupported layout_version={layout_version!r}")
    materialized = tuple(report_decision(d, renderer_revision) for d in decisions)
    universe = all_decisions if all_decisions is not None else materialized
    lines = [f"# {title}", ""]
    if cadence:
        lines.extend(
            [
                f"- Cadence: {cadence}",
                "- States are research priorities, not automated trade instructions.",
                "",
            ]
        )
    if not materialized:
        lines.extend(["- no decisions", ""])
        lines.extend(_followed_stock_lines(followed_stocks, detailed_subdir, universe, followed_unavailable))
        return "\n".join(lines)
    if not cadence:
        lines.extend(
            [
                "- States are research priorities, not automated trade instructions.",
                "",
            ]
        )

    for decision in materialized:
        lines.extend(_render_decision_summary(decision, heading_level=2))
        positives, counter = _rationale_by_polarity(decision)
        flags = _attention_flags(decision)
        lines.extend(["", "### Attention", ""])
        lines.extend([f"- {flag}" for flag in flags] if flags else ["- none"])
        lines.extend(["", "### Why notable", ""])
        lines.extend(
            _render_evidence(_top(positives, 2))
            + ["", "- (first two in rationale order)", ""]
            if positives
            else ["- none", ""]
        )
        lines.extend(["### Key risks", ""])
        lines.extend(
            _render_evidence(_top(counter, 2))
            + ["", "- (first two in rationale order)", ""]
            if counter
            else ["- none", ""]
        )
        lines.extend(["### Entry structure", ""])
        lines.append(
            "- "
            + _ENTRY_STATE_ONE_LINERS.get(
                decision.entry.state.value, "No structural reading available."
            )
        )
        lines.extend(["", "### Next review", ""])
        lines.extend(_next_review_lines(decision))
        lines.extend(_review_lines(decision, compact=True))
        lines.extend(_swing_lines(decision, compact=True))
        if renderer_revision in MEDIUM_FINANCIAL_RENDERER_REVISIONS:
            lines.extend(_medium_lines(decision, compact=True))
        lines.extend(["", "### Data & detail", ""])
        lines.extend(_data_state_lines(decision))
        lines.append("")
    lines.extend(_followed_stock_lines(followed_stocks, detailed_subdir, universe, followed_unavailable))
    return "\n".join(lines)


def render_detailed_report(
    decision: StockDecision,
    *,
    layout_version: str = "v1",
    back_link: str = "../action_list.md",
    renderer_revision: str | None = REPORT_RENDERER_REVISION,
) -> str:
    """Render the evidence view for the same canonical StockDecision.

    Fixed seven-section structure (Phase 2): summary, Company Quality,
    Quality applicability, Entry Quality, counter-evidence, missing
    evidence, next-review conditions, provenance. Every line derives from
    the decision object; nothing is inferred, modelled, or invented.
    """
    if layout_version == "v2":
        return render_detailed_report_v2(decision, back_link=back_link, renderer_revision=renderer_revision)
    if layout_version != "v1":
        raise ValueError(f"unsupported layout_version={layout_version!r}")
    decision = report_decision(decision, renderer_revision)
    company = f" — {decision.company_name}" if decision.company_name else ""
    lines = [f"# Detailed Report — {decision.symbol}{company}", ""]
    lines.extend(_render_decision_summary(decision, heading_level=2))
    flags = _attention_flags(decision)
    if flags:
        lines.extend(["", "## Attention — read before acting", ""])
        lines.extend([f"- {flag}" for flag in flags])
    lines.extend(
        [
            "",
            "## Company Quality",
            "",
            f"- Grade: {decision.quality.grade.value}",
            f"- Score: {_display(decision.quality.score)}",
            f"- Confidence: {decision.quality.confidence}",
            f"- Data as-of: {_display(decision.quality.data_asof)}",
            "",
            "### Component Scores",
            "",
        ]
    )
    if decision.quality.component_scores:
        for name in sorted(decision.quality.component_scores):
            lines.append(f"- {name}: {_display(decision.quality.component_scores[name])}")
    else:
        lines.append("- none")
    lines.extend(["", "### Positives", "", *_render_evidence(decision.quality.positives)])
    lines.extend(
        [
            "",
            "## Quality Applicability",
            "",
            *_applicability_lines(decision),
        ]
    )
    lines.extend(
        [
            "",
            "## Entry Quality",
            "",
            f"- State: {decision.entry.state.value}",
            f"- Structure: {_ENTRY_STATE_ONE_LINERS.get(decision.entry.state.value, 'n/a')}",
            f"- Score: {_display(decision.entry.score)}",
            f"- Confidence: {decision.entry.confidence}",
            f"- Market as-of: {_display(decision.entry.market_asof)}",
            "",
            "### Positives",
            "",
            *_render_evidence(decision.entry.positives),
        ]
    )
    lines.extend(
        [
            "",
            "## Counter-Evidence",
            "",
            *_render_evidence(
                (*decision.quality.risks, *decision.entry.risks)
            ),
        ]
    )
    lines.extend(
        [
            "",
            "## Missing Evidence",
            "",
            *_render_evidence(decision.quality.missing),
        ]
    )
    if decision.entry.state.value == "INSUFFICIENT_DATA":
        lines.append("- Entry market evidence is itself insufficient (see Entry state).")
    lines.extend(["", "## Next Review Conditions", "", *_next_review_lines(decision)])
    lines.extend(_review_lines(decision, compact=False))
    lines.extend(_swing_lines(decision, compact=False))
    if renderer_revision in MEDIUM_FINANCIAL_RENDERER_REVISIONS:
        lines.extend(_medium_lines(decision, compact=False))
        lines.extend(_financial_review_lines(decision))
    lines.extend(
        [
            "",
            "## Decision History",
            "",
            f"- Previous action: {_display(decision.previous_action_state.value if decision.previous_action_state else None)}",
            f"- State change: {_display(decision.state_change_reason)}",
            "",
            "## Evidence & Provenance",
            "",
            f"- Schema version: {decision.schema_version}",
            f"- Generated at UTC: {decision.generated_at_utc}",
            f"- Source lists: {', '.join(decision.source_lists) if decision.source_lists else 'n/a'}",
        ]
    )
    if decision.provenance:
        for key in sorted(decision.provenance):
            lines.append(f"- {key}: {_display(decision.provenance[key])}")
    else:
        lines.append("- provenance: n/a")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# v2 Analyst Brief layouts (backed by decision/view_model.py).
# The v1 functions above are untouched; v2 renderers consume canonical
# StockDecision objects through the presentation IR only.
# ---------------------------------------------------------------------------


def _plain(text: object | None) -> str:
    """Clean single-line text for non-table Markdown bullets (never escapes pipes)."""
    if text is None:
        return "n/a"
    return str(text).replace("\n", " ").strip() or "n/a"


def _tcell(text: object | None) -> str:
    """Safe single-line text for Markdown table cells."""
    if text is None:
        return "n/a"
    return str(text).replace("\n", " ").replace("|", "/").strip() or "n/a"


_SHORT_ACTION_BADGES = {
    "PRIORITY_REVIEW": "PRIORITY",
    "WATCH_PULLBACK": "PULLBACK",
    "WATCH_BREAKOUT": "BREAKOUT",
    "HOLD_MONITOR": "MONITOR",
    "AVOID": "AVOID",
}

_SHORT_ENTRY_BADGES = {
    "ENTRY_READY": "READY",
    "WATCH_PULLBACK": "PULLBACK",
    "WATCH_BREAKOUT": "BREAKOUT",
    "TREND_DAMAGED": "DAMAGED",
    "INSUFFICIENT_DATA": "NO_DATA",
}

_ACTION_GROUP_TITLES = {
    "PRIORITY_REVIEW": "Priority Review — Ready for Evaluation",
    "WATCH_PULLBACK": "Watch Pullback — Extended Above Trend",
    "WATCH_BREAKOUT": "Watch Breakout — Waiting for Confirmation",
    "HOLD_MONITOR": "Hold / Monitor",
    "AVOID": "Avoid / Low Confidence",
}

_ACTION_CANONICAL_ORDER = (
    "PRIORITY_REVIEW",
    "WATCH_PULLBACK",
    "WATCH_BREAKOUT",
    "HOLD_MONITOR",
    "AVOID",
)


def _short_action(state: str) -> str:
    return _SHORT_ACTION_BADGES.get(state, state)


def _short_entry(state: str) -> str:
    return _SHORT_ENTRY_BADGES.get(state, state)


def _v2_counts_line(decisions: tuple[StockDecision, ...]) -> str:
    counts: dict[str, int] = {}
    for decision in decisions:
        key = decision.action_state.value
        counts[key] = counts.get(key, 0) + 1
    parts = [
        f"{_short_action(state)} {counts[state]}"
        for state in _ACTION_CANONICAL_ORDER
        if state in counts
    ]
    return " · ".join(parts) if parts else "no decisions"


def _v2_stock_card_block(
    card: StockCardViewModel, detailed_subdir: str, renderer_revision: str | None, position: str,
) -> list[str]:
    anchor = card.symbol.lower()
    rel_report = f"./{detailed_subdir.strip('/')}/{card.symbol}.md"
    wait_label = (
        "Entry Gate Check"
        if card.entry_state == "ENTRY_READY"
        else "What to Wait For"
    )
    streak_label = ""
    if card.in_list_streak_days is not None:
        if card.in_list_streak_days == 1:
            streak_label = " [NEW]"
        elif card.in_list_streak_days >= 2:
            if card.action_state != "PRIORITY_REVIEW":
                streak_label = (
                    f" [LIST {card.in_list_streak_days}d · GRACE 1/2]"
                )
            else:
                streak_label = f" [LIST {card.in_list_streak_days}d]"
    summary = (
        f"<summary><b>#{card.rank} {card.symbol}</b>{streak_label} · "
        f"Q:<b>{card.quality_grade}</b> {card.quality_score_display} · "
        f"E:<b>{_short_entry(card.entry_state)}</b> {card.entry_score_display} "
        f"— {_plain(card.accordion_Tagline)}"
        f"{(' · ' + card.warning_badges_inline) if card.warning_badges_inline else ''}</summary>"
    )
    if renderer_revision in JUDGMENT_RENDERER_REVISIONS:
        brief = judgment(card.decision, prior_action=card.decision.previous_action_state)
        summary = (
            f"<summary><b>{escape(card.symbol)}</b>{streak_label} · {escape(brief)}"
            f" · {position} · 全池 #{card.rank} {escape(card.symbol)}"
            f"{(' · ' + card.warning_badges_inline) if card.warning_badges_inline else ''}</summary>"
        )
    lines = [
        f'<a id="card-{anchor}"></a>',
        "<details>",
        summary,
        "",
        f"- **Company**: {_plain(card.company_name)} · **Action**: `{card.action_state}`"
        f"{(' · **Pool**: ' + card.pool_display) if card.pool_display else ''}",
        f"- **Why Own (Quality {card.quality_grade}, {card.quality_score_display})**: "
        f"{_plain(card.quality_highlights_inline)}",
        f"- **Entry Structure ({_short_entry(card.entry_state)}, {card.entry_score_display})**: "
        f"{_plain(card.entry_Snapshot_inline)}",
        f"- **{wait_label}**: {_plain(card.entry_blockers_inline)}",
        f"- **Fundamental Watchouts**: {_plain(card.fundamental_watchouts_inline)}",
        f"- **Next Step**: {_plain(card.next_trigger_inline)}",
    ]
    lines.extend(_review_lines(card.decision, compact=True))
    lines.extend(_swing_lines(card.decision, compact=True))
    if renderer_revision in MEDIUM_FINANCIAL_RENDERER_REVISIONS:
        lines.extend(_medium_lines(card.decision, compact=True))
    if card.decision.provenance.get("review_context_version"):
        previous = card.decision.previous_action_state
        if previous is not None and previous.value != card.action_state:
            lines.append(
                f"- **Changed State**: `{previous.value}` → `{card.action_state}` · "
                f"{_plain(card.decision.state_change_reason or 'Review the current evidence.')}"
            )
    for warning in card.data_trust.warnings:
        lines.append(f"- **Data Note**: {_plain(warning)}")
    lines.extend(
        [
            f"- **Data & Report**: {card.data_trust.human_status} · "
            f"{_plain(card.data_trust.freshness_display)} · "
            f"[Full Report →]({rel_report}) · [↑ Top](#top)",
            "",
            "</details>",
            "",
        ]
    )
    return lines


_ACTION_GROUP_ANCHORS = {
    "PRIORITY_REVIEW": "priority-review",
    "WATCH_PULLBACK": "watch-pullback",
    "WATCH_BREAKOUT": "watch-breakout",
    "HOLD_MONITOR": "hold-monitor",
    "AVOID": "avoid",
}


def _render_topic_screens(
    decisions: Iterable[StockDecision], *, paused: bool
) -> list[str]:
    screens = {
        "low_value": "Low-Value",
        "industry_trend": "Industry-Trend",
        "momentum": "Momentum",
    }
    symbols_by_screen: dict[str, set[str]] = {key: set() for key in screens}
    for decision in decisions:
        for key in decision.source_lists:
            if key in symbols_by_screen:
                symbols_by_screen[key].add(decision.symbol)

    label = "Paused" if paused else "Completed"
    lines = [
        "<details>",
        f"<summary><strong>Topic Screens</strong> · {label}</summary>",
        "",
    ]
    if paused:
        lines.extend([
            "The market benchmark closed below its configured moving average. "
            "The three screens share this gate. The Action List applies its "
            "defensive entry rules to individual stocks.",
            "",
        ])
    for key, name in screens.items():
        symbols = sorted(symbols_by_screen[key])
        tickers = ", ".join(_plain(symbol) for symbol in symbols) or "No matches"
        lines.append(f"- **{name}** ({len(symbols)}) · {tickers}")
    lines.extend([
        "",
        "Counts are unique symbols. The scan report lists the full ranked CSV exports.",
        "",
        "</details>",
        "",
    ])
    return lines


def render_action_list_v2(
    decisions: Iterable[StockDecision],
    *,
    title: str = "Action List",
    cadence: str | None = None,
    all_decisions: Iterable[StockDecision] | None = None,
    offline_review_link: str | None = None,
    detailed_subdir: str = "detailed",
    streaks_by_symbol: Mapping[str, int] | None = None,
    legacy_lists_paused: bool | None = None,
    renderer_revision: str | None = REPORT_RENDERER_REVISION,
    short_research: ShortResearchResult | None = None,
    short_csv_rel: str | None = None,
    short_section: list[str] | None = None,
    followed_stocks: Iterable[Mapping[str, object]] | None = None,
    followed_unavailable: str | None = None,
) -> str:
    """Clean, mobile-first Analyst Brief (v2) for the Daily/Weekly Action List.

    Zero wide tables and zero duplicated shortlist dumps: opens directly with
    a compact group jump bar and action-grouped default-collapsed accordion
    cards so the entire 15-stock shortlist fits on a single mobile screen.
    """
    primary = tuple(report_decision(d, renderer_revision) for d in decisions)
    universe = (tuple(report_decision(d, renderer_revision) for d in all_decisions)
                if all_decisions is not None else None)
    grouped_research = renderer_revision in GROUPED_RESEARCH_RENDERER_REVISIONS
    snapshot = build_snapshot_view_model(
        primary,
        universe,
        title=title,
        cadence=cadence,
        streaks_by_symbol=streaks_by_symbol,
    )
    positions = {card.symbol: i for i, card in enumerate(snapshot.primary_cards, 1)}
    cadence_display = cadence or "n/a"
    stock_jump_links = " · ".join(
        f"[{positions[card.symbol] if renderer_revision in JUDGMENT_RENDERER_REVISIONS else card.rank}.{card.symbol}](#card-{card.symbol.lower()})"
        for card in snapshot.primary_cards
    )
    lines = [
        '<a id="top"></a>',
        f"# {snapshot.title} (v2)",
        "",
        f"- **Date**: {snapshot.decision_date} (`{cadence_display}`) "
        f"· **Shortlist**: {len(primary)} ({_v2_counts_line(primary)})",
    ]
    if offline_review_link and renderer_revision in JUDGMENT_RENDERER_REVISIONS:
        lines.append(f"- [跟踪日报与个人复核]({offline_review_link}) · "
                     f"[发现新机会]({offline_review_link}&mode=discovery)")
    if grouped_research:
        groups = {card.action_state for card in snapshot.primary_cards}
        links = [
            f"[{_ACTION_GROUP_TITLES[key]}](#{_ACTION_GROUP_ANCHORS[key]})"
            for key in _ACTION_CANONICAL_ORDER if key in groups
        ]
        if links:
            lines.append("- **Action List sections** · " + " · ".join(links))
    else:
        sections_line = (
            "- **Sections**: [Priority Review](#priority-review) "
            "· [Watch Pullback](#watch-pullback) "
            "· [Watch Breakout](#watch-breakout) "
            "· [Growth Leaders (Offense)](#growth-leaders-offense) "
            "· [Secondary Radar](#secondary-radar) "
            "· [Attention Changes](#attention-changes)"
        )
        if short_research is not None:
            sections_line += " · [Short Research](#short-research)"
        lines.append(sections_line)
    if snapshot.concentration_summary_line:
        lines.insert(
            4, f"- **Pool & Concentration**: {snapshot.concentration_summary_line}"
        )
    if any(card.decision.provenance.get('market_data_mode')=='sip_eod' for card in snapshot.primary_cards):
        lines.append('- **Market data**: SIP completed-session daily bars; full-market dollar volume. Intraday IEX monitoring is provisional.')
    if not grouped_research and legacy_lists_paused is not None:
        lines.extend(render_scan_list_context(legacy_lists_paused=legacy_lists_paused))
    if cadence == "weekly" and any(
        card.decision.provenance.get("review_context_version") for card in snapshot.primary_cards
    ):
        lines.append("- **Weekly review focus**: Recheck Company Quality, valuation assumptions, event risk, and counter-evidence in each Full Report.")
    if snapshot.deprioritized_quality_integrity_notes:
        insert_at = 5 if snapshot.concentration_summary_line else 4
        lines.insert(
            insert_at,
            "- **Quality-Integrity Deprioritized (Off Top-15 via Non-Op Gain "
            "Guard)**: " + ", ".join(snapshot.deprioritized_quality_integrity_notes),
        )
    if stock_jump_links:
        lines.append(f"- **Quick Jump**: {stock_jump_links}")
    lines.extend(
        [
            "- *Tap any stock row below to expand key metrics, or open its Full Report.*",
            "",
        ]
    )
    if not snapshot.primary_cards:
        lines.extend(["- no decisions", ""])
    else:
        for action_key in _ACTION_CANONICAL_ORDER:
            group_cards = [
                c for c in snapshot.primary_cards if c.action_state == action_key
            ]
            if not group_cards:
                continue
            group_title = _ACTION_GROUP_TITLES.get(action_key, action_key)
            group_anchor = _ACTION_GROUP_ANCHORS.get(action_key, action_key.lower())
            lines.extend(
                [
                    f'<a id="{group_anchor}"></a>',
                    f"## {group_title} ({len(group_cards)})",
                    "",
                ]
            )
            for card in group_cards:
                label = "周报" if cadence == "weekly" else "日报"
                position = f"{label} {positions[card.symbol]}/{len(primary)}"
                lines.extend(_v2_stock_card_block(card, detailed_subdir, renderer_revision, position))

    research_lines = [] if grouped_research else lines
    if grouped_research:
        research_lines.extend([
            "<details>",
            "<summary><strong>Growth Leaders (Offense)</strong> "
            f"({len(snapshot.growth_compounder_offense_cards)})</summary>",
            "",
        ])
    research_lines.extend(
        [
            '<a id="growth-leaders-offense"></a>',
            f"## Growth Compounder Leaders — Bull Offense Track "
            f"({len(snapshot.growth_compounder_offense_cards)})",
            "",
        ]
    )
    if not snapshot.growth_compounder_offense_cards:
        research_lines.extend(
            [
                "- No additional off-list growth compounder leaders "
                "(Quality A/B, Rev YoY >= 15%, OCF/NI >= 0.80x, "
                "SMA200 1.00–1.60x, RS60 >= 0%).",
                "",
            ]
        )
    else:
        research_lines.extend(
            [
                "- *High-growth cash-flow compounders (Quality A/B, "
                "Rev YoY >= 15%, OCF/NI >= 0.80x, SMA200 1.00–1.60x, "
                "60d RS vs QQQ >= 0%) outside the Top-15 defensive shortlist "
                "— suited for bull-market trend offense or "
                "pullback-to-SMA20/50 entries. In weakening or drawdown "
                "regimes this offense track carries higher pullback risk "
                "(historically 22.5% vs 15.8% severe-loss rate); defer to "
                "the Priority Review defensive shortlist when market "
                "breadth deteriorates.*",
                "",
            ]
        )
        for idx, card in enumerate(
            snapshot.growth_compounder_offense_cards, start=1
        ):
            rel_report = f"./{detailed_subdir.strip('/')}/{card.symbol}.md"
            research_lines.extend(
                [
                    f"- **Offense #{idx} {card.symbol}** "
                    f"({_plain(card.company_name)}, Rank #{card.rank}) — "
                    f"Q:**{card.quality_grade}** ({card.quality_score_display}) · "
                    f"E:**{_short_entry(card.entry_state)}** "
                    f"({card.entry_score_display})"
                    f"{(' · ' + card.warning_badges_inline) if card.warning_badges_inline else ''} · "
                    f"[Full Report →]({rel_report})",
                    f"  - **Highlights**: {_plain(card.quality_highlights_inline)}",
                    f"  - **Entry**: {_plain(card.entry_Snapshot_inline)}",
                    f"  - **Watchouts**: {_plain(card.fundamental_watchouts_inline)}",
                ]
            )
        research_lines.extend(["", "[↑ Top](#top)", ""])

    if grouped_research:
        radar_count = len(snapshot.cap_omitted_priority_cards) + len(snapshot.secondary_b_ready_cards)
        research_lines.extend([
            "</details>",
            "",
            "<details>",
            f"<summary><strong>Secondary Radar</strong> ({radar_count})</summary>",
            "",
        ])
    research_lines.extend(['<a id="secondary-radar"></a>', "## Secondary Radar (Off-List Watch)", ""])
    if (
        not snapshot.cap_omitted_priority_cards
        and not snapshot.secondary_b_ready_cards
    ):
        research_lines.extend(["- No off-list radar names for this snapshot.", ""])
    else:
        if snapshot.cap_omitted_priority_cards:
            research_lines.extend(
                [
                    "<details>",
                    "<summary><b>Cap-Omitted Priority Review</b> "
                    f"(Quality A + READY beyond Top-15: {len(snapshot.cap_omitted_priority_cards)} names)</summary>",
                    "",
                ]
            )
            for card in snapshot.cap_omitted_priority_cards:
                rel_report = f"./{detailed_subdir.strip('/')}/{card.symbol}.md"
                research_lines.extend(
                    [
                        f"- **#{card.rank} {card.symbol}** ({_plain(card.company_name)}) — "
                        f"Q:**{card.quality_grade}** ({card.quality_score_display}) · "
                        f"E:**{_short_entry(card.entry_state)}** ({card.entry_score_display})"
                        f"{(' · ' + card.warning_badges_inline) if card.warning_badges_inline else ''} · "
                        f"[Full Report →]({rel_report})",
                        f"  - **Highlights**: {_plain(card.quality_highlights_inline)}",
                        f"  - **Entry**: {_plain(card.entry_Snapshot_inline)}",
                        f"  - **Watchouts**: {_plain(card.fundamental_watchouts_inline)}",
                    ]
                )
            research_lines.extend(["", "[↑ Top](#top)", "</details>", ""])
        if snapshot.secondary_b_ready_cards:
            research_lines.extend(
                [
                    "<details>",
                    "<summary><b>Secondary Watch: Top Quality B + Entry Ready</b> "
                    f"({len(snapshot.secondary_b_ready_cards)} names)</summary>",
                    "",
                ]
            )
            for card in snapshot.secondary_b_ready_cards:
                rel_report = f"./{detailed_subdir.strip('/')}/{card.symbol}.md"
                research_lines.extend(
                    [
                        f"- **#{card.rank} {card.symbol}** ({_plain(card.company_name)}) — "
                        f"Q:**{card.quality_grade}** ({card.quality_score_display}) · "
                        f"E:**{_short_entry(card.entry_state)}** ({card.entry_score_display})"
                        f"{(' · ' + card.warning_badges_inline) if card.warning_badges_inline else ''} · "
                        f"[Full Report →]({rel_report})",
                        f"  - **Highlights**: {_plain(card.quality_highlights_inline)}",
                        f"  - **Entry**: {_plain(card.entry_Snapshot_inline)}",
                        f"  - **Watchouts**: {_plain(card.fundamental_watchouts_inline)}",
                    ]
                )
            research_lines.extend(["", "[↑ Top](#top)", "</details>", ""])

    if grouped_research:
        research_lines.extend(["</details>", ""])

    alert_cards = snapshot.state_change_alert_cards
    lines.extend(
        [
            '<a id="attention-changes"></a>',
            "## Attention Changes — Off-List Downgrades",
            "",
        ]
    )
    if not alert_cards:
        lines.extend(
            [
                "- No material downgrades outside the compressed lists above.",
                "",
            ]
        )
    else:
        lines.extend(
            [
                "- *Previously visible names whose Action state worsened and whose "
                "current priority no longer reaches the lists above. They are shown "
                "here separately so a real downgrade never disappears silently.*",
                "",
            ]
        )
        for card in alert_cards:
            decision = card.decision
            previous = (
                decision.previous_action_state.value
                if decision.previous_action_state
                else "n/a"
            )
            rel_report = f"./{detailed_subdir.strip('/')}/{card.symbol}.md"
            lines.append(
                f"- **{card.symbol}** ({_plain(card.company_name)}) — "
                f"{_short_action(previous)} → **{_short_action(card.action_state)}** · "
                f"Q:**{card.quality_grade}** ({card.quality_score_display}) · "
                f"E:**{_short_entry(card.entry_state)}** ({card.entry_score_display}) · "
                f"[Full Report →]({rel_report})"
            )
            if decision.state_change_reason:
                lines.append(f"  - **Change**: {_plain(decision.state_change_reason)}")
        if snapshot.state_change_alerts_total > len(alert_cards):
            lines.append(
                f"  - *Showing {len(alert_cards)} of "
                f"{snapshot.state_change_alerts_total} alerts; the complete list is "
                "recorded in `state_change_alerts.jsonl` in this snapshot.*"
            )
        lines.extend(["", "[↑ Top](#top)", ""])
    if grouped_research:
        lines.extend(["## Additional Research", "", *research_lines])
        if legacy_lists_paused is not None and universe is not None:
            lines.extend(_render_topic_screens(universe, paused=legacy_lists_paused))
    lines.extend(_followed_stock_lines(followed_stocks, detailed_subdir, universe or primary, followed_unavailable))
    if short_research is not None:
        if short_section is None:
            renderer = (
                render_unavailable_short_snapshot_section
                if short_research.status == STATUS_UNAVAILABLE
                else render_short_snapshot_section
            )
            short_section = renderer(
                short_research,
                csv_rel_path=short_csv_rel or SHORT_CSV_LINK,
                renderer_revision=renderer_revision,
            )
        lines.extend(short_section)
    return "\n".join(lines)


def render_detailed_report_v2(
    decision: StockDecision,
    *,
    back_link: str = "../action_list.md",
    renderer_revision: str | None = REPORT_RENDERER_REVISION,
) -> str:
    """Clean, mobile-first Analyst Tear Sheet (v2) for one canonical decision."""
    decision = report_decision(decision, renderer_revision)
    card = build_stock_card_view_model(decision)
    company = f" — {decision.company_name}" if decision.company_name else ""
    rel_back = sanitize_relative_display(back_link)
    lines = [
        '<a id="top"></a>',
        f"# {decision.symbol}{company} — Detailed Report (v2)",
        "",
        f"- **Navigation**: [← Back to Action List]({rel_back}) "
        "· [Overview](#executive-decision) "
        "· [Quality 6-Pillar](#company-quality--6-pillar-scorecard) "
        "· [Entry Gates](#entry-quality--readiness-gate-checklist) "
        "· [Audit](#quality-applicability-decision-history--provenance)",
        "",
        '<a id="executive-decision"></a>',
        "## Overview & Action Trigger",
        "",
        "| Metric | Assessment |",
        "| --- | --- |",
        f"| **Action & Priority** | **{_short_action(card.action_state)}** (Rank #{card.rank}) |",
        f"| **Company Quality** | **Grade {card.quality_grade}** (Score {card.quality_score_display}, Conf {card.quality_confidence_display}) |",
        f"| **Entry Quality** | **{_short_entry(card.entry_state)}** (Score {card.entry_score_display}, Conf {card.entry_confidence_display}) |",
        f"| **Filing Entity** | {_tcell(card.data_trust.entity_display)} |",
        f"| **Data Status** | {card.data_trust.human_status} ({_tcell(card.data_trust.freshness_display)}) |",
        "",
    ]
    if decision.provenance.get("review_context_version"):
        context = decision.provenance
        lines.extend([
            "## Valuation Assumptions & Counter-Evidence", "",
            f"- **Basis**: {_plain(str(context.get('review_valuation_basis', 'Unavailable')))}",
            f"- **Earnings event**: {_plain(str(context.get('review_earnings_calendar_status', 'Unverified')))}",
            "- **Sensitivity**: Income varies at a fixed market cap; scenarios are arithmetic assumptions.",
            "", "| TTM earnings basis | Implied P/E |", "| --- | --- |",
        ])
        for label, key in (("GAAP reported", "review_gaap_pe"),
                           ("Adjusted income -20%", "review_adjusted_pe_lower"),
                           ("Adjusted income unchanged", "review_adjusted_pe_base"),
                           ("Adjusted income +20%", "review_adjusted_pe_higher")):
            value = context.get(key)
            display = f"{value:.2f}x" if isinstance(value, (int, float)) else "Unavailable"
            lines.append(f"| {label} | {display} |")
        lines.extend(["", "**Counter-evidence to review**:", ""])
        counter = (*decision.quality.risks, *decision.entry.risks, *decision.quality.missing)
        if counter:
            lines.extend(f"- {_plain(item.label)}: {_plain(item.message)}" for item in counter)
        else:
            lines.append("- No counter-signals recorded; business thesis and event calendar still require human review.")
        lines.append("")
    flags = _attention_flags(decision)
    for flag in flags:
        lines.append(f"- **Alert**: {_plain(flag)}")
    lines.extend(
        [
            f"- **Next Step**: {_plain(card.next_trigger_inline)}",
            f"- **What to Watch**: {_plain(card.entry_blockers_inline)}",
            "",
            *_review_lines(decision, compact=False),
            *_swing_lines(decision, compact=False),
            *(
                _medium_lines(decision, compact=False) + _financial_review_lines(decision)
                if renderer_revision in MEDIUM_FINANCIAL_RENDERER_REVISIONS else []
            ),
            '<a id="company-quality--6-pillar-scorecard"></a>',
            "## Company Quality — 6-Pillar Scorecard",
            "",
            "| Pillar | Score | Highlights & Watchouts |",
            "| --- | --- | --- |",
        ]
    )
    for pillar in card.quality_pillars:
        support = " · ".join(item.summary_text for item in pillar.supporting_items)
        risks = " · ".join(
            item.summary_text for item in pillar.risk_or_missing_items
        )
        if support and risks:
            evidence = f"**+** {_tcell(support)}<br>**!** {_tcell(risks)}"
        elif support:
            evidence = f"**+** {_tcell(support)}"
        elif risks:
            evidence = f"**!** {_tcell(risks)}"
        else:
            evidence = "—"
        status_title = pillar.status_badge.capitalize()
        lines.append(
            f"| {_tcell(pillar.pillar_label)} | **{pillar.score_display}** "
            f"({status_title}) | {evidence} |"
        )
    lines.extend(
        [
            "",
            '<a id="entry-quality--readiness-gate-checklist"></a>',
            f"## Entry Quality — Readiness Gate Checklist ({len(card.entry_checklist)})",
            "",
            "| Gate | Check | Actual vs Target |",
            "| --- | --- | --- |",
        ]
    )
    for row in card.entry_checklist:
        if row.human_status == "PASS":
            detail = f"**{_tcell(row.observed_display)}** (target: {_tcell(row.target_display)})"
        else:
            detail = _tcell(row.human_summary)
        lines.append(
            f"| {_tcell(row.gate_label)} | **{row.human_status}** | {detail} |"
        )
    lines.extend(
        [
            "",
            '<a id="complete-counter-evidence--missing-data-inventory"></a>',
            '<a id="quality-applicability-decision-history--provenance"></a>',
            "## Audit Trail & Provenance",
            "",
            "<details>",
            "<summary><b>Expand Counter-Evidence & Missing Metrics</b> "
            f"({len(card.all_counter_evidence)} counter, "
            f"{len(card.all_missing_evidence)} missing)</summary>",
            "",
            "| Code | Value | Target Band |",
            "| --- | --- | --- |",
        ]
    )
    rows_written = False
    for item in card.all_counter_evidence:
        rows_written = True
        lines.append(
            f"| `{item.code}` | **{_tcell(item.formatted_value)}** "
            f"| {_tcell(item.target_band)} |"
        )
    for item in card.all_missing_evidence:
        rows_written = True
        lines.append(
            f"| `{item.code}` | missing | {_tcell(item.label)} |"
        )
    if decision.entry.state.value == "INSUFFICIENT_DATA":
        rows_written = True
        lines.append(
            "| `entry_insufficient` | missing | Market data insufficient |"
        )
    if not rows_written:
        lines.append("| none | — | No counter or missing items |")
    lines.extend(["", "[↑ Top](#top)", "</details>", ""])
    lines.extend(
        [
            "<details>",
            "<summary><b>Expand SEC / Snapshot Provenance & Hashes</b> "
            f"({len(decision.provenance)} keys)</summary>",
            "",
            *_applicability_lines(decision),
            f"- Previous action: "
            f"{sanitize_relative_display(decision.previous_action_state.value if decision.previous_action_state else None)}",
            f"- State change: {sanitize_relative_display(decision.state_change_reason)}",
            f"- Schema version: {decision.schema_version}",
            f"- Generated at UTC: {decision.generated_at_utc}",
            f"- Source lists: "
            f"{', '.join(decision.source_lists) if decision.source_lists else 'n/a'}",
        ]
    )
    if decision.provenance:
        for key in sorted(decision.provenance):
            lines.append(f"- {key}: {sanitize_relative_display(decision.provenance[key])}")
    else:
        lines.append("- provenance: n/a")
    lines.extend(
        [
            "",
            f"[← Back to Action List]({rel_back}) · [↑ Top](#top)",
            "</details>",
            "",
        ]
    )
    return "\n".join(lines)
