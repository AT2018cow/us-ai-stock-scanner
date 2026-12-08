"""Archived trigger history belongs to its original phase, not the next ranking."""

import hashlib
import json
import re
from datetime import date, datetime

from .decision.discovery import TICKER_PATTERN
from .session_calendar import Phase, Venue, trading_windows
from .session_replay import _time

HANDOFF_VERSION = "session_phase_handoff_v1"
PHASE_ORDER = (Phase.OVERNIGHT, Phase.PRE_MARKET, Phase.REGULAR, Phase.POST_MARKET)
_STATES = ("research_lead", "confirmed", "no_signal", "unavailable")
_CHANGES = ("first_seen", "returned", "confirmed", "weakened", "reversed", "withdrawn", "evidence_lost")
_IDENTITIES = ("manifest_sha256", "publication_receipt_sha256", "trigger_history_sha256")


def earlier_phases(phase: str) -> tuple[Phase, ...]:
    return PHASE_ORDER[:PHASE_ORDER.index(phase)] if phase in PHASE_ORDER else ()


def _sha(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def handoff_sha256(handoff: dict) -> str:
    raw = json.dumps(handoff, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def compatible_security_ids(history: dict, securities: dict) -> dict[str, str]:
    """The current capture scope and point-in-time listed universe must agree."""
    return {symbol: identifier for symbol, identifier in history.get("security_ids", {}).items()
            if isinstance(identifier, str) and identifier and securities.get(symbol, {}).get("security_id") == identifier}


def prior_phase_start(feed: str, phase: str, trade_date: str, cutoff: datetime) -> datetime:
    venue = Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA
    for window in trading_windows(date.fromisoformat(trade_date), venue):
        if window.phase == phase and window.start < cutoff <= window.end:
            return window.start
    raise ValueError("prior phase cutoff does not match its session calendar")


def _check_events(events: list, *, start: datetime, cutoff: datetime, verified: datetime) -> None:
    last_by_symbol = {}
    for item in events:
        event_time = _check_event(item, start=start, cutoff=cutoff, verified=verified)
        symbol = item["symbol"]
        if event_time <= last_by_symbol.get(symbol, start):
            raise ValueError("prior phase trigger events are not in chronological order")
        last_by_symbol[symbol] = event_time


def _check_event(item: dict, *, start: datetime, cutoff: datetime, verified: datetime) -> datetime:
    if (not isinstance(item, dict) or not isinstance(item.get("symbol"), str)
            or not TICKER_PATTERN.fullmatch(item["symbol"]) or item.get("state") not in _STATES
            or item.get("change") not in _CHANGES or not isinstance(item.get("reason"), str)
            or item.get("direction") not in ("up", "down", None)):
        raise ValueError("invalid prior phase trigger event")
    event_time = _time(item.get("cutoff_utc"))
    if not (start < event_time <= cutoff and event_time <= _time(item.get("available_at_utc")) <= verified):
        raise ValueError("prior phase event lies after its cutoff or verified publication")
    return event_time


def bind_prior_events(lifecycle: dict, security_ids: dict[str, str], *, start: datetime,
                      cutoff: datetime, verified: datetime) -> tuple:
    if not isinstance(lifecycle, dict):
        raise ValueError("malformed prior phase lifecycle")
    if lifecycle.get("status") != "ready":
        return "unverified_history", [], 0
    if not isinstance(lifecycle.get("transitions"), list):
        raise ValueError("malformed prior phase transitions")
    _check_events(lifecycle["transitions"], start=start, cutoff=cutoff, verified=verified)
    accepted, excluded = [], set()
    for item in lifecycle["transitions"]:
        identity = item.get("security_id")
        if not identity or identity != security_ids.get(item["symbol"]):
            excluded.add(item["symbol"])
            continue
        accepted.append({key: item.get(key) for key in ("symbol", "security_id", "change", "state", "direction",
                                                        "reason", "cutoff_utc", "available_at_utc")})
    return "ready", accepted, len(excluded)


def validate_phase_handoff(handoff, market: dict, security_ids: dict[str, str]) -> None:
    """Revalidate the frozen selection inputs, without depending on previous report files."""
    if (not isinstance(handoff, dict) or handoff.get("contract") != HANDOFF_VERSION
            or market["mode"] != "recorded_capture" or handoff.get("feed") != market["feed"]
            or handoff.get("trade_date") != market["trade_date"] or handoff.get("phase") != market["phase"]
            or handoff.get("available_at_utc") != market["available_at_utc"]
            or not isinstance(handoff.get("reports"), list)
            or type(handoff.get("invalid_receipts")) is not int or handoff["invalid_receipts"] < 0):
        raise ValueError("phase handoff differs from its captured window")
    eligible = earlier_phases(market["phase"])
    seen = set()
    for phase in handoff["reports"]:
        if (not isinstance(phase, dict) or phase.get("phase") not in eligible or phase["phase"] in seen
                or any(not _sha(phase.get(name)) for name in _IDENTITIES)
                or not isinstance(phase.get("transitions"), list)
                or phase.get("history_status") not in ("ready", "unverified_history")
                or (phase["history_status"] != "ready" and phase["transitions"])
                or type(phase.get("excluded_symbols")) is not int or phase["excluded_symbols"] < 0):
            raise ValueError("invalid prior phase evidence binding")
        seen.add(phase["phase"])
        cutoff = _time(phase.get("cutoff_utc"))
        verified = _time(phase.get("verified_readable_at_utc"))
        if not (cutoff < _time(market["cutoff_utc"]) and cutoff <= verified <= _time(market["available_at_utc"])):
            raise ValueError("prior phase handoff was not yet available at the current cutoff")
        start = prior_phase_start(market["feed"], phase["phase"], market["trade_date"], cutoff)
        _check_events(phase["transitions"], start=start, cutoff=cutoff, verified=verified)
        for item in phase["transitions"]:
            if not item.get("security_id") or item["security_id"] != security_ids.get(item["symbol"]):
                raise ValueError("prior phase trigger does not belong to the current security")
