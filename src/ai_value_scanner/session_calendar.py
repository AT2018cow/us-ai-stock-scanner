"""Venue trading windows. Regular-close publication uses market_calendar."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum

from .market_calendar import (
    NYSE_TZ, is_early_close, is_session_day, latest_completed_session,
    session_close_utc, session_open_utc,
)

EXCHANGE_OVERNIGHT_FIRST_DATE = date(2026, 12, 7)
SESSION_CALENDAR_VERSION = "us_equities_23h_v1"


class _WireString(str, Enum):
    """Use string enum values in paths and JSON on every supported Python."""

    def __str__(self) -> str:
        return self.value

    def __format__(self, spec: str) -> str:
        return format(self.value, spec)


class Venue(_WireString):
    NASDAQ = "nasdaq"
    NYSE_ARCA = "nyse_arca"
    BOATS = "boats"


class Phase(_WireString):
    OVERNIGHT = "overnight"
    PRE_MARKET = "pre_market"
    REGULAR = "regular"
    POST_MARKET = "post_market"
    MAINTENANCE = "maintenance"
    CLOSED = "closed"


@dataclass(frozen=True)
class TradingWindow:
    venue: Venue
    trade_date: date
    phase: Phase
    start: datetime
    end: datetime


@dataclass(frozen=True)
class SessionClock:
    local_date: date
    regular_close_date: date
    window: TradingWindow | None

    @property
    def phase(self) -> Phase:
        return self.window.phase if self.window else Phase.CLOSED


def _utc(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), NYSE_TZ).astimezone(timezone.utc)


def trading_windows(day: date, venue: Venue) -> tuple[TradingWindow, ...]:
    """Return half-open windows for a US trade date.

    BOATS times describe the overnight research window, never historical data
    availability. SIP is a feed, not a venue; inspect each applicable venue.
    """
    venue = Venue(venue)
    if not is_session_day(day):
        return ()
    previous = day - timedelta(days=1)
    if venue == Venue.BOATS:
        return (TradingWindow(venue, day, Phase.OVERNIGHT, _utc(previous, 20), _utc(day, 4)),)

    overnight = ()
    if day >= EXCHANGE_OVERNIGHT_FIRST_DATE:
        start = _utc(previous, 21)
        stop = _utc(day, 3, 55) if venue == Venue.NASDAQ else _utc(day, 4)
        if is_session_day(previous) and not is_early_close(previous):
            overnight = (TradingWindow(venue, day, Phase.MAINTENANCE, _utc(previous, 20), start),)
        overnight += (TradingWindow(venue, day, Phase.OVERNIGHT, start, stop),)
    regular_open = session_open_utc(day)
    regular_close = session_close_utc(day)
    # Arca has an announced shortened late session on Dec 23, 2027
    # while its regular session still runs to the usual close.
    early_late_close = is_early_close(day) or (venue == Venue.NYSE_ARCA and day == date(2027, 12, 23))
    late_close = _utc(day, 17 if early_late_close else 20)
    return (*overnight,
            TradingWindow(venue, day, Phase.PRE_MARKET, _utc(day, 4), regular_open),
            TradingWindow(venue, day, Phase.REGULAR, regular_open, regular_close),
            TradingWindow(venue, day, Phase.POST_MARKET, regular_close, late_close))


def session_clock(stamp: datetime, venue: Venue) -> SessionClock:
    if stamp.utcoffset() is None:
        raise ValueError("session clock requires a timezone-aware timestamp")
    local_day = stamp.astimezone(NYSE_TZ).date()
    stamp = stamp.astimezone(timezone.utc)
    window = next(
        (window for day in (local_day, local_day + timedelta(days=1))
         for window in trading_windows(day, venue) if window.start <= stamp < window.end),
        None,
    )
    return SessionClock(local_day, latest_completed_session(stamp), window)
