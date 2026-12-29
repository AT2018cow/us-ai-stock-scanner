"""Read-only attention views over one sealed decision cross-section."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from statistics import median

from ..fundamentals.accounting import finite_number
from .model import StockDecision
from .review import issuer_cik


def pattern(r20: float, sma: float, r60: float, rs: float) -> str:
    if r20 >= .15 and sma > 1:
        if r60 < 0:
            return "RECOVERY"
        if rs > 0:
            return "BREAKOUT"
    return "LEADER" if r20 >= .08 and sma >= 1.10 and rs >= .10 else ""


@dataclass(frozen=True)
class Row:
    symbol: str
    cik: str | None
    industry: str
    grade: str
    quality: float
    valuation: float | None
    rank: int
    entry: str
    action: str
    blockers: tuple[str, ...]
    close: float | None
    r20: float
    sma: float
    r60: float
    rs: float
    shape: str


@dataclass
class Screen:
    day: str
    rows: dict[str, Row]
    daily: set[str]
    extra: set[str]
    reference: set[str]
    watch: list[str]
    original: list[str]
    gaps: int
    capacity: set[str]
    identities: dict[str, str | None]
    closes: dict[str, float | None]

    @property
    def visible(self):
        return self.daily | self.extra


def screen(day: str, decisions: tuple[StockDecision, ...], daily, extra=(), *, frozen=False) -> Screen:
    daily = set(daily)
    rows, returns = {}, {}
    identities, closes = {}, {}
    capacity = set()
    gaps = 0
    for d in decisions:
        symbol = d.symbol
        grade = d.quality.grade.value
        gates = {g.gate_key: g for g in d.entry.gate_results}
        fresh = (d.entry.market_asof == day and
                 all(k in gates and gates[k].status == "PASS"
                     for k in ("freshness", "benchmark_freshness")))
        # Frozen cross-sections have no live benchmark clock. The study verifies
        # the same-session benchmark and SIP metadata before invoking this path.
        if frozen and "benchmark_freshness" not in gates:
            fresh = (d.entry.market_asof == day and "freshness" in gates
                     and gates["freshness"].status == "PASS")
        # Old snapshots only have the sealed six-decimal observation.
        values = {k: finite_number(g.raw_observed if g.raw_observed is not None else g.observed)
                  for k, g in gates.items()}
        r20, sma, r60, rs = (values.get(k)
                             for k in ("ret20_band", "sma50_band", "ret60_trend", "rs60_qqq"))
        if fresh and r20 is not None:
            returns[symbol] = r20
            identities[symbol] = issuer_cik(d.provenance.get("cik"))
            closes[symbol] = finite_number(d.provenance.get("official_sip_close"))
        if grade not in ("A", "B"):
            continue
        if symbol not in daily and d.action_state.value == "PRIORITY_REVIEW":
            capacity.add(symbol)
        score = finite_number(d.quality.score)
        if (not fresh or d.entry.state.value == "INSUFFICIENT_DATA"
                or None in (r20, sma, r60, rs, score) or sma <= 0):
            identities.pop(symbol, None)
            gaps += 1
            continue
        p = d.provenance
        sic = str(p.get("sic") or "").removesuffix(".0")
        industry = sic.zfill(4)[:2] if sic.isdigit() and 0 < int(sic) <= 9999 else ""
        rows[symbol] = Row(
            symbol, issuer_cik(p.get("cik")), industry, grade, score,
            finite_number(d.quality.component_scores.get("valuation_context")),
            d.priority, d.entry.state.value, d.action_state.value,
            tuple(g.gate_key for g in gates.values() if g.blocking),
            finite_number(p.get("official_sip_close")), r20, sma, r60, rs,
            pattern(r20, sma, r60, rs))
    top = sorted(returns, key=lambda s: (-returns[s], s))[:(len(returns)+9)//10]
    reference = {d.symbol for d in decisions if d.symbol in top and d.quality.grade.value in ("A", "B")}
    pool = [r for s, r in rows.items() if s not in daily and s not in capacity]
    watch = sorted((r for r in pool if r.shape), key=lambda r: (-r.r20, -r.rs, -r.quality, r.symbol))
    original = sorted((r for r in pool if r.r20 >= .15 or (r.sma >= 1.10 and r.rs >= .05)),
                      key=lambda r: (r.grade, -r.quality, -r.r20, r.symbol))
    return Screen(day, rows, daily, set(extra) - daily, reference,
                  [r.symbol for r in watch], [r.symbol for r in original], gaps, capacity, identities, closes)


def trace(days, symbol):
    """Newest first. Never bridge missing observations or ticker reuse."""
    cik = days[0].identities.get(symbol)
    for i, day in enumerate(days):
        if symbol not in day.identities or (i and (not cik or cik != day.identities[symbol])):
            break
        yield day


def persistent(days, added=None):
    result = set()
    for s in set().union(*(d.reference for d in days[:5])):
        window = list(trace(days[:5], s))
        hits = [d for d in window if s in d.reference]
        if len(window) == 5 and len(hits) >= 3 and all(
                s not in d.visible and (not added or s not in getattr(d, added)) for d in hits):
            result.add(s)
    return result


def industries(days):
    current = days[0]
    groups = defaultdict(list)
    # Pick the strongest listed share per issuer, consistently for both counts.
    issuers = {}
    for r in sorted(current.rows.values(), key=lambda r: (r.symbol not in current.watch, -r.r20, r.symbol)):
        if r.cik:
            issuers.setdefault(r.cik, r)
    for r in issuers.values():
        groups[r.industry].append(r)
    base = median(r.r20 for r in issuers.values()) if issuers else 0
    unknown = len(groups.pop("", []))
    counts = {k: len(v) for k, v in groups.items() if len(v) < 5}
    # Each date can have a different representative share class.
    observable = [set(day.identities.values()) for day in days[:6]]
    watched = [{day.identities[s] for s in day.watch} for day in days[:6]]
    results = []
    for code, members in groups.items():
        if code in counts:
            continue
        hits = [r.symbol for r in members if r.symbol in current.watch]
        new = 0
        comparable = 0
        for r in members:
            if len(observable) == 6 and all(r.cik in ids for ids in observable):
                comparable += 1
                new += int(r.cik not in watched[5] and any(r.cik in ids for ids in watched[:5]))
        mid = median(r.r20 for r in members)
        results.append((code, len(members), hits, mid, mid-base, new, comparable))
    results.sort(key=lambda x: (-len(x[2])/x[1], -len(x[2]), x[0]))
    return results[:5], counts, unknown, sum(not r.cik for r in current.rows.values())
