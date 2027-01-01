"""English period view over sealed daily decisions, newest session first."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from html import escape
from itertools import groupby

from ..decision.momentum_watch import Screen, industries, persistent, screen
from ..decision.research_workflow import ResearchArchive, comparable_archives, prior_session
from ..decision.review import issuer_cik
from .company_timeline import Observation, companies, observe
from .daily_snapshot import evidence, jump, label, market_label, panel_start, score
from .momentum_watch import WATCH_CARD_COUNT, displayed_symbols, table
from .short_research import load_short_snapshot


WINDOWS = (5, 20, 60, 120)


@dataclass
class Session:
    archive: ResearchArchive
    view: Screen
    actions: dict[str, str]
    downside: dict[str, str | None] | None
    market: str = "Unknown"
    observations: dict[str, Observation] = field(init=False, default_factory=dict)

    def __post_init__(self):
        # Capture individual observations before dropping the heavy decision objects.
        # A change in grade does not invalidate an otherwise verified price.
        for d in self.archive.decisions:
            self.observations[d.symbol] = observe(d, d.symbol in self.view.identities)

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
    for _ in range(max(WINDOWS)):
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


def panel(title, *content, count=None):
    return panel_start(title, count, level=3) + "".join(content) + "</details>"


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
            obs = day.observations[symbol]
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
                         f"{obs.grade} / {score(obs.valuation)}", f"{obs.r20:+.1%}" if obs.r20 is not None else "—"))
        parts.append(fold(symbol, ["Session", "CIK", "Lists", "Action", "Grade / Val", "20D"], rows))
    return (panel_start("Stock histories", len(parts), level=3) +
            '<p>Read by CIK. Dashes indicate no recorded value or membership. '
            '20D is trailing momentum, not a period return.</p>' + ''.join(parts) + '</details>')


def sector_review(days, *, strict_sic=False):
    view = days[0].view
    excluded = 0
    if strict_sic:
        valid, _, excluded = issuer_groups(view)
        # Filter before picking a representative share or applying the five-company floor.
        view = replace(view, rows={s: r for s, r in view.rows.items() if not r.cik or r.cik in valid})
    groups, _, unknown, missing = industries([view])
    coverage = "Missing or conflicting SIC" if strict_sic else "Missing SIC"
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
    content = ('<p>Top five SIC groups by current watch share. '
            'One share class per issuer, at least five A/B issuers. Net change uses continuous issuers only.</p>' +
            (table(["SIC", "Watch", "Net / matched", "Median 20D", "Examples"], rows)
             if rows else "<p>No eligible groups.</p>") +
            f'<p class="note">{coverage} · {unknown + excluded} issuers. Missing CIK · {missing} symbols.</p>')
    return content if strict_sic else panel("Industry breadth", content)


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
    return panel('Coverage audit', '<p>A/B names in the top decile of valid 20-day returns. '
            'Columns overlap. Top 10 is the historical benchmark, Top 15 the default display. '
            'Missed means absent from the original daily report and the full watch.</p>' +
            fold("Daily coverage", ["Session", "Ref", "Daily", "Extra", "Top 10", "Top 15",
                                    "All watch", "Added", "Missed"], rows) +
            fold("Off-list examples by 20D return", ["Stock", "Rank", "Grade", "20D", "Seen", "Entry", "Blockers"],
                 cases[:15]) +
            f'<p>Currently missed · {names(missed)}</p><p>Repeated misses in the last five sessions '
            f'(at least three reference hits, never covered on a hit) · '
            f'{names(recurring) if recurring is not None else "Unknown"}</p>')


def missing_ranges(dates, days):
    ranges = []
    for missing, group in groupby(zip(dates, days), key=lambda pair: pair[1] is None):
        if missing:
            tokens = [date for date, _ in group]
            ranges.append(tokens[0] if len(tokens) == 1 else f"{tokens[-1]} – {tokens[0]}")
    return ", ".join(reversed(ranges))


def issuer_groups(view):
    """Map each unambiguous issuer to one SIC and count any watched share."""
    codes = defaultdict(set)
    watched = set(view.watch)
    hits = set()
    for row in view.rows.values():
        if row.cik:
            codes[row.cik].add(row.industry)
            if row.symbol in watched:
                hits.add(row.cik)
    valid = {c: next(iter(v)) for c, v in codes.items() if len(v) == 1 and "" not in v}
    return valid, hits, len(codes) - len(valid)


def rotation(days):
    title = "Industry Rotation"
    if not connected(days):
        return panel(title, "<p>Period change · Unknown. Current breadth only.</p>",
                     sector_review(days, strict_sic=True))
    start, old, bad_start = issuer_groups(days[-1].view)
    end, new, bad_end = issuer_groups(days[0].view)
    groups = defaultdict(set)
    for cik, code in start.items():
        if end.get(cik) == code:
            groups[code].add(cik)
    changes = []
    for code, members in groups.items():
        n = len(members)
        if n >= 5:
            a, b = len(members & old), len(members & new)
            if a != b:
                changes.append(((b - a) / n, code, f"{a}/{n}", f"{b}/{n}"))
    parts = ["<p>Watch share among A/B issuers matched at both endpoints by CIK and SIC "
             "(minimum five). Not a measure of fund flows or continuous membership.</p>",
             f"<p>Missing or conflicting SIC · {bad_start} at start, {bad_end} at end. "
             f"Matched issuers · {sum(map(len, groups.values()))}.</p>"]
    changes.sort(key=lambda row: (-abs(row[0]), row[1]))
    for sign, label_text in ((1, "Expanding"), (-1, "Contracting")):
        rows = [(code, a, b, f"{delta*100:+.1f} pp") for delta, code, a, b in changes if sign*delta > 0]
        parts.append(table([label_text + " · SIC", "Start", "End", "Change"], rows[:5])
                     if rows else f"<p>{label_text} · No verified changes</p>")
    return panel(title, *parts)


def segments(days, symbol, links):
    """Newest first. A gap for this security also breaks its own observation run."""
    run = []
    identity = None
    for i, day in enumerate(days):
        cik = symbol_id(day, symbol)
        if run and (not links[i] or cik != identity):
            yield identity, run
            run = []
        if cik:
            identity = cik
            run.append(day)
    if run:
        yield identity, run


def ranked_table(headers, rows):
    if not rows:
        return "<p>No verified matches</p>"
    return table(headers, rows[:10]) + fold("More results", headers, rows[10:])


def long_summary(days, changes=None):
    n = len(days)
    links = [False] + [bool(a and b and comparable_archives(a.archive, b.archive))
                       for a, b in zip(days, days[1:])]
    leaders, audit_rows, dates, unknown = [], [], [], []
    candidates = set()
    for day in days:
        if day:
            for s in sorted(set(day.view.watch) | day.view.reference):
                candidates.add(s)
                if not symbol_id(day, s):
                    unknown.append((day.date, s, "Issuer or decision unavailable"))
    for s in sorted(candidates):
        shown = set()
        for cik, run in segments(days, s, links):
            key = (s, cik)
            span = f"{run[-1].date} – {run[0].date}"
            observed = len(run)
            watch = sum(s in d.view.watch for d in run)
            if watch and cik not in shown:
                shown.add(cik)
                daily = sum(s in d.view.daily for d in run)
                leaders.append(((-watch, daily, *key), (s, f"{watch}/{observed}", f"{daily}/{observed}",
                                                        f"{observed}/{n}", span, cik)))
            hits = [d for d in run if s in d.view.reference]
            if not hits:
                continue
            off = [d for d in hits if s not in d.view.daily]
            missed = [d for d in off if s not in d.view.extra and s not in d.view.watch]
            counts = Counter(g for d in off for g in set(d.view.rows[s].blockers))
            top = min(counts, key=lambda g: (-counts[g], g)) if counts else None
            reason = f"{label(top)} × {counts[top]}" if top else "—"
            row = (s, len(hits), len(off), len(missed), sum(s in d.view.capacity for d in off),
                   reason, span, cik)
            audit_rows.append(((-len(missed), -len(off), -len(hits), *key), row))
            dates.append((s, cik, span, *(", ".join(d.date for d in group) or "—"
                                         for group in (hits, off, missed))))
    return "".join([
        panel_start("Persistent Leaders", len(leaders), level=3),
        "<p>For research only. Not an entry signal. "
        "Latest continuous segment with a full-watch hit per security, including exits. "
        "Watch and Daily counts use observed sessions only.</p>",
        ranked_table(["Stock", "Watch", "Daily", "Observed", "Segment", "CIK"],
                     [row for _, row in sorted(leaders)]),
        "</details>", rotation(days),
        panel_start("Coverage Audit", level=3),
        "<p>Ref · A/B names in the top decile of valid 20-day returns. "
        "Off Daily · reference days outside the daily list. Missed · also absent from original extras "
        "and the full watch. Priority counts off-list priority days. Blockers show frequency, not cause. "
        "Each row covers one continuous segment.</p>",
        ranked_table(["Stock", "Ref", "Off Daily", "Missed", "Priority", "Top blocker", "Segment", "CIK"],
                     [row for _, row in sorted(audit_rows, key=lambda item: item[0])]),
        fold("Reference dates", ["Stock", "CIK", "Segment", "Ref", "Off Daily", "Missed"], dates),
        fold("Unknown watch or reference observations", ["Session", "Stock", "Reason"], unknown),
        "</details>",
        companies(days, changes if changes is not None else transitions(days),
                  lambda symbol: segments(days, symbol, links)),
    ])


def window(dates, days):
    n = len(days)
    current = days[0].view
    missing = [date for date, day in zip(dates, days) if not day]
    pairs = sum(bool(a and b and comparable_archives(a.archive, b.archive)) for a, b in zip(days, days[1:]))
    changes = transitions(days)
    complete = connected(days)
    always, emerging, unresolved = [], [], []
    if complete and n <= 20:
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
        parts.append(f'<p class="alert">Missing or unavailable · {escape(missing_ranges(dates, days))}</p>')
    if not complete:
        parts.append('<p>Incomplete window. No transitions across gaps, incompatible policies or reversed clocks.</p>')
    totals = [(d.date, len(d.view.watch), len(d.view.daily), len(d.downside) if d.downside is not None else "N/A",
               d.market) for d in days if d]
    parts.append('<div class="highlights">' + "".join(
        f"<div><b>{value}</b>{title}</div>" for title, value in (
            ("Watch now", len(current.watch)), ("Watch entries", len(changes["Joined watch"]) if pairs else "N/A"),
            ("Daily changes", len(changes["Daily list"]) if pairs else "N/A"))) + "</div>")

    def events(key):
        rows = changes[key]
        return fold(key, ["Session", "Stock", "Event"], rows) if rows else (
            f'<p class="note">{key} · No verified events</p>')

    if n > 20:
        parts.extend([long_summary(days, changes),
                      panel("Daily Action List & Downside Research",
                            "<p>Verified adjacent sessions only. Roles can overlap. Downside requires two "
                            "completed screens. N/A indicates no completed screen.</p>",
                            fold("Session breakdown", ["Session", "Watch", "Daily", "Downside", "Market"], totals),
                            events("Daily list"), events("Action"), events("Across lists"), events("Downside"),
                            events("Joined watch"), events("Left watch"), events("Unknown")),
                      "</section>"])
        return "".join(parts)

    parts.append(panel("Session breakdown",
                       '<p class="note">Entries and daily list moves count verified events, including repeat visits.</p>',
                       table(["Session", "Watch", "Daily", "Downside", "Market"], totals), count=len(totals)))
    parts.append(panel_start("Momentum Watch", len(current.watch), level=3,
                             note="For research only. Not an entry signal."))
    parts.append('<p>All matches count, including names below rank 15.</p>')
    sustained = names(always) if complete and (always or not unresolved) else "Unknown"
    parts.append(f'<p>Present every session · {sustained}</p>')
    new = names(emerging) if complete and (emerging or not unresolved) else "Unknown"
    parts.append(f'<p>On watch now, absent at start · {new}</p>')

    if unresolved:
        parts.append(f'<p class="alert">Continuity · Unknown · {names(unresolved)}</p>')

    parts.extend([events("Joined watch"), events("Left watch"), "</details>",
                  panel("Daily Action List", events("Daily list"), events("Action")),
                  panel("Cross-list activity",
                        "<p>Roles can overlap. An appearance in another list does not imply a reversal.</p>",
                        events("Across lists"), events("Unknown")),
                  history(days, dates), sector_review(days)])
    short = [(d.date, ", ".join(sorted(d.downside)) or "No candidates") for d in days
             if d and d.downside is not None]
    parts.extend([panel("Downside Research",
                        "<p>Independent research only. Borrow availability is not verified. "
                        "N/A indicates no completed screen on file.</p>",
                        table(["Session", "Selected"], short) if short else "<p>No completed screens.</p>",
                        events("Downside")), audit(days), "</section>"])
    return "".join(parts)


def render(current, dates, days, original):
    parts = ['<header id="top" tabindex="-1"><h1>Trend Review</h1></header>',
             '<div class="periods">']
    for n in WINDOWS:
        checked = " checked" if n == 5 else ""
        parts.append(f'<input type="radio" id="period-{n}" name="window" aria-label="{n} sessions"{checked}>'
                     f'<label for="period-{n}">{n}<span> sessions</span></label>')
    for n in WINDOWS:
        parts.append(window(dates[:n], days[:n]))
    parts.append('</div>')
    symbols = current.manifest["weekly_symbols"]
    by_symbol = {d.symbol: d for d in current.decisions}
    reports = {node.summary.get_text().removeprefix("Full Report · "): node
               for node in original.select("details.inline-report")}
    parts.append(panel_start("Official weekly review", len(symbols), key="weekly") +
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
    parts.append(jump("top", "Back to top"))
    return "".join(parts)


STYLE = """
.highlights{display:grid;grid-template-columns:repeat(3,1fr);gap:.45rem;margin:.85rem 0}
.highlights div{padding:.65rem .4rem;border-radius:.45rem;background:var(--panel);color:var(--muted);
text-align:center;font-size:.78rem}
.highlights b{display:block;font-size:1.45rem;color:var(--link)}
.periods>label{display:inline-block;padding:.55rem .4rem;cursor:pointer;margin-right:.5rem}
.periods>input:checked+label{color:var(--accent);font-weight:bold;border-bottom:2px solid}
.period:is(.range-60,.range-120) td{white-space:normal;min-width:3rem;max-width:22rem}
.periods>label{white-space:nowrap}
@media(max-width:720px){
.periods>label{font-size:.85rem;padding-inline:.15rem;margin-right:.25rem}
.periods>label span{display:none}
.periods>label::after{content:"D"}
}
.period h2{font-size:1.05rem}
.period h3{font-size:1.13rem;border-top:1px solid var(--border);padding-top:1rem}
.period p,.period table{font-size:.88rem}
.period table{white-space:nowrap;font-variant-numeric:tabular-nums}
.period th,.period td{border:none;border-bottom:1px solid var(--border);padding:.42rem .55rem;text-align:right}
.period th:first-child,.period td:first-child{text-align:left}
.period table tbody tr:hover{background:var(--panel)}
.period summary,#weekly>summary{font-weight:600}
.period .company-history table:last-child :is(th,td){text-align:left}
@media(max-width:520px){
.period .company-history table{display:table;table-layout:fixed;width:100%;font-size:.78rem}
.period .company-history table :is(th,td){white-space:normal;padding:.35rem .15rem;overflow-wrap:anywhere}
.period .company-history th:first-child{width:31%}
}
"""

STYLE += "".join(f"#period-{n}:checked ~ .period:not(.range-{n}){{display:none}}" for n in WINDOWS)
