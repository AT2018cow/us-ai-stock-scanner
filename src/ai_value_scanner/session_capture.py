"""Capture and combine immutable five-minute session quote/trade batches."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from .alpaca_session_data import ParallelSessionHistory, historical_events
from .market_calendar import NYSE_TZ
from .session_calendar import Phase, Venue, session_clock
from .session_discovery import WINDOW, _dollars
from .session_replay import _series, _time
from .session_universe import UNIVERSE_VERSION, session_eligible_symbols

SLICE_VERSION = "session_market_slice_v1"
INDEX_VERSION = "session_market_shard_index_v1"
MAX_MARKET_BATCH_SIZE = 100


def market_batch_size(feed: str, override: int | None = None) -> int:
    """Transport-only size; feed, scope, windows and immutable shards are unchanged."""
    value = (100 if feed == "sip" else 25) if override is None else override
    if type(value) is not int or not 1 <= value <= MAX_MARKET_BATCH_SIZE:
        raise ValueError(f"market batch size must be between 1 and {MAX_MARKET_BATCH_SIZE}")
    return value


def capture_shard_symbols(universe_raw: bytes, *, end: datetime, feed: str, number: int, count: int) -> list[str]:
    """Choose a stable, disjoint subset of the eligible capture universe."""
    if not 1 <= number <= count:
        raise ValueError("shard must be between 1 and its shard count")
    universe = json.loads(universe_raw)
    clock = session_clock(end - WINDOW, Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA)
    active = sorted(session_eligible_symbols(universe["symbols"], clock.phase))
    return (["QQQ"] if number == 1 else []) + active[number-1::count]


def build_market_slice(client, universe_raw: bytes, *, end: datetime, feed: str, symbols: list[str],
                       batch_size: int | None = None, history_reader: ParallelSessionHistory | None = None) -> dict:
    if end.utcoffset() is None or feed not in {"sip", "boats"}:
        raise ValueError("end and explicit SIP or BOATS feed required")
    batch_size = market_batch_size(feed, batch_size)
    start = end - WINDOW
    clock = session_clock(start, Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA)
    if (clock.window is None or clock.phase == Phase.MAINTENANCE or end > clock.window.end
            or (start - clock.window.start) % WINDOW):
        raise ValueError("capture requires a complete five-minute interval aligned to an open phase")
    universe = json.loads(universe_raw)
    if universe.get("contract") != UNIVERSE_VERSION or _time(universe["available_at_utc"]) > start:
        raise ValueError("the securities universe was not published before this capture interval")
    if not symbols or any(s != "QQQ" and s not in universe["symbols"] for s in symbols):
        raise ValueError("capture symbols must belong to the frozen market pool")
    requested = datetime.now(timezone.utc)
    if requested < end:
        raise ValueError("capture interval has not ended")
    events = history_reader.read(symbols, feed=feed, start=start, end=end, chunk_size=batch_size) if history_reader else {
        kind: historical_events(client, symbols, kind=kind, feed=feed, start=start, end=end, chunk_size=batch_size)
        for kind in ("quotes", "trades")
    }
    return {
        "version": SLICE_VERSION, "feed": feed, "trade_date": clock.window.trade_date.isoformat(),
        "phase": clock.phase, "start": start.isoformat(), "end": end.isoformat(),
        "market_batch_size": batch_size,
        "capture_workers": history_reader.workers if history_reader else 1,
        "universe_sha256": hashlib.sha256(universe_raw).hexdigest(),
        "security_ids": {s: universe["symbols"][s]["security_id"] for s in symbols if s != "QQQ"},
        "requested_at_utc": requested.isoformat(), "received_at_utc": datetime.now(timezone.utc).isoformat(),
        **events,
    }


@dataclass(frozen=True)
class VerifiedMarketSlice:
    """Parsed once from a specific file; can omit rows when sealing an index."""

    name: str
    sha256: str
    identity: tuple[str, str, str, str]
    start: datetime
    end: datetime
    request: datetime
    receipt: datetime
    security_ids: dict[str, str]
    quotes: dict
    trades: dict
    quote_rows: int
    trade_rows: int
    quotes_symbols: int
    trades_symbols: int
    both_symbols: int


def read_market_slice(path: Path, *, expected_sha256: str | None = None, retain_events: bool = True,
                      events_from: datetime | None = None) -> VerifiedMarketSlice:
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and expected_sha256 != digest:
        raise ValueError(f"indexed session shard checksum mismatch: {path.name}")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or payload.get("version") != SLICE_VERSION:
        raise ValueError("invalid session capture slice")
    fields = tuple(payload[k] for k in ("feed", "trade_date", "phase", "universe_sha256"))
    a, b, request, receipt = (_time(payload[k]) for k in ("start", "end", "requested_at_utc", "received_at_utc"))
    if b - a != WINDOW or not b <= request <= receipt:
        raise ValueError("invalid slice chronology")
    quotes, trades = payload["quotes"], payload["trades"]
    if not isinstance(quotes, dict) or not isinstance(trades, dict) or quotes.keys() != trades.keys():
        raise ValueError("mismatched symbol coverage for an interval")
    for group in (quotes, trades):
        for events in group.values():
            if not isinstance(events, list) or any(not a <= _time(row["t"]) < b for row in events):
                raise ValueError("event is outside its frozen capture interval")
    identities = payload["security_ids"]
    if (not isinstance(identities, dict) or set(identities) != (set(quotes) - {"QQQ"})
            or any(not isinstance(identifier, str) or not identifier for identifier in identities.values())):
        raise ValueError("unbound security in capture interval")
    counts = (sum(map(len, quotes.values())), sum(map(len, trades.values())),
              sum(map(bool, quotes.values())), sum(map(bool, trades.values())),
              sum(bool(quotes[s] and trades[s]) for s in quotes))
    if not retain_events or (events_from is not None and b <= events_from):
        quotes, trades = {s: [] for s in quotes}, {s: [] for s in trades}
    return VerifiedMarketSlice(path.name, digest, fields, a, b, request, receipt, identities, quotes, trades, *counts)


def assemble_verified_slices(slices: Iterable[VerifiedMarketSlice], *, indexed: bool) -> dict:
    """Compose only identity-checked shards, keeping empty vs missing coverage distinct."""
    header = None
    intervals, refs = {}, []
    for item in slices:
        if header is None:
            header = item.identity
            feed, trade_date, phase, identity = header
        elif item.identity != header:
            raise ValueError("cannot mix feeds, phases or securities universes")
        a = item.start
        refs.append((a, item.sha256, item.name))
        parts = intervals.setdefault(a, {"quotes": {}, "trades": {}, "receipts": {}, "security_ids": {},
                                        "symbol_receipts": {}})
        if parts["quotes"].keys() & item.quotes.keys():
            raise ValueError("duplicate symbol coverage for an interval")
        parts["quotes"].update(item.quotes)
        parts["trades"].update(item.trades)
        parts["security_ids"].update(item.security_ids)
        parts["receipts"][item.sha256] = item.receipt.isoformat()
        parts["symbol_receipts"].update(dict.fromkeys(item.quotes, item.receipt.isoformat()))
    days = sorted(intervals)
    if not days:
        raise ValueError("empty session capture")
    start = days[0]
    end = days[-1] + WINDOW
    if feed not in {"sip", "boats"}:
        raise ValueError("invalid assembled feed")
    clock = session_clock(start, Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA)
    if (clock.window is None or clock.phase == Phase.MAINTENANCE or start != clock.window.start
            or end > clock.window.end or phase != clock.phase or trade_date != clock.window.trade_date.isoformat()):
        raise ValueError("assembled capture must start at the official phase opening and stay inside it")
    if len(days) < 2 or any(a != start + i * WINDOW for i, a in enumerate(days)):
        raise ValueError("assembled capture is missing a complete five-minute interval")
    symbols = set(intervals[start]["quotes"])
    identities = intervals[start]["security_ids"]
    if "QQQ" not in symbols or any(set(p["quotes"]) != symbols or p["security_ids"] != identities
                                   for p in intervals.values()):
        raise ValueError("assembled capture is missing symbol coverage or QQQ")
    observed = max(_time(x) for parts in intervals.values() for x in parts["receipts"].values())
    assembled = {
        "schema_version": 1, "checked_at_utc": observed.isoformat(),
        "history": {"feed": feed, "start": start.isoformat(), "end": end.isoformat(),
                    "phase_at_start": phase, "trade_date_at_start": trade_date,
                    "universe_sha256": identity, "security_ids": dict(sorted(identities.items()))},
    }
    if indexed:
        assembled["storage_format"] = INDEX_VERSION
        assembled["shards"] = [{"file": name, "sha256": digest} for _, digest, name in sorted(refs)]
    else:
        assembled["history"]["capture_slices"] = [
            {"start": a.isoformat(), "sha256_and_receipt": dict(sorted(intervals[a]["receipts"].items())),
             "received_by_symbol": dict(sorted(intervals[a]["symbol_receipts"].items()))} for a in days
        ]
        assembled.update({kind: {s: [event for a in days for event in intervals[a][kind][s]]
                                for s in sorted(symbols)} for kind in ("quotes", "trades")})
    return assembled


def assemble_market_slices(paths: list[Path], *, indexed: bool = False,
                           expected_sha256: dict[str, str] | None = None,
                           events_from: datetime | None = None) -> dict:
    """Validate a complete prefix and retain old-window rows only when requested."""
    if not paths:
        raise ValueError("empty session capture")
    seen_names = set()
    home = paths[0].parent.resolve()

    def verified():
        for path in paths:
            if (indexed or expected_sha256 is not None) and (
                path.parent.resolve() != home or path.resolve().parent != home
                or path.is_symlink() or path.name in seen_names
            ):
                raise ValueError("shard indexes require distinct local files")
            seen_names.add(path.name)
            if expected_sha256 is not None and path.name not in expected_sha256:
                raise ValueError(f"indexed session shard checksum mismatch: {path.name}")
            yield read_market_slice(path, expected_sha256=(expected_sha256 or {}).get(path.name),
                                    retain_events=not indexed, events_from=events_from)

    return assemble_verified_slices(verified(), indexed=indexed)


def load_market_archive(path: Path, *, tail_windows: int | None = None) -> tuple[bytes, dict]:
    """Read a standalone old archive or prove every locally indexed fragment."""
    raw = path.read_bytes()
    payload = json.loads(raw)
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise ValueError("unsupported session history archive")
    if tail_windows is not None and tail_windows < 1:
        raise ValueError("market tail must include at least one full window")
    if "storage_format" not in payload:
        return raw, payload
    if payload["storage_format"] != INDEX_VERSION or not isinstance(payload.get("shards"), list):
        raise ValueError("unsupported session shard index")
    expected = {}
    for item in payload["shards"]:
        name, digest = item["file"], item["sha256"]
        if (not isinstance(name, str) or Path(name).name != name or name in {"", ".", ".."} or name in expected
                or not isinstance(digest, str) or len(digest) != 64):
            raise ValueError("invalid local shard name or digest")
        expected[name] = digest
    events_from = _time(payload["history"]["end"]) - tail_windows * WINDOW if tail_windows is not None else None
    archive = assemble_market_slices([path.parent / name for name in expected], expected_sha256=expected,
                                    events_from=events_from)
    header = {key: value for key, value in archive["history"].items() if key != "capture_slices"}
    if payload.get("history") != header or payload.get("checked_at_utc") != archive["checked_at_utc"]:
        raise ValueError("session shard index does not match its source chronology")
    return raw, archive


def build_comparable_volume_history(paths: list[Path], *, modeled_delay: int | None = None) -> dict:
    """Freeze same-clock dollar volumes, bound to security rather than just ticker."""
    if not paths or modeled_delay is not None and modeled_delay < 0:
        raise ValueError("comparable volume requires valid evidence and delay")
    scope = None
    known_at, visited = [], set()
    amounts, providers, securities = {}, {}, {}
    for path in paths:
        raw, bundle = load_market_archive(path, tail_windows=2)
        history = bundle["history"]
        feed, phase, day = (history[k] for k in ("feed", "phase_at_start", "trade_date_at_start"))
        if feed not in {"sip", "boats"} or not history.get("capture_slices"):
            raise ValueError("comparable volume requires assembled window coverage")
        end = _time(history["end"])
        start = end - 2 * WINDOW
        clock = session_clock(start, Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA)
        if (clock.window is None or phase != clock.phase or day != clock.window.trade_date.isoformat()
                or end > clock.window.end or day in visited):
            raise ValueError("invalid or repeated comparable volume session")
        visited.add(day)
        clock_et = end.astimezone(NYSE_TZ).time().isoformat()
        same_clock = (feed, phase, clock_et)
        if scope is not None and same_clock != scope:
            raise ValueError("cannot mix feed, phase or clock in volume history")
        scope = same_clock
        known_at.append(end + timedelta(seconds=modeled_delay) if modeled_delay is not None
                        else _time(bundle["checked_at_utc"]))
        providers[day] = hashlib.sha256(raw).hexdigest()
        for symbol, security_id in history["security_ids"].items():
            if symbol not in bundle["trades"]:
                continue
            series = _series(feed, [], bundle["trades"][symbol], timedelta(0), verified=False)
            amount = _dollars(series.trades, start, end, end, {})
            # Keep an observed zero. An absent or corrupt sample is not zero.
            amounts.setdefault(symbol, {})[day] = amount
            securities.setdefault(symbol, {})[day] = security_id
    feed, phase, clock_et = scope
    return {"feed": feed, "phase": phase, "clock_et": clock_et, "available_at_utc": max(known_at).isoformat(),
            "source": "frozen matching capture intervals", "modeled_delay": modeled_delay, "archive_sha256": providers,
            "security_ids": securities, "symbols": amounts}
