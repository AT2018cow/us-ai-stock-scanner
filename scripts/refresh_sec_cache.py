"""Client-side scheduled SEC prewarm: refresh, parse, verify cache for the next scan.

Runs on the same machine and cache directory as the scanner; NOT a Modal job.
Failures are reported, never hidden behind a fresh-looking parsed-cache mtime.
Only validated parsed results are counted as ready; existing files are preserved
until the canonical parser atomically replaces them.

Example crontab when the machine timezone is Asia/Singapore:
    30 11 * * * cd <repo> && .venv/bin/python scripts/refresh_sec_cache.py \
        >> .debug_logs/sec_refresh_cron.log 2>&1

11:30 SGT is 23:30 EDT or 22:30 EST, after the 22:00 ET EDGAR intake
cutoff. Allow enough time for this foreground task to FINISH before scanning.
SEC propagation and publication can lag; the latest facts may remain pending.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import tempfile
import sys
import time
from pathlib import Path
from datetime import date
from typing import Any, Callable

import pandas as pd
import requests
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_value_scanner.scanner import (  # noqa: E402
    NetworkMonitor,
    RequestRateLimiter,
    ScanConfig,
    SecCacheWriteError,
    SecClient,
    SecFilingFallbackError,
    load_config,
    load_one_fundamental,
    load_valid_parsed_fundamental_cache,
    _submissions_latest_relevant_filing,
)

RETRYABLE_STATUS = frozenset({403, 408, 429, 500, 502, 503, 504})
THROTTLE_STATUS = frozenset({403, 429})
MAX_TRANSIENT_ATTEMPTS = 3
MAX_THROTTLE_ATTEMPTS = 2
TRANSIENT_BACKOFF_SEC = (5.0, 15.0)
THROTTLE_COOLDOWN_SEC = 180.0
MAX_THROTTLE_COOLDOWN_SEC = 1800.0
MAX_CONSECUTIVE_FAILURES = 5
PENDING_STREAK_ALERT_DAYS = 3
PENDING_STREAK_FILENAME = "sec_pending_streaks.json"


class SecThrottleCircuitOpen(RuntimeError):
    """Stop the whole job rather than cycling sessions around SEC throttling."""


def _http_status(exc: BaseException) -> int | None:
    if not isinstance(exc, requests.HTTPError):
        return None
    status = getattr(getattr(exc, "response", None), "status_code", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def _is_retryable(exc: BaseException) -> bool:
    return isinstance(exc, (requests.ConnectionError, requests.Timeout)) or (
        _http_status(exc) in RETRYABLE_STATUS
    )


def _retry_after_seconds(exc: BaseException) -> float | None:
    response = getattr(exc, "response", None)
    raw = response.headers.get("Retry-After") if response is not None else None
    if not raw:
        return None
    try:
        delay = float(raw)
        return max(0.0, delay) if delay < float("inf") else None
    except (TypeError, ValueError):
        # HTTP-date Retry-After is uncommon here; fail closed by stopping
        # rather than retrying before an unknown server-requested deadline.
        raise SecThrottleCircuitOpen("SEC Retry-After is not a numeric delay") from exc


def _load_with_retry(
    load_fn: Callable[..., Any],
    symbol: str,
    cik: str,
    cfg: ScanConfig,
    *,
    sleep: Callable[[float], Any] = time.sleep,
    on_retry: Callable[[BaseException], None] | None = None,
) -> tuple[Any, int]:
    """Retry transport/5xx modestly; one global-cooldown retry for 403/429.

    A repeated 403/429 opens the circuit. Never rotate sessions on an HTTP
    throttle; the user agent and rate/policy need attention, not fresh sockets.
    """
    attempts = 0
    while True:
        attempts += 1
        try:
            return load_fn(symbol, cik, cfg), attempts
        except Exception as exc:  # noqa: BLE001 - explicit classification
            if not _is_retryable(exc):
                raise
            status = _http_status(exc)
            if status in THROTTLE_STATUS:
                if attempts >= MAX_THROTTLE_ATTEMPTS:
                    raise SecThrottleCircuitOpen(
                        f"SEC HTTP {status} persisted after a global cooldown "
                        f"(CIK {cik}); aborting refresh"
                    ) from exc
                delay = max(
                    THROTTLE_COOLDOWN_SEC,
                    _retry_after_seconds(exc) or 0.0,
                )
                if delay > MAX_THROTTLE_COOLDOWN_SEC:
                    raise SecThrottleCircuitOpen(
                        f"SEC requested {delay:.0f}s Retry-After; aborting "
                        "rather than holding or retrying too soon"
                    ) from exc
                sleep(delay)
            else:
                if attempts >= MAX_TRANSIENT_ATTEMPTS:
                    raise
                if (
                    on_retry is not None
                    and isinstance(exc, (requests.ConnectionError, requests.Timeout))
                ):
                    on_retry(exc)
                delay = TRANSIENT_BACKOFF_SEC[
                    min(attempts - 1, len(TRANSIENT_BACKOFF_SEC) - 1)
                ] + random.uniform(0, 2.0)
                sleep(delay)


def log(msg: str) -> None:
    stamp = time.strftime("%H:%M:%S", time.gmtime())
    print(f"[sec_refresh {stamp}] {msg}", flush=True)


def collect_symbols(repo: Path, cfg: ScanConfig) -> tuple[list[str], list[str]]:
    """Existing local watchlists plus configured opt-in US Core/Manual sources."""
    import glob

    raw_files = [str(repo / cfg.watchlist_csv_path)]
    raw_files += sorted(glob.glob(str(repo / "data" / "theme_watchlist_*.csv")))
    raw_files += sorted(glob.glob(str(repo / "data" / "venture_watchlist_*.csv")))
    for value in (cfg.discovery_source_files or {}).values():
        source_path = Path(value)
        raw_files.append(str(source_path if source_path.is_absolute() else repo / source_path))
    files = list(dict.fromkeys(raw_files))
    symbols: set[str] = set()
    for name in files:
        file_path = Path(name)
        if not file_path.exists():
            log(f"WARNING: source missing: {file_path}")
            continue
        try:
            frame = pd.read_csv(file_path)
            if "symbol" not in frame.columns:
                log(f"WARNING: source lacks symbol column: {file_path}")
                continue
            symbols.update(
                str(s).strip().upper() for s in frame["symbol"].dropna().tolist()
                if str(s).strip()
            )
        except Exception as exc:
            log(f"WARNING: cannot read {file_path}: {type(exc).__name__}: {exc}")
    return sorted(symbols), files



def _pending_accession(cache_dir: str | Path, cik: str) -> str | None:
    """Identify an actual SEC Company Facts lag, not an arbitrary cache miss.

    Both conditions must hold: facts_meta records pending with no covered
    accession, and pending equals the latest financial accession chosen by
    the same selection rule as the parsed-cache validator.
    """
    cache = Path(cache_dir)
    try:
        meta = json.loads((cache / f"facts_meta_{cik}.json").read_text())
        if not isinstance(meta, dict):
            return None
        pending = str(meta.get("pending_accession") or "").strip()
        if not pending or meta.get("covered_accession"):
            return None
        _, expected = _submissions_latest_relevant_filing(
            cache / f"submissions_{cik}.json"
        )
        return pending if pending == expected else None
    except (OSError, ValueError, TypeError):
        return None


def _incomplete_reason(fundamental: dict[str, Any], pending: str | None) -> str | None:
    coverage = fundamental.get("fundamental_facts_cover_latest_periodic")
    if coverage is False:
        return "latest_periodic_filing_not_covered"
    if coverage is True:
        return None
    if pending:
        return "latest_periodic_filing_unverified"
    if "fundamental_data_asof" in fundamental and fundamental["fundamental_data_asof"] is None:
        return "dated_fundamental_facts_unavailable"
    return None


def _failure_details(exc: Exception) -> dict[str, Any]:
    info: dict[str, Any] = {"error_type": type(exc).__name__}
    if isinstance(exc, SecThrottleCircuitOpen):
        reason = "sec_throttle_circuit_open"
    elif isinstance(exc, SecCacheWriteError):
        reason = "sec_cache_write_failed"
    elif isinstance(exc, SecFilingFallbackError):
        reason = "sec_filing_fallback_failed"
        info["fallback_status"] = exc.status
    elif isinstance(exc, requests.exceptions.RequestException):
        reason = "sec_request_failed"
    else:
        reason = "sec_refresh_failed"
    status = _http_status(exc)
    if status is not None:
        info["http_status"] = status
    return {"reason_code": reason, **info}


def record_pending_streaks(
    cache_dir: str | Path,
    *,
    on_date: date,
    processed_ciks: list[str],
    pending_ciks: dict[str, dict[str, str]],
) -> list[dict[str, Any]]:
    """Persist CIK+accession streaks for distinct consecutive LOCAL dates.

    This is diagnostics only: no SEC requests, no retry or exit policy change.
    Unprocessed CIKs retain their previous record (a --limit smoke run must
    never accidentally reset the full-universe state). The next observed day
    after a gap starts again at 1.
    """
    path = Path(cache_dir) / PENDING_STREAK_FILENAME
    try:
        saved = json.loads(path.read_text()) if path.exists() else {}
        if not isinstance(saved, dict) or saved.get("version") != 1:
            saved = {}
        rows = saved.get("items", {})
        if not isinstance(rows, dict):
            rows = {}
    except (OSError, ValueError, TypeError):
        rows = {}
    items = dict(rows)
    warnings: list[dict[str, Any]] = []
    for cik in sorted(set(processed_ciks)):
        entry = pending_ciks.get(cik)
        if entry is None:
            items.pop(cik, None)
            continue
        accession = str(entry["accession"])
        previous = items.get(cik, {})
        if not isinstance(previous, dict):
            previous = {}
        prev_day = previous.get("last_date")
        try:
            prev_date = date.fromisoformat(str(prev_day)) if prev_day else None
        except ValueError:
            prev_date = None
        if previous.get("accession") != accession:
            count = 1
        elif prev_date == on_date:
            count = max(1, int(previous.get("streak", 1)))
        elif prev_date is not None and (on_date - prev_date).days == 1:
            count = max(1, int(previous.get("streak", 1))) + 1
        else:
            count = 1
        row = {
            "symbol": str(entry["symbol"]),
            "accession": accession,
            "streak": count,
            "last_date": on_date.isoformat(),
        }
        items[cik] = row
        if count >= PENDING_STREAK_ALERT_DAYS:
            warnings.append({"cik": cik, **row})

    path.parent.mkdir(parents=True, exist_ok=True)
    # The diagnostic record must never partially overwrite a previous run.
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", dir=path.parent, prefix=f"{path.name}.", suffix=".tmp",
            encoding="utf-8", delete=False,
        ) as handle:
            temporary = handle.name
            json.dump(
                {"version": 1, "updated_on": on_date.isoformat(), "items": items},
                handle, sort_keys=True, indent=2,
            )
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return warnings


def refresh_symbols(
    symbols: list[str],
    mapped: dict[str, str],
    sec: SecClient,
    cfg: ScanConfig,
    *,
    max_age_sec: float,
    conflicting: set[str] | None = None,
    sleep: Callable[[float], Any] = time.sleep,
) -> dict[str, Any]:
    """Prewarm on one client and cache; return an honest run summary.

    Reuses the scanner's exact raw/identity/content-sha/TTL eligibility test.
    Nothing is deleted before a network fetch: cache writes stay atomic in
    load_one_fundamental; invalid or pending facts are never called refreshed.
    """
    summary: dict[str, Any] = {
        "total": len(symbols), "refreshed": 0, "skipped_valid": 0,
        "no_cik": [], "conflicted": [], "failed": 0, "incomplete": 0,
        "retried_ok": 0, "aborted": False,
        "processed_ciks": [], "pending_ciks": {}, "issues": [],
    }
    conflicts = conflicting or set()
    consecutive_failures = 0
    t0 = time.monotonic()

    def rotate_transport_session(exc: BaseException) -> None:
        # Only a transport error can justify changing broken TCP connections.
        # Crucially, the SEC limiter and frozen ticker map remain on the SAME
        # SecClient across the swap, and 403/429 never trigger this callback.
        old_session = sec.session
        sec.session = requests.Session()
        old_session.close()
        log(f"transport session renewed after {type(exc).__name__}")

    def record_issue(symbol: str, cik: str | None, status: str, reason_code: str, **details: Any) -> None:
        issue = {"symbol": symbol, "cik": cik, "status": status, "reason_code": reason_code, **details}
        summary["issues"].append(issue)
        if status != "unmapped":
            log(f"WARNING: {symbol} CIK {cik or 'unknown'}: {status} {reason_code}"
                + (f" ({details['fallback_status']})" if details.get("fallback_status") else ""))

    for index, symbol in enumerate(symbols, 1):
        cik = mapped.get(symbol)
        if symbol in conflicts:
            summary["conflicted"].append(symbol)
            record_issue(symbol, cik, "failed", "ticker_cik_conflict")
            continue
        if not cik:
            summary["no_cik"].append(symbol)
            record_issue(symbol, None, "unmapped", "ticker_cik_missing")
            continue
        try:
            valid = load_valid_parsed_fundamental_cache(
                sec, symbol, cik, cfg, max_age_sec=max_age_sec
            )
            if valid is not None:
                summary["skipped_valid"] += 1
                summary["processed_ciks"].append(str(cik))
                continue
            fundamental, attempts = _load_with_retry(
                lambda s, c, config: load_one_fundamental(
                    sec, s, c, config, force_refresh_parsed=True
                ),
                symbol, cik, cfg, sleep=sleep, on_retry=rotate_transport_session,
            )
            # Readback is still required. A rejected cache can reflect an
            # observed evidence gap or a write/validation fault.
            valid = load_valid_parsed_fundamental_cache(
                sec, symbol, cik, cfg, max_age_sec=max_age_sec
            )
            if valid is not None:
                summary["refreshed"] += 1
                summary["processed_ciks"].append(str(cik))
                consecutive_failures = 0
                if attempts > 1:
                    summary["retried_ok"] += 1
            else:
                consecutive_failures = 0
                pending = _pending_accession(cfg.cache_dir, str(cik))
                reason = _incomplete_reason(fundamental, pending)
                if reason is None:
                    summary["failed"] += 1
                    record_issue(symbol, cik, "failed", "parsed_cache_validation_failed")
                else:
                    summary["incomplete"] += 1
                    summary["processed_ciks"].append(str(cik))
                    if pending is not None:
                        summary["pending_ciks"][str(cik)] = {"symbol": symbol, "accession": pending}
                    record_issue(
                        symbol, cik, "incomplete", reason,
                        accession=fundamental.get("fundamental_latest_periodic_accession") or pending,
                        fallback_status=fundamental.get("fundamental_edgartools_fallback_status"),
                    )
        except Exception as exc:
            summary["failed"] += 1
            # A failure in optional exact-filing retrieval does not imply
            # the main SEC client is unhealthy.
            consecutive_failures = 0 if isinstance(exc, SecFilingFallbackError) else consecutive_failures + 1
            record_issue(symbol, cik, "failed", **_failure_details(exc))
            if isinstance(exc, SecThrottleCircuitOpen):
                summary["aborted"] = True
                log(f"CIRCUIT OPEN: {exc}")
                break
            log(f"WARNING: {symbol} CIK {cik}: {type(exc).__name__}: {exc}")

        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            log(f"CIRCUIT OPEN: {consecutive_failures} consecutive failures; "
                "aborting rather than repeatedly contacting SEC")
            summary["aborted"] = True
            break
        if index % 100 == 0 or index == len(symbols):
            elapsed = time.monotonic() - t0
            log(
                f"progress {index}/{len(symbols)} "
                f"refreshed={summary['refreshed']} valid_skips={summary['skipped_valid']} "
                f"failed={summary['failed']} incomplete={summary['incomplete']} "
                f"retried_ok={summary['retried_ok']} elapsed={elapsed / 60:.1f}m"
            )
    return summary


def run_sec_prewarm(
    cfg: ScanConfig,
    *,
    repo: Path,
    user_agent: str,
    max_age_hours: float = 4.0,
    limit: int = 0,
) -> dict[str, Any]:
    """Pure SEC parsed-cache prewarm (Stage 1); never runs a stock scan.

    Refreshes, parses and validates the SEC fundamental cache for every
    configured watchlist symbol, then returns the honest run summary.
    Network I/O stays inside ``SecClient`` / ``refresh_symbols``; no
    ``run_scan`` call and no report output happens here by construction.
    """
    started = time.monotonic()
    monitor = NetworkMonitor()
    sec = SecClient(
        session=requests.Session(),  # No hidden HTTPAdapter retries bypassing the limiter.
        user_agent=user_agent,
        timeout_sec=cfg.request_timeout_sec,
        cache_dir=Path(cfg.cache_dir),
        request_limiter=RequestRateLimiter(
            cfg.sec_max_requests_per_sec, monitor=monitor, service_name="sec"
        ),
        monitor=monitor,
        submissions_ttl_sec=int(max_age_hours * 3600),
        strict_cache_writes=True,
    )
    try:
        symbols, sources = collect_symbols(repo, cfg)
        if limit and limit > 0:
            symbols = symbols[:limit]
        if not symbols:
            log("ERROR: no symbols found; check configured client watchlists")
            sys.exit(1)
        log(f"client SEC prewarm: {len(sources)} files / {len(symbols)} symbols")
        snapshot = sec.ticker_map_snapshot()  # frozen across session renewals
        frame = snapshot["frame"]
        mapped = frame.set_index("symbol")["cik"].to_dict() if not frame.empty else {}
        summary = refresh_symbols(
            symbols, mapped, sec, cfg, max_age_sec=max_age_hours * 3600,
            conflicting=set(snapshot["conflicts"]),
        )
        log(
            f"done in {(time.monotonic() - started)/60:.1f}m "
            f"refreshed={summary['refreshed']} valid_skips={summary['skipped_valid']} "
            f"no_cik={len(summary['no_cik'])} conflicts={len(summary['conflicted'])} "
            f"failed={summary['failed']} incomplete={summary['incomplete']} "
            f"retried_ok={summary['retried_ok']} aborted={summary['aborted']}"
        )
        if summary["no_cik"]:
            log(f"WARNING: unmapped symbols: {', '.join(summary['no_cik'][:20])}")
        if summary["conflicted"]:
            log(f"ERROR: mapping conflict symbols: {', '.join(summary['conflicted'][:20])}")
        # Only the full scheduled run updates persistent pending history.
        # This runs once after all attempts and never changes failure status.
        if not (limit and limit > 0):
            try:
                alerts = record_pending_streaks(
                    cfg.cache_dir,
                    on_date=date.today(),  # client-local cron date
                    processed_ciks=summary["processed_ciks"],
                    pending_ciks=summary["pending_ciks"],
                )
                for alert in alerts:
                    log(
                        "WARNING: SEC_FACTS_PENDING_STREAK "
                        f"CIK {alert['cik']} {alert['symbol']} "
                        f"accession={alert['accession']} "
                        f"days={alert['streak']} — manual SEC/entity review required"
                    )
            except (OSError, ValueError, TypeError, KeyError) as exc:
                log(f"WARNING: cannot persist SEC pending diagnostics: {exc}")
        return summary
    finally:
        sec.session.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Client-side SEC parsed-cache prewarm.")
    parser.add_argument("--config", default="configs/config.risk_off.json")
    parser.add_argument("--max-age-hours", type=float, default=4.0)
    parser.add_argument("--limit", type=int, default=0, help="Optional smoke-test cap")
    args = parser.parse_args()

    repo = Path(__file__).resolve().parents[1]
    load_dotenv(repo / ".env")
    user_agent = os.getenv("SEC_USER_AGENT", "").strip()
    if not user_agent:
        parser.error("SEC_USER_AGENT is required (set it in repo/.env or the cron environment)")
    if not 0 < args.max_age_hours <= 24:
        parser.error("--max-age-hours must be >0 and <=24")
    cfg: ScanConfig = load_config(args.config)
    if cfg.sec_cache_ttl_submissions_sec <= 0:
        parser.error("sec_cache_ttl_submissions_sec must be positive for scan-side parsed-cache reuse")

    # Pure SEC prewarm only: this entry point never runs a stock scan.
    # The unified daily pipeline lives in scripts/run_daily_cron.py.
    summary = run_sec_prewarm(
        cfg,
        repo=repo,
        user_agent=user_agent,
        max_age_hours=args.max_age_hours,
        limit=args.limit,
    )
    if summary["failed"] or summary["aborted"] or summary["conflicted"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
