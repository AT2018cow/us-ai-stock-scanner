"""English period view over sealed daily decisions, newest session first."""
from collections import defaultdict
from dataclasses import dataclass, field
from html import escape

from ..fundamentals.accounting import finite_number
from ..decision.momentum_watch import Screen, industries, persistent, screen
from ..decision.research_workflow import ResearchArchive, comparable_archives, prior_session
from ..decision.review import issuer_cik
from .daily_snapshot import evidence, jump, label, market_label, score
from .momentum_watch import WATCH_CARD_COUNT, displayed_symbols, table
from .short_research import load_short_snapshot


@dataclass
class Session:
    archive: ResearchArchive
    view: Screen
    actions: dict[str, str]
    downside: dict[str, str | None] | None
    market: str = "Unknown"
    observations: dict[str, tuple[str, float | None, float | None]] = field(init=False, default_factory=dict)

    def __post_init__(self):
        # Capture individual observations before dropping the heavy decision objects.
        # A change in grade does not invalidate an otherwise verified price.
        for d in self.archive.decisions:
            gate = next((g for g in d.entry.gate_results if g.gate_key == "ret20_band"), None)
            ret = None
            if gate and d.symbol in self.view.identities:
                ret = finite_number(gate.raw_observed if gate.raw_observed is not None else gate.observed)
            self.observations[d.symbol] = (
                d.quality.grade.value, finite_number(d.quality.component_scores.get("valuation_context")), ret
            )

    @property
    def date(self):
        return self.view.day


def summarize(archive, folder):
    """Keep only small projections in the export cache, not the decision histories."""
    symbols = displayed_symbols((folder / "action_list.md").read_text(encoding="utf-8"))
    view = screen(archive.day, archive.decisions, archive.daily, symbols)
    actions = {d.symbol: d.action_state.value for d in archive.decisions
               if d.quality.grade.value != "UNRATED" and d.entry.state.value != "INSUFFICIENT_DATA"}
    short = None
    if (archive.manifest.get("short_research") or {}).get("enabled"):
        result = load_short_snapshot(folder, archive.manifest)
        if result.status in {"ready", "no_candidates"}:
            short = {item.symbol: issuer_cik(item.cik) for item in result.selected}
    session = Session(archive, view, actions, short, market_label([], archive.decisions))
    session.archive = ResearchArchive(archive.manifest, (), archive.digest)
    return session


def period(end, lookup):
    """Mark holes explicitly. Only adjacent, ordered, policy-compatible archives can connect."""
    dates, sessions = [], []
    token = end
    for _ in range(20):
        dates.append(token)
        sessions.append(lookup(token))
        token = prior_session(token)
    return dates, sessions


def symbol_id(day, symbol):
    if day is None or symbol not in day.actions:
        return None
    return day.view.identities.get(symbol)


def transitions(days):
    changes = defaultdict(list)
    for now, before in zip(days, days[1:]):
        if not now or not before or not comparable_archives(now.archive, before.archive):
            continue
        a, b = before.view, now.view
        old, new = set(a.watch), set(b.watch)
        for s in sorted(old | new | a.daily | b.daily):
            row = (now.date, s)
            cik = symbol_id(now, s)
            if not cik or symbol_id(before, s) != cik:
                if s in (old ^ new) | (a.daily ^ b.daily):
                    changes["Unknown"].append((*row, "Missing data or issuer mismatch"))
                continue
            if s in new - old:
                changes["Joined watch"].append((*row, "From daily list" if s in a.daily else "Watch entry"))
            if s in old - new:
                why = ("Daily list" if s in b.daily else "Priority outside list" if s in b.capacity
                       else "Watch criteria no longer met")
                changes["Left watch"].append((*row, why))
            if s in a.daily ^ b.daily:
                changes["Daily list"].append((*row, "Entered" if s in b.daily else "Exited"))
            if before.actions[s] != now.actions[s]:
                changes["Action"].append((*row, label(before.actions[s]) + " → " + label(now.actions[s])))
        # A move is an entry into a new destination while previously on another
        # list. The origin may still be held. Persistent overlaps are not moves.
        origins = {"Watch": old, "Daily": a.daily}
        destinations = {"Watch": new, "Daily": b.daily}
        if now.downside is not None and before.downside is not None:
            prior_short, current_short = set(), set()
            for s in sorted(now.downside.keys() | before.downside.keys()):
                cik = symbol_id(now, s)
                if (not cik or cik != symbol_id(before, s) or
                        any(s in d.downside and d.downside[s] != cik for d in (before, now))):
                    changes["Unknown"].append((now.date, s, "Downside identity unavailable"))
                    continue
                if s in before.downside:
                    prior_short.add(s)
                if s in now.downside:
                    current_short.add(s)
                if s in prior_short ^ current_short:
                    note = "Entered" if s in current_short else "Exited"
                    changes["Downside"].append((now.date, s, note))
            origins["Downside"] = prior_short
            destinations["Downside"] = current_short
        for target, members in destinations.items():
            for s in sorted(members - origins[target]):
                cik = symbol_id(now, s)
                if cik and symbol_id(before, s) == cik:
                    for source, prior in origins.items():
                        if s in prior:
                            changes["Across lists"].append((now.date, s, f"{source} → {target}"))
    return changes


def fold(title, headers, rows):
    if not rows:
        return ""
    return (f'<details><summary>{escape(title)} · {len(rows)}</summary>' +
            table(headers, rows) + '</details>')


def names(symbols):
    return escape(", ".join(sorted(symbols))) or "None"


def connected(days):
    return all(days) and all(comparable_archives(a.archive, b.archive)
                             for a, b in zip(days, days[1:]))


def history(days, dates):
    latest = days[0].view
    # Separate ticker reuses. Do not connect observations across an archive break.
    candidates = set().union(*(set(d.view.watch) | d.view.daily | set(d.downside or {}) for d in days if d))
    order = dict.fromkeys([*latest.watch, *days[0].archive.daily, *sorted(candidates)])
    parts = []
    for symbol in order:
        rows = []
        for date, day in zip(dates, days):
            cik = symbol_id(day, symbol)
            if not cik:
                rows.append((date, "Unknown", "—", "—", "—", "—"))
                continue
            view = day.view
            grade, valuation, ret = day.observations.get(symbol, ("—", None, None))
            roles = []
            if symbol in view.watch:
                roles.append("Watch")
            if symbol in view.daily:
                roles.append("Daily")
            if day.downside is None:
                roles.append("Downside N/A")
            elif day.downside.get(symbol) == cik:
                roles.append("Downside")
            rows.append((date, cik, ", ".join(roles) or "—", label(day.actions[symbol]),
                         f"{grade} / {score(valuation)}", f"{ret:+.1%}" if ret is not None else "—"))
        parts.append(fold(symbol, ["Session", "CIK", "Lists", "Action", "Grade / Val", "20D"], rows))
    return ('<details><summary>Stock histories · daily observations</summary>'
            '<p>Read by CIK. Dashes indicate no recorded value or membership. '
            '20D is trailing momentum, not a period return.</p>' + ''.join(parts) + '</details>')


def sector_review(days):
    groups, _, unknown, missing = industries([days[0].view])
    rows = []
    for code, n, hits, median, _, _, _ in groups:
        # Compare only issuers with a known industry and presence throughout.
        cohort = None
        memberships = []
        if connected(days):
            for d in days:
                issuers = {r.cik for r in d.view.rows.values() if r.cik and r.industry == code}
                cohort = issuers if cohort is None else cohort & issuers
                memberships.append({d.view.rows[s].cik for s in d.view.watch})
        delta = "Unknown"
        if cohort:
            change = len(cohort & memberships[0]) - len(cohort & memberships[-1])
            delta = f"{change:+d} of {len(cohort)}"
        rows.append((code, f"{len(hits)}/{n}", delta, f"{median:+.1%}", ", ".join(hits[:3])))
    return ('<h3>Industry breadth</h3><p>Top five SIC groups by current watch share. '
            'One share class per issuer, at least five A/B issuers. Net change uses continuous issuers only.</p>' +
            (table(["SIC", "Watch", "Net / matched", "Median 20D", "Examples"], rows)
             if rows else "<p>No eligible groups.</p>") +
            f'<p class="note">Missing SIC · {unknown} issuers. Missing CIK · {missing} symbols.</p>')


def audit(days):
    rows = []
    for d in days:
        if not d:
            continue
        v = d.view
        ref = v.reference
        rows.append((d.date, len(ref), len(ref & v.daily), len(ref & v.extra),
                     len(ref.intersection(v.watch[:10])), len(ref.intersection(v.watch[:WATCH_CARD_COUNT])),
                     len(ref.intersection(v.watch)), len((ref & set(v.watch)) - v.visible),
                     len(ref - v.visible - set(v.watch))))
    v = days[0].view
    cases = []
    for s in sorted(v.reference - v.daily - v.capacity, key=lambda x: (-v.rows[x].r20 if x in v.rows else 0, x)):
        if s not in v.rows:
            continue
        r = v.rows[s]
        seen = "Extra" if s in v.extra else "Watch" if s in v.watch else "Missed"
        cases.append((s, r.rank, r.grade, f"{r.r20:+.1%}", seen, label(r.entry),
                      ", ".join(label(g) for g in r.blockers) or "None"))
    missed = v.reference - v.visible - set(v.watch)
    recurring = None
    if connected(days[:5]):
        recurring = persistent([d.view for d in days[:5]], "watch")
    return ('<h3>Coverage audit</h3><p>A/B names in the top decile of valid 20-day returns. '
            'Columns overlap. Top 10 is the historical benchmark, Top 15 the default display. '
            'Missed means absent from the original daily report and the full watch.</p>' +
            fold("Daily coverage", ["Session", "Ref", "Daily", "Extra", "Top 10", "Top 15",
                                    "All watch", "Added", "Missed"], rows) +
            fold("Off-list examples by 20D return", ["Stock", "Rank", "Grade", "20D", "Seen", "Entry", "Blockers"],
                 cases[:15]) +
            f'<p>Currently missed · {names(missed)}</p><p>Repeated misses in the last five sessions '
            f'(at least three reference hits, never covered on a hit) · '
            f'{names(recurring) if recurring is not None else "Unknown"}</p>')


def window(dates, days):
    n = len(days)
    current = days[0].view
    missing = [date for date, day in zip(dates, days) if not day]
    pairs = sum(bool(a and b and comparable_archives(a.archive, b.archive)) for a, b in zip(days, days[1:]))
    changes = transitions(days)
    complete = connected(days)
    always, emerging, unresolved = [], [], []
    if complete:
        for s in current.watch:
            cik = symbol_id(days[0], s)
            if not cik or not all(symbol_id(d, s) == cik for d in days):
                unresolved.append(s)
                continue
            if all(s in d.view.watch for d in days):
                always.append(s)
            elif s not in days[-1].view.watch:
                emerging.append(s)
    parts = [f'<section class="period range-{n}"><h2>{dates[-1]} – {dates[0]}</h2>',
             f'<p>{n-len(missing)}/{n} sessions · {pairs}/{n-1} comparable daily pairs</p>']
    if missing:
        parts.append(f'<p class="alert">Missing or unavailable · {names(missing)}</p>')
    if not complete:
        parts.append('<p>Incomplete window. No transitions across gaps, incompatible policies or reversed clocks.</p>')
    totals = [(d.date, len(d.view.watch), len(d.view.daily), len(d.downside) if d.downside is not None else "N/A",
               d.market) for d in days if d]
    parts.append('<div class="highlights">' + "".join(
        f"<div><b>{value}</b>{title}</div>" for title, value in (
            ("Watch now", len(current.watch)), ("Watch entries", len(changes["Joined watch"]) if pairs else "N/A"),
            ("Daily changes", len(changes["Daily list"]) if pairs else "N/A"))) + "</div>")
    parts.append(fold("Session breakdown", ["Session", "Watch", "Daily", "Downside", "Market"], totals))
    parts.append('<p class="note">Entries and daily list moves count verified events, including repeat visits.</p>')
    parts.append('<h3>Momentum Watch</h3><p>For research only. Not an entry signal. '
                 'All matches count, including names below rank 15.</p>')
    sustained = names(always) if complete and (always or not unresolved) else "Unknown"
    parts.append(f'<p>Present every session · {sustained}</p>')
    new = names(emerging) if complete and (emerging or not unresolved) else "Unknown"
    parts.append(f'<p>On watch now, absent at start · {new}</p>')

    if unresolved:
        parts.append(f'<p class="alert">Continuity · Unknown · {names(unresolved)}</p>')

    def events(key):
        rows = changes[key]
        return fold(key, ["Session", "Stock", "Event"], rows) if rows else (
            f'<p class="note">{key} · No verified events</p>')

    parts.extend([events("Joined watch"), events("Left watch"), "<h3>Daily Action List</h3>",
                  events("Daily list"), events("Action"), "<h3>Cross-list activity</h3>",
                  '<p>Roles can overlap. An appearance in another list does not imply a reversal.</p>',
                  events("Across lists"), events("Unknown"), history(days, dates), sector_review(days)])
    short = [(d.date, ", ".join(sorted(d.downside)) or "No candidates") for d in days
             if d and d.downside is not None]
    parts.extend(['<h3>Downside Research</h3><p>Independent research only. Borrow availability is not verified. '
                  'N/A indicates no completed screen on file.</p>',
                  table(["Session", "Selected"], short) if short else "<p>No completed screens.</p>",
                  events("Downside"), audit(days), jump("top", "Back to top"), "</section>"])
    return "".join(parts)


def render(current, dates, days, original):
    parts = ['<header id="top" tabindex="-1"><h1>Trend Review</h1></header>',
             '<div class="periods">']
    for n in (5, 20):
        checked = " checked" if n == 5 else ""
        parts.append(f'<input type="radio" id="period-{n}" name="window"{checked}>'
                     f'<label for="period-{n}">{n} sessions</label>')
    parts.append(jump("weekly", "Weekly list"))
    for n in (5, 20):
        parts.append(window(dates[:n], days[:n]))
    parts.append('</div>')
    symbols = current.manifest["weekly_symbols"]
    by_symbol = {d.symbol: d for d in current.decisions}
    reports = {node.summary.get_text().removeprefix("Full Report · "): node
               for node in original.select("details.inline-report")}
    parts.append(f'<details id="weekly" tabindex="-1"><summary>Official weekly review · {len(symbols)}</summary>'
                 '<p>Separate weekly selection. Period changes above use the daily list.</p>')
    for i, s in enumerate(symbols, 1):
        d = by_symbol[s]
        parts.append(f'<details class="weekly-stock"><summary>{i:02} · <b>{escape(s)}</b> · '
                     f'{d.quality.grade.value} · {label(d.action_state.value)}</summary>'
                     f'{evidence(d)}{reports.get(s, "")}</details>')
    if not symbols:
        parts.append("<p>No stocks on this week's official list.</p>")
    parts.append("</details>")
    for node in original.find_all("details", recursive=False):
        if node.summary and node.summary.get_text(strip=True).startswith(("Downside Research", "Short Research")):
            parts.append(str(node))
    return "".join(parts)


STYLE = """
.highlights{display:grid;grid-template-columns:repeat(3,1fr);gap:.45rem;margin:.85rem 0}
.highlights div{padding:.65rem .4rem;border-radius:.45rem;background:var(--panel);color:var(--muted);
text-align:center;font-size:.78rem}
.highlights b{display:block;font-size:1.45rem;color:var(--link)}
.periods>label{display:inline-block;padding:.55rem .4rem;cursor:pointer;margin-right:.5rem}
.periods>input:checked+label{color:var(--accent);font-weight:bold;border-bottom:2px solid}
#period-5:checked~.range-20,#period-20:checked~.range-5{display:none}
.period h2{font-size:1.05rem}
.period h3{font-size:1.13rem;border-top:1px solid var(--border);padding-top:1rem}
.period p,.period table{font-size:.88rem}
.period table{white-space:nowrap;font-variant-numeric:tabular-nums}
.period th,.period td{border:none;border-bottom:1px solid var(--border);padding:.42rem .55rem;text-align:right}
.period th:first-child,.period td:first-child{text-align:left}
.period table tbody tr:hover{background:var(--panel)}
.period summary,#weekly>summary{font-weight:600}
"""
