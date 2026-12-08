"""Resume five-minute phase captures without downloading sealed intervals again."""

import fcntl
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from .alpaca_session_data import ParallelSessionHistory
from .session_calendar import Phase, Venue, session_clock
from .session_capture import (
    SLICE_VERSION, assemble_market_slices, assemble_verified_slices, build_market_slice,
    capture_shard_symbols, market_batch_size, read_market_slice,
)
from .session_discovery import WINDOW
from .session_replay import _time
from .session_universe import UNIVERSE_VERSION

CYCLE_VERSION = "session_capture_cycle_v1"


def _write(path: Path, payload: dict, *, replace: bool = False) -> None:
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stage:
        temp = Path(stage.name)
        try:
            json.dump(payload, stage, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stage.close()
            if replace:
                os.replace(temp, path)
            else:
                os.link(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _window_token(stamp: datetime) -> str:
    return stamp.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _protect_sealed_shards(base: Path, summaries: dict, current_archive: Path) -> None:
    """A new prefix cannot silently bless changes to a previously sealed shard."""
    seal = max(base.glob("archive_*.sha256.json"), default=None)
    if seal is None:
        return
    previous = seal.with_name(seal.name.removesuffix(".sha256.json") + ".json")
    if previous == current_archive:  # The current prefix is checked in full below.
        return
    if previous.is_symlink() or seal.is_symlink():
        raise ValueError("unexpected sealed archive symlink")
    raw = previous.read_bytes()
    if json.loads(seal.read_bytes()) != {"sha256": hashlib.sha256(raw).hexdigest()}:
        raise ValueError(f"sealed capture archive checksum mismatch: {previous}")
    for row in json.loads(raw).get("shards", ()):
        name = row["file"]
        if name in summaries and summaries[name].sha256 != row["sha256"]:
            raise ValueError(f"previous sealed capture index differs from its source shards: {previous}")


def run_capture_cycle(
    client, *, root: Path, universe_raw: bytes, now: datetime, feed: str = "sip",
    delay_minutes: int = 20, shard_count: int = 1, max_windows: int = 1,
    symbols: tuple[str, ...] | None = None, batch_size: int | None = None,
    history_reader: ParallelSessionHistory | None = None, refresh_minutes: int = 5,
) -> dict:
    """Capture the oldest eligible missing windows, then seal a contiguous prefix."""
    started_at = datetime.now(timezone.utc)
    if (now.utcoffset() is None or feed not in {"sip", "boats"} or delay_minutes < 0
            or refresh_minutes < 5 or refresh_minutes % 5
            or shard_count < 1 or max_windows < 1 or "decisions" in root.resolve().parts):
        raise ValueError("invalid capture cycle configuration")
    batch_size = market_batch_size(feed, batch_size)
    feed_clock = now.astimezone(timezone.utc) - timedelta(minutes=delay_minutes)
    target = feed_clock.replace(minute=feed_clock.minute // 5 * 5, second=0, microsecond=0)
    clock = session_clock(target - timedelta(microseconds=1), Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA)
    if not clock.window or clock.phase == Phase.MAINTENANCE:
        return {"status": "closed", "target_cutoff_utc": target.isoformat()}
    window = clock.window
    elapsed_minutes = (target - window.start) // timedelta(minutes=1)
    if elapsed_minutes > 10 and target != window.end:
        # Preserve the opening observations and final cutoff. A slower refresh
        # still captures and verifies every five-minute window in the prefix.
        elapsed_minutes = max(10, elapsed_minutes // refresh_minutes * refresh_minutes)
        target = window.start + timedelta(minutes=elapsed_minutes)
    universe = json.loads(universe_raw)
    if universe.get("contract") != UNIVERSE_VERSION:
        raise ValueError("capture cycle requires a frozen listed universe")
    known = _time(universe["available_at_utc"])
    active = capture_shard_symbols(universe_raw, end=target, feed=feed, number=1, count=1)
    chosen = sorted(set(active if symbols is None else symbols) | {"QQQ"})
    if not set(chosen).issubset(active):
        raise ValueError("cycle symbol is outside the eligible frozen universe for this phase")
    shards = [chosen[i::shard_count] for i in range(shard_count) if chosen[i::shard_count]]
    identity = {
        "version": CYCLE_VERSION, "slice_version": SLICE_VERSION, "feed": feed,
        "trade_date": window.trade_date.isoformat(), "phase": window.phase.value,
        "phase_start_utc": window.start.isoformat(),
        "target_delay_minutes": delay_minutes,
        "universe_sha256": hashlib.sha256(universe_raw).hexdigest(), "shards": shards,
    }
    base = root / feed / identity["trade_date"] / identity["phase"]
    base.mkdir(parents=True, exist_ok=True)
    with (base / ".cycle.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "busy", "target_cutoff_utc": target.isoformat()}
        checkpoint = base / "capture_identity.json"
        if checkpoint.is_file():
            if json.loads(checkpoint.read_bytes()) != identity:
                raise ValueError(f"capture cycle identity changed: {checkpoint}")
        else:
            _write(checkpoint, identity)

        started = window.start
        missing_prefix = known > window.start
        pending, completed, new_windows, reused_shards = 0, [], 0, 0
        new_shards, new_shard_bytes = 0, 0
        summaries = {}
        slice_identity = (feed, identity["trade_date"], identity["phase"], identity["universe_sha256"])
        while started + WINDOW <= target:
            end = started + WINDOW
            if started < known:
                started = end
                continue
            paths = [base / f"{_window_token(end)}_part{index:04d}.json" for index in range(1, len(shards)+1)]
            found_all = all(path.is_file() for path in paths)
            if not found_all and new_windows >= max_windows:
                pending += 1
                started = end
                continue
            if not found_all:
                new_windows += 1
            for path, names in zip(paths, shards):
                if path.is_symlink():
                    raise ValueError(f"unexpected capture shard symlink: {path}")
                if path.is_file():
                    reused_shards += 1
                else:
                    _write(path, build_market_slice(client, universe_raw, end=end, feed=feed, symbols=names,
                                                    batch_size=batch_size, history_reader=history_reader))
                    new_shards += 1
                    new_shard_bytes += path.stat().st_size
                summary = read_market_slice(path, retain_events=False)
                if (summary.identity != slice_identity or summary.start != started or summary.end != end
                        or set(summary.quotes) != set(names) or summary.security_ids != {
                            s: universe["symbols"][s]["security_id"] for s in names if s != "QQQ"
                        }):
                    raise ValueError(f"capture checkpoint identity mismatch: {path}")
                summaries[path.name] = summary
            completed.append((end, paths))
            started = end

        archive = None
        contiguous = []
        if not missing_prefix:
            for end, paths in completed:
                if end != window.start + (len(contiguous)+1) * WINDOW:
                    break
                contiguous.append((end, paths))
        if len(contiguous) >= 2:
            last = contiguous[-1][0]
            archive = base / f"archive_{_window_token(last)}.json"
            seal = archive.with_suffix(".sha256.json")
            if archive.is_symlink() or seal.is_symlink():
                raise ValueError("unexpected sealed archive symlink")
            _protect_sealed_shards(base, summaries, archive)
            paths = [path for _, batch in contiguous for path in batch]
            rebuilt = assemble_verified_slices((summaries[path.name] for path in paths), indexed=True)
            if not archive.is_file():
                _write(archive, rebuilt)
            frozen = archive.read_bytes()
            archive_sha256 = hashlib.sha256(frozen).hexdigest()
            if seal.is_file():
                if json.loads(seal.read_bytes()) != {"sha256": archive_sha256}:
                    raise ValueError(f"sealed capture archive checksum mismatch: {archive}")
            else:
                pending_archive = json.loads(frozen)
                # Legacy archives are materialized only if recovering a missing
                # seal, never for routine checks of a new index.
                expected = rebuilt if "storage_format" in pending_archive else assemble_market_slices(paths)
                if pending_archive != expected:
                    raise ValueError(f"pending capture archive differs from frozen slices: {archive}")
                _write(seal, {"sha256": archive_sha256})
            frozen_index = json.loads(frozen)
            if "storage_format" in frozen_index and frozen_index != rebuilt:
                raise ValueError(f"sealed capture index differs from its source shards: {archive}")
        coverage = None
        if completed:
            covered_until, paths = completed[-1]
            measured = [summaries[path.name] for path in paths]
            ages = [(item.receipt - covered_until).total_seconds() for item in measured]
            coverage = {
                "window_end_utc": covered_until.isoformat(), "coverage_slots": sum(len(item.quotes) for item in measured),
                "quote_rows": sum(item.quote_rows for item in measured), "trade_rows": sum(item.trade_rows for item in measured),
                "symbols_with_quotes": sum(item.quotes_symbols for item in measured),
                "symbols_with_trades": sum(item.trades_symbols for item in measured),
                "symbols_with_both": sum(item.both_symbols for item in measured),
                "capture_age_min_seconds": round(min(ages), 3), "capture_age_max_seconds": round(max(ages), 3),
            }
        receipt = {
            "status": "phase_anchor_missing" if missing_prefix else "ready" if archive else "collecting",
            "target_cutoff_utc": target.isoformat(), "completed_windows": len(completed),
            "new_windows": new_windows, "reused_shards": reused_shards, "pending_windows": pending,
            "archive": str(archive) if archive is not None else None, "symbols": len(chosen),
            "market_batch_size": batch_size,
            "capture_workers": history_reader.workers if history_reader else 1,
            "new_shards": new_shards, "new_shard_bytes": new_shard_bytes, "coverage": coverage,
            "requested_asof_utc": now.astimezone(timezone.utc).isoformat(),
            "cycle_started_at_utc": started_at.isoformat(), "cycle_finished_at_utc": datetime.now(timezone.utc).isoformat(),
            "phase": window.phase.value, "feed": feed, "trade_date": window.trade_date.isoformat(),
        }
        pointer = base / "latest_capture.json"
        if not pointer.is_file() or _time(json.loads(pointer.read_bytes())["target_cutoff_utc"]) <= target:
            _write(pointer, receipt, replace=True)
        return receipt
