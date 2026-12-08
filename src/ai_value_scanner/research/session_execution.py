"""Settle session research positions at observed bid/ask prices and depth."""

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction
from math import floor, isfinite
import re

from ..market_calendar import is_session_day, session_close_utc
from ..session_replay import _time

WAIT = timedelta(minutes=5)
SHARE_DEPTH_FROM = date(2025, 11, 3)


@dataclass(frozen=True)
class ExecutionWindow:
    start: datetime
    end: datetime
    feed: str

    def to_dict(self) -> dict:
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "feed": self.feed}


@dataclass(frozen=True)
class CashMergerEntitlement:
    event_id: str
    effective_date: date
    effective_at: datetime | None
    eligible_shares: int
    gross_usd_per_share: Fraction
    dividends_usd: float


@dataclass(frozen=True)
class PositionOutcome:
    status: str
    dollars_planned: float
    dollars_invested: float | None = None
    shares: int = 0
    entry_price: float | None = None
    exit_price: float | None = None
    pnl: float | None = None
    entry_at: str | None = None
    exit_at: str | None = None
    entry_venue: str | None = None
    exit_venue: str | None = None
    exit_shares: int | None = None
    cash_dividends: float | None = None
    cash_termination: dict | None = None

    def to_dict(self) -> dict:
        values = asdict(self)
        # Legacy frozen studies bind the original output bytes.
        return {k: v for k, v in values.items()
                if k not in {"exit_shares", "cash_dividends", "cash_termination"} or v is not None}


def execution_windows(
    trade_date: date, report_available: datetime, *, entry_feed: str, latency_minutes: int,
) -> tuple[ExecutionWindow, ExecutionWindow]:
    if report_available.utcoffset() is None or latency_minutes < 0:
        raise ValueError("execution requires an aware publication clock and nonnegative latency")
    start = report_available + timedelta(minutes=latency_minutes)
    entry = ExecutionWindow(start, start + WAIT, entry_feed)
    day = trade_date
    while not is_session_day(day) or session_close_utc(day) - WAIT < entry.end:
        day += timedelta(days=1)
    close = session_close_utc(day)
    return entry, ExecutionWindow(close - WAIT, close, "sip")


def _number(value: object) -> float | None:
    if not isinstance(value, (float, int)) or isinstance(value, bool):
        return None
    value = float(value)
    return value if isfinite(value) and value > 0 else None


def _executable_quote(
    coverage: dict | None, window: ExecutionWindow, *, side: str, reference_lot: int | None,
    exact_order: bool = False,
) -> tuple[str, tuple | None]:
    required = window.to_dict()
    if coverage is None or coverage.get("complete") is not True or any(coverage.get(k) != v for k, v in required.items()):
        return "unavailable", None
    if window.start.date() < SHARE_DEPTH_FROM and (type(reference_lot) is not int or reference_lot < 1):
        return "unknown_quote_size_unit", None
    factor = reference_lot if window.start.date() < SHARE_DEPTH_FROM else 1
    def normalized_key(value):
        text = value["t"]
        stamp = _time(text)
        fraction = re.search(r"\.(\d+)", text)
        ns = (fraction.group(1)[:9].ljust(9, "0") if fraction else "000000000")
        return stamp.replace(microsecond=0), ns

    for row in sorted(coverage["quotes"], key=normalized_key if exact_order else lambda value: value["t"]):
        stamp = _time(row["t"])
        if not window.start <= stamp < window.end:
            continue
        bid, ask, bid_size, ask_size = (_number(row.get(key)) for key in ("bp", "ap", "bs", "as"))
        if None in (bid, ask, bid_size, ask_size) or ask < bid:
            continue
        price, depth, venue = ((ask, ask_size, row.get("ax")) if side == "buy"
                               else (bid, bid_size, row.get("bx")))
        shares = floor(depth * factor)
        if shares > 0 and isinstance(venue, str) and venue:
            return "valid", (price, shares, row["t"], venue)
    return "no_quote", None


def settle_position(
    entry: ExecutionWindow, exit: ExecutionWindow, record: dict | None, *, budget: float,
    slippage_bps: float, fee_bps: float, adjust_holding=None, quote_cache: dict | None = None,
) -> PositionOutcome:
    if not isfinite(budget) or budget <= 0:
        raise ValueError("execution budget must be positive")
    if any(not isfinite(value) or not 0 <= value < 10_000 for value in (slippage_bps, fee_bps)):
        raise ValueError("invalid execution cost")
    record = record or {}
    lot = record.get("round_lot_shares")

    def find(name, interval, side):
        coverage = record.get(name)
        exact_order = adjust_holding is not None
        key = (id(coverage), interval, side, lot, exact_order)
        if quote_cache is not None and key in quote_cache:
            return quote_cache[key]
        value = _executable_quote(coverage, interval, side=side, reference_lot=lot, exact_order=exact_order)
        if quote_cache is not None:
            quote_cache[key] = value
        return value

    status, buy = find("entry", entry, "buy")
    if status == "no_quote":
        return PositionOutcome("unfilled", budget, 0.0, pnl=0.0)
    if buy is None:
        return PositionOutcome(f"entry_{status}", budget)
    ask, depth, entry_at, entry_venue = buy
    slip, fee = slippage_bps / 10_000, fee_bps / 10_000
    entry_price = ask * (1 + slip)
    unit_cost = entry_price * (1 + fee)
    shares = min(depth, floor(budget / unit_cost))
    if shares == 0:
        return PositionOutcome("unfilled", budget, 0.0, pnl=0.0)
    invested = shares * unit_cost
    entered = dict(shares=shares, entry_price=entry_price, entry_at=entry_at, entry_venue=entry_venue)
    sold_shares, dividend, adjusted = shares, 0.0, {}
    if adjust_holding is not None:
        values = adjust_holding(shares)
        if values is None:
            return PositionOutcome("holding_adjustment_unavailable", budget, invested, **entered)
        if isinstance(values, CashMergerEntitlement):
            # An extinguished position produces a receivable. It does not
            # consume sell-side quote depth or incur exchange exit costs.
            try:
                gross = float(values.eligible_shares * values.gross_usd_per_share)
            except OverflowError:
                return PositionOutcome("holding_adjustment_unavailable", budget, invested, **entered)
            pnl = gross + values.dividends_usd - invested
            if gross <= 0 or not isfinite(pnl):
                return PositionOutcome("holding_adjustment_unavailable", budget, invested, **entered)
            cash = {"event_id": values.event_id, "effective_date": values.effective_date.isoformat(),
                    "eligible_shares": values.eligible_shares, "gross_usd_per_share": float(values.gross_usd_per_share),
                    "gross_receivable_usd": gross, "entry_partial": shares < floor(budget / unit_cost)}
            if values.effective_at is not None:
                cash["effective_at_utc"] = values.effective_at.isoformat()
            return PositionOutcome("cash_merger_settled", budget, invested, **entered, exit_shares=0,
                                   cash_dividends=values.dividends_usd, cash_termination=cash, pnl=pnl)
        sold_shares, dividend = values
        adjusted = dict(exit_shares=sold_shares, cash_dividends=dividend)
    elif record.get("corporate_action_status") != "none_in_holding_window":
        return PositionOutcome("holding_adjustment_unavailable", budget, invested, **entered)
    status, sell = find("exit", exit, "sell")
    if sell is None:
        return PositionOutcome(f"exit_{status}", budget, invested, **entered, **adjusted)
    bid, exit_depth, exit_at, exit_venue = sell
    exit_price = bid * (1 - slip)
    if exit_depth < sold_shares:
        return PositionOutcome("exit_partial_unknown_remainder", budget, invested, **entered,
                               exit_at=exit_at, exit_venue=exit_venue, exit_price=exit_price, **adjusted)
    pnl = sold_shares * exit_price * (1 - fee) + dividend - invested
    return PositionOutcome("filled" if shares == floor(budget / unit_cost) else "entry_partial",
                           budget, invested, **entered,
                           exit_at=exit_at, exit_venue=exit_venue, exit_price=exit_price, pnl=pnl, **adjusted)


def settle_short_quote_scenario(
    entry: ExecutionWindow, exit: ExecutionWindow, record: dict | None, *, budget: float,
    slippage_bps: float, fee_bps: float, quote_cache: dict | None = None,
) -> PositionOutcome:
    """Paper short price path only. Does not claim borrow, position capacity or fills."""
    if not isfinite(budget) or budget <= 0 or any(
        not isfinite(cost) or not 0 <= cost < 10_000 for cost in (slippage_bps, fee_bps)
    ):
        raise ValueError("invalid short scenario budget or transaction cost")
    record = record or {}
    lot = record.get("round_lot_shares")

    def find(name, window, side):
        coverage = record.get(name)
        key = (id(coverage), window, side, lot, True)
        if quote_cache is not None and key in quote_cache:
            return quote_cache[key]
        result = _executable_quote(coverage, window, side=side, reference_lot=lot, exact_order=True)
        if quote_cache is not None:
            quote_cache[key] = result
        return result

    status, offered = find("entry", entry, "sell")
    if status == "no_quote":
        return PositionOutcome("unfilled", budget, 0.0, pnl=0.0)
    if offered is None:
        return PositionOutcome(f"entry_{status}", budget)
    bid, depth, entered_at, venue = offered
    slip, fee = slippage_bps / 10_000, fee_bps / 10_000
    entry_price = bid * (1 - slip)
    planned_shares = floor(budget / entry_price)
    shares = min(depth, planned_shares)
    if not shares:
        return PositionOutcome("unfilled", budget, 0.0, pnl=0.0)
    notional = shares * entry_price
    entered = dict(shares=shares, entry_price=entry_price, entry_at=entered_at, entry_venue=venue)
    if record.get("corporate_action_status") != "none_in_holding_window":
        return PositionOutcome("holding_adjustment_unavailable", budget, notional, **entered)
    status, covered = find("exit", exit, "buy")
    if covered is None:
        return PositionOutcome(f"exit_{status}", budget, notional, **entered)
    ask, exit_depth, exit_at, exit_venue = covered
    exit_price = ask * (1 + slip)
    exited = dict(exit_at=exit_at, exit_venue=exit_venue, exit_price=exit_price)
    if exit_depth < shares:
        return PositionOutcome("exit_partial_unknown_remainder", budget, notional, **entered, **exited)
    pnl = notional * (1 - fee) - shares * exit_price * (1 + fee)
    return PositionOutcome("filled" if shares == planned_shares else "entry_partial", budget, notional,
                           pnl=pnl, **entered, **exited)
