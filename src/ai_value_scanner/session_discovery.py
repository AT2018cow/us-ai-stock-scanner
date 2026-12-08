"""Point-in-time price and liquidity gates for new session research leads."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isclose, isfinite
from statistics import median
from typing import Sequence

from .session_calendar import Phase, TradingWindow

DISCOVERY_VERSION = "session_discovery_v1"
WINDOW = timedelta(minutes=5)
QUOTE_MAX_AGE = timedelta(seconds=180)
BENCHMARK_MAX_SKEW = timedelta(seconds=120)
MIN_DOLLARS = 50_000
MAX_SPREAD = 0.005
MIN_EXCESS = 0.01
MIN_HISTORY = 10
VOLUME_MULTIPLE = 2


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


def _first_common_quotes(
    quotes: list[Quote], benchmark: list[Quote],
) -> tuple[Quote, Quote] | None:
    """Pick the earliest observable synchronized starting pair."""
    j = 0
    for quote in quotes:
        if not quote.valid:
            continue
        while j < len(benchmark) and (
            not benchmark[j].valid or benchmark[j].event_at < quote.event_at - BENCHMARK_MAX_SKEW
        ):
            j += 1
        if j < len(benchmark) and benchmark[j].event_at <= quote.event_at + BENCHMARK_MAX_SKEW:
            return quote, benchmark[j]
    return None


def evaluate_discovery(
    stock: Series, benchmark: Series, *, window: TradingWindow, cutoff: datetime,
    available_at: datetime, historical_dollars: Sequence[float | None] = (),
    reference_close: float | None = None,
    earlier_available_at: datetime | None = None,
    anchor_end: datetime | None = None,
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
    anchor = _first_common_quotes(
        [q for q in quotes if q.event_at < anchor_limit and q.available_at <= earlier_available_at],
        [q for q in bench if q.event_at < anchor_limit and q.available_at <= earlier_available_at],
    )
    if anchor is None:
        return DiscoveryResult("unavailable", "synchronized_phase_baseline_missing")
    returns, amounts, spreads = [], [], []
    trades_seen: dict[str, Trade] = {}
    price = 0.0
    for end, known in ((earlier_end, earlier_available_at), (cutoff, available_at)):
        price_quote = next((q for q in reversed(quotes) if q.event_at < end and q.available_at <= known), None)
        bench_quote = next((q for q in reversed(bench) if q.event_at < end and q.available_at <= known), None)
        if (not price_quote or not bench_quote or not price_quote.valid or not bench_quote.valid
                or end - min(price_quote.event_at, bench_quote.event_at) > QUOTE_MAX_AGE
                or abs(price_quote.event_at - bench_quote.event_at) > BENCHMARK_MAX_SKEW):
            return DiscoveryResult("unavailable", "bid_ask_missing_stale_or_unsynchronized")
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
    if total < MIN_DOLLARS or (spread > MAX_SPREAD and not isclose(spread, MAX_SPREAD)):
        return DiscoveryResult("no_signal", "liquidity_gate", dollars=total, spread=spread)
    if min(returns) >= MIN_EXCESS or isclose(min(returns), MIN_EXCESS):
        direction = "up"
    elif max(returns) <= -MIN_EXCESS or isclose(max(returns), -MIN_EXCESS):
        direction = "down"
    else:
        return DiscoveryResult("no_signal", "two_window_excess_gate", excess=returns[-1], dollars=total, spread=spread)
    history = [value for value in historical_dollars[-20:]
               if value is not None and isfinite(value) and value >= 0]
    baseline = median(history) if len(history) >= MIN_HISTORY else 0
    if baseline > 0:
        multiple = total / baseline
        if not isfinite(multiple):
            return DiscoveryResult("unavailable", "nonfinite_volume_multiple")
        state, reason = (("confirmed", "all_gates_pass") if multiple >= VOLUME_MULTIPLE
                         else ("no_signal", "relative_volume_gate"))
    else:
        multiple = None
        state, reason = "research_lead", "comparable_volume_history_insufficient"
    close_return = (price / reference_close - 1 if reference_close is not None
                    and isfinite(reference_close) and reference_close > 0 else None)
    if close_return is not None and not isfinite(close_return):
        close_return = None
    return DiscoveryResult(state, reason, direction, returns[-1], total, spread, multiple,
                           close_return, price / anchor[0].mid - 1)
