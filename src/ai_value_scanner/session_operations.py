"""Run an isolated capture, enrichment and publication cycle with durable receipts."""

import fcntl
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from .reporting.session import (
    collect_phase_handoff, ensure_session_publication_receipt, read_session_pointer,
    read_session_publication_receipt, session_publications,
)
from .session_cycle import _write
from .session_phase_handoff import compatible_security_ids, earlier_phases
from .session_replay import _time

OPERATIONS_VERSION = "session_operations_v1"
BENIGN_STATES = {"published", "closed", "collecting", "catching_up", "busy", "superseded", "running"}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _last_publication(report_root: Path, feed: str) -> dict | None:
    # This is status context, not authority to update a target phase. An
    # unrelated damaged phase must not prevent a healthy phase from publishing.
    for path, manifest in session_publications(report_root, feed=feed, capture_only=True, ignore_invalid=True):
        try:
            readback = read_session_publication_receipt(report_root, path)
        except FileNotFoundError:
            readback = None
        except (OSError, ValueError, TypeError, KeyError):
            continue
        return {
            "snapshot": str(path.relative_to(report_root)), "phase": manifest["phase"],
            "trade_date": manifest["trade_date"], "cutoff_utc": manifest["cutoff_utc"],
            "first_readable_at_utc": manifest["first_readable_at_utc"],
            "verified_readable_at_utc": readback["verified_readable_at_utc"] if readback else None,
            "publication_receipt_sha256": readback["receipt_sha256"] if readback else None,
        }
    return None


def session_operation_status(root: Path, report_root: Path, feed: str) -> dict:
    """Read status without touching official reports, providers or saved analyses."""
    monitor = root / "operations" / f"latest_attempt_{feed}.json"
    attempt = json.loads(monitor.read_bytes()) if monitor.is_file() else None
    if attempt is not None and (not isinstance(attempt, dict) or attempt.get("contract") != OPERATIONS_VERSION
                                or attempt.get("feed") != feed):
        raise ValueError("unknown session operation receipt")
    status = attempt["status"] if attempt else "not_started"
    if status == "running":
        lock_path = monitor.parent / f".{feed}.lock"
        try:
            with lock_path.open("r") as lock:
                try:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass  # A worker still owns this attempt.
                else:
                    attempt = json.loads(monitor.read_bytes())
                    status = "interrupted" if attempt["status"] == "running" else attempt["status"]
        except FileNotFoundError:
            status = "interrupted"
    last = _last_publication(report_root, feed)
    return {"status": status, "last_attempt": attempt, "last_published": last}


def run_session_operation(
    *, root: Path, report_root: Path, feed: str, asof: datetime, config_sha256: str,
    capture, prepare, publish, capture_network=None, publication_timing=None, revision_reason: str | None = None,
) -> dict:
    """Use exact market and config identity to resume only complete stages."""
    if any("decisions" in path.resolve().parts for path in (root, report_root)):
        raise ValueError("a session task cannot write inside the official decisions directory")
    if feed not in {"sip", "boats"} or asof.utcoffset() is None:
        raise ValueError("invalid session operation feed or clock")
    if revision_reason is not None:
        revision_reason = revision_reason.strip()
        if not revision_reason:
            raise ValueError("a session revision requires a reason")
    operations = root / "operations"
    operations.mkdir(parents=True, exist_ok=True)
    latest = operations / f"latest_attempt_{feed}.json"
    with (operations / f".{feed}.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "busy", "last_published": _last_publication(report_root, feed)}

        receipt = {
            "contract": OPERATIONS_VERSION, "feed": feed, "requested_asof_utc": asof.isoformat(),
            "started_at_utc": datetime.now(timezone.utc).isoformat(), "config_sha256": config_sha256,
            "stage": "capture", "last_published": None,
        }
        task_start = perf_counter()
        stage_start = None

        def finish_stage():
            if stage_start is not None and receipt["stage"] != "capture":
                receipt[f"{receipt['stage']}_wall_seconds"] = round(perf_counter() - stage_start, 3)

        try:
            receipt["last_published"] = _last_publication(report_root, feed)
            if latest.is_file() and _time(json.loads(latest.read_bytes())["requested_asof_utc"]) > asof:
                return {**receipt, "status": "superseded"}
            def progress(stage):
                nonlocal stage_start
                finish_stage()
                receipt.update(status="running", stage=stage)
                stage_start = perf_counter()
                _write(latest, receipt, replace=True)

            progress("capture")
            began_capture = perf_counter()
            try:
                market = capture(root / "capture")
            finally:
                receipt["capture_wall_seconds"] = round(perf_counter() - began_capture, 3)
                if capture_network is not None:
                    receipt["capture_network"] = capture_network()
            receipt["capture"] = market
            receipt["status"] = market["status"]
            if market["status"] == "ready":
                archive = Path(market["archive"])
                if not archive.resolve().is_relative_to((root / "capture").resolve()):
                    raise ValueError("market archive is outside the controlled capture root")
                raw = archive.read_bytes()
                archive_sha = _digest(raw)
                if json.loads(archive.with_suffix(".sha256.json").read_bytes()) != {"sha256": archive_sha}:
                    raise ValueError("market archive checksum mismatch")
                captured_archive = json.loads(raw)
                history = captured_archive["history"]
                if history["feed"] != feed or history["phase_at_start"] != market["phase"]:
                    raise ValueError("market archive differs from the capture receipt")
                if history["end"] == market["target_cutoff_utc"]:
                    _complete_cycle(receipt, root, report_root, feed, config_sha256, archive, archive_sha,
                                    history, captured_archive.get("checked_at_utc"), prepare, publish, progress,
                                    revision_reason=revision_reason)
                else:
                    receipt["status"] = "catching_up"
        except Exception as exc:
            receipt["status"] = "failed"
            receipt["error_type"] = type(exc).__name__
        finish_stage()
        if publication_timing:
            receipt["publication_timing"] = dict(publication_timing)
        receipt["operation_wall_seconds"] = round(perf_counter() - task_start, 3)
        receipt["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        _write(latest, receipt, replace=True)
        return receipt


def _complete_cycle(receipt, root, report_root, feed, config_sha256, archive, archive_sha, history, checked_at,
                    prepare, publish, progress, *, revision_reason):
    progress("enrichment")
    checkpoint_id = _digest(f"{archive_sha}:{config_sha256}".encode())
    holder = root / "inputs"
    holder.mkdir(parents=True, exist_ok=True)
    checkpoint = holder / checkpoint_id
    cross_section = checkpoint / "cross-section.json"
    identity_file = checkpoint / "identity.json"
    expected = {"market_archive_sha256": archive_sha, "config_sha256": config_sha256}
    if checkpoint.is_dir():
        actual = cross_section.read_bytes()
        if json.loads(identity_file.read_bytes()) != {**expected, "inputs_sha256": _digest(actual)}:
            raise ValueError("session enrichment checkpoint was altered")
        receipt["reused_enrichment"] = True
    else:
        with TemporaryDirectory(dir=holder) as temporary:
            staging = Path(temporary) / "checkpoint"
            staging.mkdir()
            inputs = staging / "cross-section.json"
            prepare(archive, inputs)
            actual = inputs.read_bytes()
            prepared = json.loads(actual)
            if prepared.get("market_archive_sha256") != archive_sha:
                raise ValueError("enrichment did not bind its captured market")
            if checked_at and earlier_phases(history["phase_at_start"]):
                handoff = collect_phase_handoff(
                    report_root, history, available=_time(checked_at),
                    security_ids=compatible_security_ids(history, prepared["universe"]["symbols"]),
                )
                prepared["prior_phase_handoff"] = handoff
                actual = json.dumps(prepared, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
                inputs.write_bytes(actual)
            _write(staging / "identity.json", {**expected, "inputs_sha256": _digest(actual)})
            os.rename(staging, checkpoint)
        receipt["reused_enrichment"] = False
    prepared = json.loads(actual)
    enrichment = prepared.get("enrichment_receipt")
    if enrichment is not None:
        receipt["enrichment"] = enrichment
    if handoff := prepared.get("prior_phase_handoff"):
        receipt["phase_handoff"] = {"prior_phases": [phase["phase"] for phase in handoff["reports"]],
                                    "invalid_receipts": handoff["invalid_receipts"]}

    progress("publication")
    pointer = report_root / f"latest_{feed}_{history['phase_at_start']}_capture.json"
    if pointer.is_file():
        target, current = read_session_pointer(report_root, pointer)
        if _time(current["cutoff_utc"]) > _time(history["end"]):
            receipt["status"] = "superseded"
            return
        if (revision_reason is None and _time(current["cutoff_utc"]) == _time(history["end"])
                and current["market_sha256"] == archive_sha
                and current["cross_section_sha256"] == _digest(cross_section.read_bytes())
                and current["config_sha256"] == config_sha256):
            receipt["reused_publication"] = True
        else:
            target = publish(archive, cross_section)
    else:
        target = publish(archive, cross_section)
    current_target, current = read_session_pointer(report_root, pointer)
    if (current_target != target or current["market_sha256"] != archive_sha
            or current["cross_section_sha256"] != _digest(cross_section.read_bytes())
            or current["config_sha256"] != config_sha256
            or (revision_reason is not None and current.get("revision_reason") != revision_reason)):
        receipt["status"] = "archived_without_advancing"
        return
    readback = ensure_session_publication_receipt(report_root, pointer, current_target)
    receipt["verified_readable_at_utc"] = readback["verified_readable_at_utc"]
    receipt["cutoff_to_verified_seconds"] = round(
        (_time(readback["verified_readable_at_utc"]) - _time(history["end"])).total_seconds(), 3,
    )
    receipt["publication_receipt_sha256"] = readback["receipt_sha256"]
    receipt["last_published"] = _last_publication(report_root, feed)
    receipt["status"] = "published"
