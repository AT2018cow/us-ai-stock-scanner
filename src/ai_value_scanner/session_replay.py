"""Recompute price discovery from a frozen, complete Alpaca session sample."""

import hashlib
import json
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from math import isfinite
from pathlib import Path

from .market_calendar import NYSE_TZ
from .session_calendar import Phase, SESSION_CALENDAR_VERSION, Venue, session_clock, trading_windows
from .session_discovery import (
    BENCHMARK_MAX_SKEW, DISCOVERY_VERSION, QUOTE_MAX_AGE, WINDOW, Quote, Series, Trade,
    _first_common_quotes, evaluate_discovery,
)


def _time(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("event timestamp must be a string")
    clock = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if clock.utcoffset() is None:
        raise ValueError("event timestamp requires a timezone")
    return clock.astimezone(timezone.utc)


def _series(
    feed: str, quotes: list[dict], trades: list[dict], delay: timedelta, *, verified: bool,
    receive_clock: dict[datetime, datetime] | None = None,
) -> Series:
    def available_at(event_at: datetime) -> datetime:
        if receive_clock is None:
            return event_at + delay
        index = event_at.replace(minute=event_at.minute // 5 * 5, second=0, microsecond=0)
        receipt = receive_clock[index]
        if receipt < event_at:
            raise ValueError("capture receipt precedes its market event")
        return receipt

    normalized_quotes = []
    for row in quotes:
        timestamp = _time(row["t"])
        normalized_quotes.append(Quote(timestamp, available_at(timestamp), *(
            float(row[k]) for k in ("bp", "ap", "bs", "as")
        )))
    normalized_trades = []
    for row in trades:
        timestamp = _time(row["t"])
        # TRF can reuse an ID within one tape/session. The exact provider
        # timestamp distinguishes prints even within the same microsecond.
        if row.get("i") is None or row.get("x") is None or row.get("z") is None:
            raise ValueError("trade is missing its vendor identity")
        identity = json.dumps([row["x"], row["z"], row["i"], row["t"]], separators=(",", ":"))
        normalized_trades.append(Trade(identity, timestamp, available_at(timestamp), float(row["p"]), float(row["s"])))
    return Series(feed, normalized_quotes, normalized_trades,
                  trade_windows_complete=True, price_basis_verified=verified)


def capture_receipts(archive: dict, *, start: datetime, cutoff: datetime, symbols: set[str]) -> dict:
    checked_at = _time(archive["checked_at_utc"])
    receipts = {}
    for index, item in enumerate(archive["history"].get("capture_slices") or ()):
        slot = _time(item["start"])
        if slot != start + index * WINDOW or set(item.get("received_by_symbol", {})) != symbols:
            raise ValueError("capture clock requires complete, ordered per-symbol receipts")
        times = {symbol: _time(stamp) for symbol, stamp in item["received_by_symbol"].items()}
        if any(stamp < slot + WINDOW or stamp > checked_at for stamp in times.values()):
            raise ValueError("capture receipt is outside its recorded availability bounds")
        receipts[slot] = times
    if len(receipts) < 2 or start + len(receipts) * WINDOW != cutoff:
        raise ValueError("capture clock requires an observed full phase prefix")
    return receipts


def comparable_dates(window, cutoff: datetime) -> list[str]:
    days = []
    clock = cutoff.astimezone(NYSE_TZ)
    offset = clock.date() - window.trade_date
    for age in range(1, 47):
        day = window.trade_date - timedelta(days=age)
        comparable_end = datetime.combine(day + offset, clock.time(), NYSE_TZ)
        if any(part.phase == window.phase and part.start + 2 * WINDOW <= comparable_end <= part.end
               for part in trading_windows(day, window.venue)):
            days.append(day.isoformat())
        if len(days) == 20:
            break
    return days


def replay_discovery(
    evidence_path: Path, *, delay_seconds: int,
    price_basis_path: Path | None = None,
    input_basis: dict | None = None,
    volume_history: dict | None = None,
    capture_clock: bool = False,
    scoped_security_ids: dict[str, str] | None = None,
) -> dict:
    """Research replay. Historical data availability uses a declared delay model.

    Optional price-basis JSON binds the trade date to per-symbol split evidence
    and a regular-close reference already expressed in the current share basis.
    """
    from .session_capture import load_market_archive
    return _replay_loaded_discovery(
        *load_market_archive(evidence_path), delay_seconds=delay_seconds, price_basis_path=price_basis_path,
        input_basis=input_basis, volume_history=volume_history, capture_clock=capture_clock,
        scoped_security_ids=scoped_security_ids,
    )[0]


def _replay_loaded_discovery(
    raw: bytes, archive: dict, *, delay_seconds: int,
    price_basis_path: Path | None = None, input_basis: dict | None = None,
    volume_history: dict | None = None, capture_clock: bool = False,
    scoped_security_ids: dict[str, str] | None = None,
) -> tuple[dict, dict[str, Series]]:
    """Share normalized events with lifecycle evaluation of the same verified read."""
    if delay_seconds < 0:
        raise ValueError("delay cannot be negative")
    history = archive["history"]
    feed = history["feed"]
    if feed not in {"sip", "boats"}:
        raise ValueError("unsupported replay feed")
    start, cutoff = _time(history["start"]), _time(history["end"])
    window = session_clock(start, Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA).window
    if (window is None or window.phase == Phase.MAINTENANCE or window.start != start
            or not start + timedelta(minutes=10) <= cutoff <= window.end):
        raise ValueError("archive must cover the phase start through at least two windows")
    checked_at = _time(archive["checked_at_utc"])
    if checked_at < cutoff:
        raise ValueError("archive requested before the input interval ended")
    quotes, trades = archive["quotes"], archive["trades"]
    if not isinstance(quotes, dict) or not isinstance(trades, dict) or set(quotes) != set(trades):
        raise ValueError("quote and trade archive universes differ")
    if "QQQ" not in quotes:
        raise ValueError("missing QQQ benchmark in archive")
    anchor_end = None
    if history.get("sampling_mode") == "fixed_clock_anchor_and_tail":
        anchor_end = _time(history["anchor_end"])
        tail_start = _time(history["tail_start"])
        if capture_clock or not start < anchor_end <= tail_start == cutoff - 2 * WINDOW:
            raise ValueError("anchor-and-tail archive does not prove a fixed-clock decision")
        for rows in (*quotes.values(), *trades.values()):
            if any(not (start <= _time(row["t"]) < anchor_end or tail_start <= _time(row["t"]) < cutoff)
                   for row in rows):
                raise ValueError("market event was outside the captured anchor or tail")

    if price_basis_path is not None and input_basis is not None:
        raise ValueError("use one source of share basis evidence")
    evidence, basis_hash = input_basis, None
    if price_basis_path is not None:
        basis_raw = price_basis_path.read_bytes()
        evidence = json.loads(basis_raw)
        basis_hash = hashlib.sha256(basis_raw).hexdigest()
    basis = {}
    if evidence is not None:
        if evidence["trade_date"] != window.trade_date.isoformat():
            raise ValueError("price basis trade date does not match")
        basis = evidence["symbols"]
    delay = timedelta(seconds=delay_seconds)
    receipts, earlier = {}, None
    available = cutoff + delay
    if capture_clock:
        receipts = capture_receipts(archive, start=start, cutoff=cutoff, symbols=set(quotes))
        available = max(stamp for times in receipts.values() for stamp in times.values())
        earlier = max(stamp for slot, times in receipts.items() if slot < cutoff - WINDOW for stamp in times.values())
    comparison_month = volume_history or {}
    if comparison_month and (
        comparison_month.get("feed") != feed or comparison_month.get("phase") != window.phase
        or not comparison_month.get("source")
        or _time(comparison_month["available_at_utc"]) > available
        or (capture_clock and (comparison_month.get("modeled_delay") is not None
                              or comparison_month.get("clock_basis") == "modeled_history"))
    ):
        raise ValueError("comparable volume history was unavailable or uses a different feed or phase")
    if comparison_month.get("scope_plan_sha256") and (
        capture_clock or comparison_month["scope_plan_sha256"] != history.get("scope_plan_sha256")
        or not scoped_security_ids
    ):
        raise ValueError("historical volume evidence requires its matching scope and security identities")
    cutoff_local = cutoff.astimezone(NYSE_TZ)
    phase_dates = comparable_dates(window, cutoff)
    if comparison_month and comparison_month.get("clock_et") != cutoff_local.time().isoformat():
        raise ValueError("comparable volume history uses a different clock")
    series = {}
    for symbol in sorted(quotes):
        record = basis.get(symbol, {})
        verified_at = record.get("verified_at_utc")
        verified = record.get("source") and verified_at is not None and _time(verified_at) <= available
        series[symbol] = _series(
            feed, quotes[symbol], trades[symbol], delay, verified=bool(verified),
            receive_clock={slot: times[symbol] for slot, times in receipts.items()} if capture_clock else None,
        )

    def market_quote(stock: Series) -> Quote | None:
        latest = max(
            (q for q in stock.quotes if max(start, cutoff - QUOTE_MAX_AGE) <= q.event_at < cutoff
             and q.event_at <= q.available_at <= available),
            key=lambda q: q.event_at,
            default=None,
        )
        return latest if latest and latest.valid and stock.price_basis_verified and not stock.halted else None

    def current(quote: Quote | None) -> dict | None:
        return {"price": quote.mid, "event_at_utc": quote.event_at.isoformat()} if quote else None

    benchmark = market_quote(series["QQQ"])
    anchor_limit = min(cutoff - WINDOW, anchor_end) if anchor_end else cutoff - WINDOW
    anchor_deadline = earlier if earlier is not None else available - WINDOW

    def before_anchor(stock):
        return sorted((q for q in stock.quotes if start <= q.event_at < anchor_limit
                       and q.event_at <= q.available_at <= anchor_deadline),
                      key=lambda q: (q.event_at, q.available_at))

    benchmark_anchor = before_anchor(series["QQQ"])
    rows = []
    market_identities = history.get("security_ids") or scoped_security_ids or {}
    bound_history = history.get("universe_sha256") or comparison_month.get("scope_plan_sha256")
    historical_identities = comparison_month.get("security_ids", {})
    for symbol, stock in series.items():
        if symbol == "QQQ":
            continue
        result = evaluate_discovery(stock, series["QQQ"], window=window,
                                    cutoff=cutoff, available_at=available, earlier_available_at=earlier,
                                    anchor_end=anchor_end,
                                    historical_dollars=[
                                        comparison_month.get("symbols", {}).get(symbol, {}).get(day)
                                        if (not bound_history or market_identities.get(symbol)
                                            and market_identities[symbol] == historical_identities.get(symbol, {}).get(day))
                                        else None
                                        for day in reversed(phase_dates)
                                    ],
                                    reference_close=basis.get(symbol, {}).get("reference_close"))
        quote = market_quote(stock)
        synchronized = benchmark and quote and abs(quote.event_at - benchmark.event_at) <= BENCHMARK_MAX_SKEW
        price_return = None
        if synchronized:
            anchor = _first_common_quotes(before_anchor(stock), benchmark_anchor)
            if anchor:
                change = quote.mid / anchor[0].mid - 1
                price_return = change if isfinite(change) else None
        rows.append({"symbol": symbol, **asdict(result), "current_quote": current(quote) if synchronized else None,
                     "price_only_phase_return": price_return if synchronized else None})
    order = {"confirmed": 0, "research_lead": 1, "no_signal": 2, "unavailable": 3}
    rows.sort(key=lambda row: (order[row["state"]], -abs(row["excess"] or 0), -(row["dollars"] or 0),
                               row["spread"] if row["spread"] is not None else float("inf"), row["symbol"]))
    return {
        "mode": "recorded_capture" if capture_clock else "historical_research",
        "sampling_mode": "fixed_clock_anchor_and_tail" if anchor_end else "continuous_phase_prefix",
        "policy_version": DISCOVERY_VERSION,
        "calendar_version": SESSION_CALENDAR_VERSION,
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "frozen_universe_sha256": history.get("universe_sha256"),
        **({"scope_plan_sha256": history["scope_plan_sha256"]} if "scope_plan_sha256" in history else {}),
        "price_basis_sha256": basis_hash,
        "feed": feed,
        "trade_date": window.trade_date.isoformat(),
        "phase": window.phase,
        "regular_close_date": session_clock(cutoff, window.venue).regular_close_date.isoformat(),
        "cutoff_utc": cutoff.isoformat(),
        "available_at_utc": available.isoformat(),
        "simulated_available_at_utc": None if capture_clock else available.isoformat(),
        "modeled_delay_seconds": None if capture_clock else delay_seconds,
        "observed_delay_seconds": (available - cutoff).total_seconds() if capture_clock else None,
        "benchmark_quote": current(benchmark),
        "rows": rows,
    }, series
