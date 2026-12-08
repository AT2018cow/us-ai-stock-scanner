"""Point-in-time price and liquidity gates for new session research leads."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isclose, isfinite
from statistics import median
from typing import Sequence

from .session_calendar import Phase, TradingWindow

DISCOVERY_VERSION = "session_discovery_v1"
GAP_DISCOVERY_VERSION = "session_discovery_v2"
WINDOW = timedelta(minutes=5)
QUOTE_MAX_AGE = timedelta(seconds=180)
BENCHMARK_MAX_SKEW = timedelta(seconds=120)
MIN_DOLLARS = 50_000
MAX_SPREAD = 0.005
MIN_EXCESS = 0.01
MIN_HISTORY = 10
VOLUME_MULTIPLE = 2


@dataclass(frozen=True)
class DiscoveryThresholds:
    min_dollars: float = MIN_DOLLARS
    max_spread: float = MAX_SPREAD
    min_excess: float = MIN_EXCESS
    volume_multiple: float = VOLUME_MULTIPLE


DEFAULT_THRESHOLDS = DiscoveryThresholds()


@dataclass(frozen=True)
class Quote:
    event_at: datetime
    available_at: datetime
    bid: float
    ask: float
    bid_size: float
    ask_size: float

    @property
    def valid(self) -> bool:
        return (all(isfinite(value) and value > 0 for value in (self.bid, self.ask, self.bid_size, self.ask_size))
                and self.bid <= self.ask)

    @property
    def mid(self) -> float:
        return self.bid / 2 + self.ask / 2

    @property
    def spread(self) -> float:
        return (self.ask - self.bid) / self.mid


@dataclass(frozen=True)
class Trade:
    identity: str
    event_at: datetime
    available_at: datetime
    price: float
    shares: float


@dataclass(frozen=True)
class Series:
    feed: str
    quotes: Sequence[Quote]
    trades: Sequence[Trade] = ()
    trade_windows_complete: bool = False
    price_basis_verified: bool = False
    halted: bool = False


@dataclass(frozen=True)
class DiscoveryResult:
    state: str
    reason: str
    direction: str | None = None
    excess: float | None = None
    dollars: float | None = None
    spread: float | None = None
    volume_multiple: float | None = None
    close_return: float | None = None
    phase_return: float | None = None


@dataclass(frozen=True)
class GapReference:
    stock: Quote
    benchmark: Quote
    kind: str
    source_sha256: str
    print_times_utc: tuple[str, str] | None = None


@dataclass(frozen=True)
class OpeningGap:
    reference: GapReference
    opening_stock: Quote
    opening_benchmark: Quote
    first_window_state: str
    excess: float

    def provenance(self) -> dict:
        return {
            "kind": self.reference.kind,
            "source_sha256": self.reference.source_sha256,
            "stock_anchor_at_utc": self.reference.stock.event_at.isoformat(),
            "benchmark_anchor_at_utc": self.reference.benchmark.event_at.isoformat(),
            "stock_open_at_utc": self.opening_stock.event_at.isoformat(),
            "benchmark_open_at_utc": self.opening_benchmark.event_at.isoformat(),
            "anchor_known_at_utc": max(self.reference.stock.available_at, self.reference.benchmark.available_at).isoformat(),
            **({"auction_print_times_utc": list(self.reference.print_times_utc)}
               if self.reference.print_times_utc is not None else {}),
            "anchor_gap_seconds": (self.opening_stock.event_at - self.reference.stock.event_at).total_seconds(),
            "opening_excess": self.excess,
            "first_window_state": self.first_window_state,
        }


def _visible(event, start: datetime, stop: datetime, asof: datetime) -> bool:
    return start <= event.event_at < stop and event.event_at <= event.available_at <= asof


def _dollars(
    trades: Sequence[Trade], start: datetime, stop: datetime, asof: datetime,
    seen: dict[str, Trade],
) -> float | None:
    visible = {}
    for trade in trades:
        if not _visible(trade, start, stop, asof):
            continue
        if not trade.identity or not all(isfinite(x) and x > 0 for x in (trade.price, trade.shares)):
            return None
        prior = seen.setdefault(trade.identity, trade)
        if (prior.event_at, prior.price, prior.shares) != (trade.event_at, trade.price, trade.shares):
            return None
        visible.setdefault(trade.identity, trade)
    total = sum(trade.price * trade.shares for trade in visible.values())
    return total if isfinite(total) else None


def quote_within_spread(quote: Quote, max_spread: float | None) -> bool:
    return quote.valid and (max_spread is None or quote.spread <= max_spread or isclose(quote.spread, max_spread))


def _first_common_quotes(
    quotes: list[Quote], benchmark: list[Quote], *, max_spread: float | None = None,
) -> tuple[Quote, Quote] | None:
    """Pick the earliest observable synchronized starting pair."""
    j = 0
    for quote in quotes:
        if not quote_within_spread(quote, max_spread):
            continue
        while j < len(benchmark) and (
            not quote_within_spread(benchmark[j], max_spread) or benchmark[j].event_at < quote.event_at - BENCHMARK_MAX_SKEW
        ):
            j += 1
        if j < len(benchmark) and benchmark[j].event_at <= quote.event_at + BENCHMARK_MAX_SKEW:
            return quote, benchmark[j]
    return None


def _window_quotes(quotes, benchmark, end, known) -> tuple[Quote, Quote] | None:
    stock = next((q for q in reversed(quotes) if q.event_at < end and q.available_at <= known), None)
    bench = next((q for q in reversed(benchmark) if q.event_at < end and q.available_at <= known), None)
    if (not stock or not bench or not stock.valid or not bench.valid
            or end - min(stock.event_at, bench.event_at) > QUOTE_MAX_AGE
            or abs(stock.event_at - bench.event_at) > BENCHMARK_MAX_SKEW):
        return None
    return stock, bench


def opening_gap(stock: Series, benchmark: Series, *, window: TradingWindow, first_available_at: datetime,
                reference: GapReference, thresholds: DiscoveryThresholds = DEFAULT_THRESHOLDS) -> OpeningGap | None:
    """Use the first sealed window only. Later receipts cannot change the opening evidence."""
    end = window.start + WINDOW
    prior = reference.stock, reference.benchmark
    if (first_available_at < end or not stock.feed or stock.feed != benchmark.feed or stock.halted or benchmark.halted
            or not stock.trade_windows_complete or not stock.price_basis_verified or not benchmark.price_basis_verified
            or any(not quote_within_spread(q, thresholds.max_spread) or not q.event_at <= q.available_at <= first_available_at
                   or q.event_at > window.start for q in prior)
            or abs(prior[0].event_at - prior[1].event_at) > BENCHMARK_MAX_SKEW):
        return None
    quotes, bench = (
        sorted((q for q in stream.quotes if _visible(q, window.start, end, first_available_at)),
               key=lambda q: (q.event_at, q.available_at)) for stream in (stock, benchmark)
    )
    pair = _first_common_quotes(quotes, bench, max_spread=thresholds.max_spread)
    if pair is None:
        return None
    excess = pair[0].mid / prior[0].mid - pair[1].mid / prior[1].mid
    if not isfinite(excess):
        return None
    edges = _window_quotes(quotes, bench, end, first_available_at)
    dollars = _dollars(stock.trades, window.start, end, first_available_at, {})
    preview = "no_signal"
    if edges is None or dollars is None:
        preview = "unavailable"
    elif dollars > 0 and all(quote_within_spread(q, thresholds.max_spread) for q in edges):
        edge_excess = edges[0].mid / prior[0].mid - edges[1].mid / prior[1].mid
        if _same_direction((excess, edge_excess), thresholds.min_excess):
            preview = "pending_second_window"
    return OpeningGap(reference, *pair, preview, excess)


def _same_direction(returns: Sequence[float], floor: float) -> str | None:
    if min(returns) >= floor or isclose(min(returns), floor):
        return "up"
    if max(returns) <= -floor or isclose(max(returns), -floor):
        return "down"
    return None


def merge_discovery(branch: DiscoveryResult, gap: DiscoveryResult) -> DiscoveryResult:
    strength = {"confirmed": 2, "research_lead": 1}
    branch_strength, gap_strength = strength.get(branch.state, 0), strength.get(gap.state, 0)
    if branch_strength and gap_strength and branch.direction != gap.direction:
        return DiscoveryResult("no_signal", "discovery_direction_conflict")
    return gap if gap_strength > branch_strength else branch


def evaluate_discovery(
    stock: Series, benchmark: Series, *, window: TradingWindow, cutoff: datetime,
    available_at: datetime, historical_dollars: Sequence[float | None] = (),
    reference_close: float | None = None,
    earlier_available_at: datetime | None = None,
    anchor_end: datetime | None = None,
    gap: OpeningGap | None = None,
    thresholds: DiscoveryThresholds = DEFAULT_THRESHOLDS,
    verify_benchmark_spread: bool = False,
) -> DiscoveryResult:
    """Evaluate two finished windows. Cutoff is feed time, available_at is wall time.

    The caller supplies the preceding comparable daily volumes in chronological
    order, with None for missing windows. An earlier signal must be evaluated
    against the information available when that earlier signal would have run.
    """
    if cutoff.utcoffset() is None or available_at.utcoffset() is None or cutoff > available_at:
        raise ValueError("ordered, timezone-aware clocks are required")
    earlier_end = cutoff - WINDOW
    if earlier_available_at is None:
        earlier_available_at = available_at - WINDOW
    if earlier_available_at.utcoffset() is None or not earlier_end <= earlier_available_at <= available_at:
        raise ValueError("earlier window requires an ordered, timezone-aware availability clock")
    if window.phase in {Phase.CLOSED, Phase.MAINTENANCE} or not (
        window.start + 2 * WINDOW <= cutoff <= window.end
    ):
        return DiscoveryResult("unavailable", "incomplete_windows")
    if not stock.feed or stock.feed != benchmark.feed:
        return DiscoveryResult("unavailable", "benchmark_feed_mismatch")
    if not stock.price_basis_verified or not benchmark.price_basis_verified:
        return DiscoveryResult("unavailable", "price_basis_unverified")
    if stock.halted or benchmark.halted:
        return DiscoveryResult("unavailable", "halted")
    if not stock.trade_windows_complete:
        return DiscoveryResult("unavailable", "trade_window_coverage_unknown")

    quotes = sorted((q for q in stock.quotes if _visible(q, window.start, cutoff, available_at)),
                    key=lambda q: (q.event_at, q.available_at))
    bench = sorted((q for q in benchmark.quotes if _visible(q, window.start, cutoff, available_at)),
                   key=lambda q: (q.event_at, q.available_at))
    # Fix the anchor before the first completed observation to prevent lookahead.
    anchor_limit = earlier_end if anchor_end is None else min(earlier_end, anchor_end)
    if gap is None:
        anchor = _first_common_quotes(
            [q for q in quotes if q.event_at < anchor_limit and q.available_at <= earlier_available_at],
            [q for q in bench if q.event_at < anchor_limit and q.available_at <= earlier_available_at],
            max_spread=thresholds.max_spread if verify_benchmark_spread else None,
        )
    elif gap.first_window_state != "pending_second_window":
        return DiscoveryResult(gap.first_window_state, "opening_gap_first_window_not_eligible")
    else:
        anchor = gap.reference.stock, gap.reference.benchmark
    if anchor is None:
        return DiscoveryResult("unavailable", "synchronized_phase_baseline_missing")
    returns, amounts, spreads = [], [], []
    trades_seen: dict[str, Trade] = {}
    price = 0.0
    for end, known in ((earlier_end, earlier_available_at), (cutoff, available_at)):
        pair = _window_quotes(quotes, bench, end, known)
        if pair is None:
            return DiscoveryResult("unavailable", "bid_ask_missing_stale_or_unsynchronized")
        price_quote, bench_quote = pair
        if (gap is not None or verify_benchmark_spread) and not quote_within_spread(bench_quote, thresholds.max_spread):
            return DiscoveryResult("unavailable", "benchmark_spread_too_wide")
        amount = _dollars(stock.trades, end - WINDOW, end, known, trades_seen)
        if amount is None:
            return DiscoveryResult("unavailable", "trade_evidence_conflict")
        if amount == 0:
            return DiscoveryResult("no_signal", "one_window_without_trades")
        price = price_quote.mid
        returns.append(price / anchor[0].mid - bench_quote.mid / anchor[1].mid)
        amounts.append(amount)
        spreads.append(price_quote.spread)
    total, spread = sum(amounts), max(spreads)
    if not all(isfinite(x) for x in (*returns, total, spread)):
        return DiscoveryResult("unavailable", "nonfinite_market_measure")
    if total < thresholds.min_dollars or (spread > thresholds.max_spread and not isclose(spread, thresholds.max_spread)):
        return DiscoveryResult("no_signal", "liquidity_gate", dollars=total, spread=spread)
    direction = _same_direction(returns if gap is None else (gap.excess, *returns), thresholds.min_excess)
    if direction is None:
        return DiscoveryResult("no_signal", "two_window_excess_gate", excess=returns[-1], dollars=total, spread=spread)
    history = [value for value in historical_dollars[-20:]
               if value is not None and isfinite(value) and value >= 0]
    baseline = median(history) if len(history) >= MIN_HISTORY else 0
    if baseline > 0:
        multiple = total / baseline
        if not isfinite(multiple):
            return DiscoveryResult("unavailable", "nonfinite_volume_multiple")
        state, reason = (("confirmed", "all_gates_pass") if multiple >= thresholds.volume_multiple
                         else ("no_signal", "relative_volume_gate"))
    else:
        multiple = None
        state, reason = "research_lead", "comparable_volume_history_insufficient"
    close_return = (price / reference_close - 1 if reference_close is not None
                    and isfinite(reference_close) and reference_close > 0 else None)
    if close_return is not None and not isfinite(close_return):
        close_return = None
    phase_anchor = anchor[0] if gap is None else gap.opening_stock
    return DiscoveryResult(state, reason, direction, returns[-1], total, spread, multiple,
                           close_return, price / phase_anchor.mid - 1)
