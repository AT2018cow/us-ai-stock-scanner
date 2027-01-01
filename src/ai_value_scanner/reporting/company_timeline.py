"""Compact, point-in-time company observations for long Trend Review windows."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from html import escape
from itertools import pairwise

from ..decision.research_workflow import filing
from ..fundamentals.accounting import finite_number
from .daily_snapshot import label, panel_start, score
from .momentum_watch import table


@dataclass(frozen=True, slots=True)
class Observation:
    grade: str
    entry: str
    quality: float | None
    valuation: float | None
    profitability: float | None
    growth: float | None
    basis: str | None
    accession: str | None
    filed: str | None
    r20: float | None
    r60: float | None


def observe(d, fresh):
    p = d.provenance
    components = d.quality.component_scores
    returns = {g.gate_key: finite_number(g.raw_observed if g.raw_observed is not None else g.observed)
               for g in d.entry.gate_results if fresh and g.gate_key in ("ret20_band", "ret60_trend")}
    filed = p.get("fundamental_latest_periodic_filing_date")
    try:
        if date.fromisoformat(filed) > date.fromisoformat(d.decision_date):
            filed = None
    except (TypeError, ValueError):
        filed = None
    return Observation(
        d.quality.grade.value, d.entry.state.value, finite_number(d.quality.score),
        finite_number(components.get("valuation_context")), finite_number(components.get("profitability_cash")),
        finite_number(p.get("review_ocf_growth")), p.get("review_ocf_direction"),
        filing(d) if filed else None, filed, returns.get("ret20_band"), returns.get("ret60_trend"),
    )


def list_events(changes):
    """Use the same verified events as the period totals, grouped by stock and session."""
    events = defaultdict(list)
    for key in ("Joined watch", "Left watch", "Daily list", "Downside", "Across lists"):
        for day, symbol, note in changes.get(key, ()):
            event = note if key == "Across lists" else f"{key} · {note}"
            events[symbol, day].append(event)
    return events


def percent(value):
    return "N/A" if value is None else f"{value:+.1%}"


def comparison(symbol, run):
    first, last = run[-1], run[0]
    a, b = (day.observations[symbol] for day in (first, last))
    rows = [("Grade", a.grade, b.grade, "")]
    for name, start, end in (("Quality", a.quality, b.quality),
                             ("Valuation", a.valuation, b.valuation),
                             ("Profitability & cash", a.profitability, b.profitability)):
        delta = f"{end - start:+.2f}" if start is not None and end is not None and len(run) > 1 else "—"
        rows.append((name, score(start), score(end), delta))
    if (len(run) > 1 and a.growth is not None and b.growth is not None
            and a.basis == b.basis and a.basis in ("positive_base", "both_negative")):
        rows.append((f"OCF YoY · {label(a.basis)}", percent(a.growth), percent(b.growth),
                     f"{100*(b.growth-a.growth):+.1f} pp"))
    rows.extend([("Entry", label(a.entry), label(b.entry), ""),
                 ("Action", label(first.actions[symbol]), label(last.actions[symbol]), ""),
                 ("Trailing 20D", percent(a.r20), percent(b.r20), ""),
                 ("Trailing 60D", percent(a.r60), percent(b.r60), "")])
    if len(run) == 1:
        return table(["Measure", first.date], [(name, value) for name, value, _, _ in rows])
    return table(["Measure", first.date, last.date, "Change"], rows)


def downside_member(day, symbol, cik) -> bool | None:
    if day.downside is None or (symbol in day.downside and day.downside[symbol] != cik):
        return None
    return symbol in day.downside


def timeline(symbol, cik, run, events, interrupted):
    first = run[-1]
    roles = [name for name, members in (("Watch", first.view.watch), ("Daily", first.view.daily))
             if symbol in members]
    previous_member = downside_member(first, symbol, cik)
    if previous_member is None:
        roles.append("Downside N/A")
    elif previous_member:
        roles.append("Downside")
    start = "Evidence break · Restart" if interrupted else "Start"
    rows = [(first.date, start + " · " + (", ".join(roles) or "Off lists"))]
    for prev, day in pairwise(reversed(run)):
        a, b = prev.observations[symbol], day.observations[symbol]
        notes = list(events.get((symbol, day.date), ()))
        # A restored observation establishes status, not when membership changed.
        member = downside_member(day, symbol, cik)
        if member is None and previous_member is not None:
            notes.append("Downside N/A · Evidence break")
        elif member is not None and previous_member is None:
            notes.append("Downside restored · " + ("Selected" if member else "Not selected"))
        previous_member = member
        if a.accession and b.accession and a.accession != b.accession:
            notes.append(f"New filing observed · filed {b.filed}")
        for key, old, new in (("Grade", a.grade, b.grade), ("Entry", a.entry, b.entry),
                              ("Action", prev.actions[symbol], day.actions[symbol])):
            if old != new:
                notes.append(f"{key} {label(old)} → {label(new)}")
        if notes:
            rows.append((day.date, " / ".join(notes)))
    return table(["Session", "Key events"], rows)


def companies(days, changes, segments):
    candidates = sorted(set().union(*(set(d.view.watch) | d.view.daily | set(d.downside or {})
                                      for d in days if d)))
    events = list_events(changes)
    parts = [panel_start("Company Timeline", level=3, note=f"Fundamental Evolution · {len(candidates)} symbols"),
             '<div class="company-history">'
             '<p>Compare scores and key events within each verified segment. '
             'OCF growth appears only for comparable bases. Period return unavailable · '
             'archives lack a verified split history. Trailing returns are rolling measures.</p>']
    if not candidates:
        parts.append('<p>No recorded members.</p>')
    for symbol in candidates:
        runs = list(segments(symbol))
        parts.append(f'<details><summary>{escape(symbol)}</summary>')
        if sum(len(run) for _, run in runs) < len(days):
            parts.append('<p>Incomplete observations · no comparison across breaks.</p>')
        if not runs:
            parts.append('<p>Unknown · no verified observations.</p>')
        for i, (cik, run) in enumerate(reversed(runs)):
            parts.append(f'<p>CIK {escape(cik)} · {len(run)}/{len(days)} sessions</p>')
            parts.append(comparison(symbol, run))
            parts.append(timeline(symbol, cik, run, events, i > 0))
        parts.append('</details>')
    return ''.join(parts) + '</div></details>'
