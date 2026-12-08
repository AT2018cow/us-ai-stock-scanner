"""Freeze volume-history files by phase and clock, then select a point-in-time subset."""

from datetime import datetime, time
import hashlib
import json
from pathlib import Path

from .market_calendar import NYSE_TZ
from .session_calendar import Phase, Venue, session_clock
from .session_discovery import WINDOW
from .session_replay import _time

VOLUME_CATALOG_VERSION = "session_volume_catalog_v1"
_PHASES = {Phase.OVERNIGHT, Phase.PRE_MARKET, Phase.REGULAR, Phase.POST_MARKET}
_HEX = frozenset("0123456789abcdef")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _digest(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX


def _bucket(value: dict) -> tuple[str, str, str]:
    if not isinstance(value, dict):
        raise ValueError("volume history entry must be an object")
    feed, phase, clock = (value.get(key) for key in ("feed", "phase", "clock_et"))
    if feed not in ("sip", "boats") or not isinstance(phase, str) or phase not in _PHASES or not isinstance(clock, str):
        raise ValueError("invalid volume history feed, phase or clock")
    minute = time.fromisoformat(clock)
    if minute.tzinfo is not None or minute.minute % 5 or minute.second or minute.microsecond or minute.isoformat() != clock:
        raise ValueError("volume history clock must be a local five-minute endpoint")
    return feed, phase, clock


def _metadata(value: dict) -> dict:
    feed, phase, clock = _bucket(value)
    available = _time(value.get("available_at_utc"))
    delay, scope, clock_basis = (value.get(key) for key in ("modeled_delay", "scope_plan_sha256", "clock_basis"))
    if ((delay is not None and (type(delay) is not int or delay < 0))
            or (scope is not None and not _digest(scope)) or clock_basis not in (None, "modeled_history", "observed")):
        raise ValueError("invalid volume history delay or scope")
    return {"feed": feed, "phase": phase, "clock_et": clock, "available_at_utc": available.isoformat(),
            "modeled_delay": delay, "scope_plan_sha256": scope, "clock_basis": clock_basis}


def _payload(raw: bytes) -> tuple[dict, dict]:
    obj = json.loads(raw)
    meta = _metadata(obj)
    if not isinstance(obj.get("source"), str) or not obj["source"] or not isinstance(obj.get("symbols"), dict):
        raise ValueError("volume history must contain its source and symbol observations")
    return obj, meta


def _local_name(name) -> bool:
    return isinstance(name, str) and name not in {"", ".", ".."} and Path(name).name == name


def build_volume_catalog(history_paths: list[Path], *, parent: Path) -> dict:
    """Each feed/phase/wall clock has exactly one immutable history file."""
    if not history_paths:
        raise ValueError("a volume catalog requires at least one history file")
    parent = parent.resolve()
    seen, entries = set(), []
    for path in history_paths:
        if path.is_symlink() or path.parent.resolve() != parent or not _local_name(path.name):
            raise ValueError("volume histories must be regular files beside their catalog")
        raw = path.read_bytes()
        _, meta = _payload(raw)
        bucket = _bucket(meta)
        if bucket in seen:
            raise ValueError("duplicate volume history feed, phase and clock")
        seen.add(bucket)
        entries.append({**meta, "file": path.name, "sha256": _sha(raw)})
    return {"contract": VOLUME_CATALOG_VERSION, "entries": sorted(entries, key=_bucket)}


def resolve_volume_input(path: Path, market_history: dict, *, available: datetime, capture_clock: bool) -> dict:
    """Materialize only compatible current and earlier clocks for an offline snapshot."""
    raw = path.read_bytes()
    source = json.loads(raw)
    if not isinstance(source, dict):
        raise ValueError("invalid volume history input")
    contract = source.get("contract")
    catalog = contract == VOLUME_CATALOG_VERSION
    if not catalog and "entries" in source:
        raise ValueError("unsupported volume catalog")
    if not catalog and not capture_clock:
        # Keep the direct retrospective single-window entry point byte-stable.
        return {"volume_history": source}
    feed = market_history["feed"]
    start, cutoff = (_time(market_history[key]) for key in ("start", "end"))
    window = session_clock(start, Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA).window
    if (window is None or window.start != start or not start + 2 * WINDOW <= cutoff <= window.end
            or (cutoff - start) % WINDOW or available.utcoffset() is None or cutoff > available):
        raise ValueError("volume input requires an aligned open phase and decision clock")
    current = cutoff.astimezone(NYSE_TZ).time().isoformat()
    observed_scope = market_history.get("scope_plan_sha256")
    clocks = {current}
    if market_history.get("sampling_mode") != "fixed_clock_anchor_and_tail":
        stamp = start + 2 * WINDOW
        while stamp < cutoff:
            clocks.add(stamp.astimezone(NYSE_TZ).time().isoformat())
            stamp += WINDOW
    entries = source.get("entries") if catalog else [_metadata(source)]
    if not isinstance(entries, list) or not entries:
        raise ValueError("volume catalog must contain entries")
    seen_buckets, seen_paths, selected, used = set(), set(), {}, {}
    for entry in entries:
        meta = _metadata(entry)
        key = _bucket(meta)
        if key in seen_buckets:
            raise ValueError("duplicate volume history feed, phase and clock")
        seen_buckets.add(key)
        if catalog:
            name, digest = entry.get("file"), entry.get("sha256")
            if not _local_name(name) or not _digest(digest) or name in seen_paths or name == path.name:
                raise ValueError("invalid local volume history reference")
            seen_paths.add(name)
        if (key[:2] != (feed, window.phase) or key[2] not in clocks or _time(meta["available_at_utc"]) > available
                or (capture_clock and (meta["modeled_delay"] is not None or meta["clock_basis"] == "modeled_history"))
                or (meta["scope_plan_sha256"] is not None and (capture_clock or meta["scope_plan_sha256"] != observed_scope))):
            continue
        if catalog:
            evidence = path.parent / name
            if evidence.is_symlink():
                raise ValueError("unexpected volume history symlink")
            volume_raw = evidence.read_bytes()
            if _sha(volume_raw) != digest:
                raise ValueError("volume history checksum mismatch")
        else:
            volume_raw, digest = raw, _sha(raw)
        bucket, checked_meta = _payload(volume_raw)
        if checked_meta != meta:
            raise ValueError("volume history metadata differs from its catalog")
        selected[key[2]] = bucket
        used[key[2]] = digest
    receipt = {"kind": "catalog" if catalog else "single_window", "input_sha256": _sha(raw),
               "feed": feed, "phase": window.phase, "clock_et": current,
               "current_history_sha256": used.get(current), "loaded_clocks_sha256": dict(sorted(used.items())),
               "content_sha256_by_clock": {clock: _content_sha(obj) for clock, obj in sorted(selected.items())}}
    active = selected.pop(current, None)
    return {"volume_input": receipt, **({"volume_history": active} if active is not None else {}),
            **({"volume_history_by_clock": selected} if selected else {})}


def _content_sha(value: dict) -> str:
    return _sha(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


def validate_frozen_volume_input(receipt: dict, market: dict, *, active: dict | None, prior: dict | None) -> None:
    """The source files need not still be online, but the frozen payloads must match."""
    clock = _time(market["cutoff_utc"]).astimezone(NYSE_TZ).time().isoformat()
    if (not isinstance(receipt, dict) or receipt.get("kind") not in ("catalog", "single_window")
            or not _digest(receipt.get("input_sha256")) or receipt.get("clock_et") != clock
            or receipt.get("feed") != market["feed"] or receipt.get("phase") != market["phase"]):
        raise ValueError("frozen volume receipt differs from the market cutoff")
    if prior is not None and not isinstance(prior, dict):
        raise ValueError("frozen prior-volume mapping must be an object")
    entries = dict(prior or {})
    if clock in entries:
        raise ValueError("current volume cannot masquerade as earlier-clock evidence")
    if active is not None:
        entries[clock] = active
    if any(_bucket(v) != (market["feed"], market["phase"], key) for key, v in entries.items()):
        raise ValueError("frozen volume history clock or feed differs from its bucket")
    frozen = receipt.get("loaded_clocks_sha256")
    if (not isinstance(frozen, dict) or set(frozen) != set(entries) or any(not _digest(v) for v in frozen.values())
            or receipt.get("current_history_sha256") != frozen.get(clock)
            or receipt.get("content_sha256_by_clock") != {k: _content_sha(v) for k, v in entries.items()}):
        raise ValueError("frozen volume history differs from its input receipt")
