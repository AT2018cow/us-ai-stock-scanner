"""Opt in to one bounded capture, enrichment and research publication cycle."""

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from dotenv import dotenv_values

from ai_value_scanner.alpaca_session_data import capture_worker_count, open_capture_history
from ai_value_scanner.config import load_config
from ai_value_scanner.reporting.reader import export_reading_reports
from ai_value_scanner.reporting.session import write_session_report
from ai_value_scanner.scanner import NetworkMonitor
from ai_value_scanner.session_capture import market_batch_size
from ai_value_scanner.session_cycle import run_capture_cycle
from ai_value_scanner.session_enrichment import sec_worker_count
from ai_value_scanner.session_operations import BENIGN_STATES, run_session_operation
from ai_value_scanner.session_replay import _time
from ai_value_scanner.session_selection import build_session_selection
from ai_value_scanner.session_settings import SETTINGS_FILENAME, load_session_settings

ROOT = Path(__file__).resolve().parents[1]
DATA = "https://data.alpaca.markets"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable", action="store_true", help="Explicitly opt in to an isolated research cycle")
    parser.add_argument("--settings", type=Path, help=f"Use saved settings (default: outputs/{SETTINGS_FILENAME})")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--universe", type=Path)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--symbols", help="Comma-separated narrow scope. QQQ is included automatically.")
    scope.add_argument("--all-symbols", action="store_true", help="Explicitly request the full eligible universe")
    parser.add_argument("--feed", choices=("sip", "boats"))
    parser.add_argument("--market-batch-size", type=int, help="Symbols per quote/trade query (default SIP 100, BOATS 25)")
    parser.add_argument("--capture-workers", type=int, help="Market fetch workers under one rate cap (default SIP 4, BOATS 1)")
    parser.add_argument("--sec-workers", type=int, help="SEC filing workers under one rate cap (default SIP 4, BOATS 1)")
    parser.add_argument("--delay-minutes", type=int)
    parser.add_argument("--shards", type=int, default=1)
    parser.add_argument("--max-windows", type=int)
    parser.add_argument("--asof", help="Earlier logical sampling clock for bounded recovery")
    parser.add_argument("--config", type=Path, default=ROOT / "configs" / "config.production.json")
    parser.add_argument("--baseline-root", type=Path, default=ROOT / "outputs" / "decisions")
    parser.add_argument("--volume-history", type=Path, help="Single-window history or a frozen volume catalog")
    parser.add_argument("--no-enrichment-cache", action="store_true", help="Do not reuse provider inputs across cutoffs")
    parser.add_argument("--revision-reason", help="Explain and publish a distinct revision at the same cutoff")
    args = parser.parse_args()
    if not args.enable:
        parser.error("add --enable to run the independent session task")
    baseline = args.baseline_root.resolve()
    index_root = baseline.parent if baseline.name == "decisions" else baseline
    homepage_settings = index_root / SETTINGS_FILENAME
    settings_path = args.settings
    if settings_path is None and args.universe is None and homepage_settings.is_file():
        settings_path = homepage_settings
    try:
        settings = load_session_settings(settings_path) if settings_path is not None else None
    except (OSError, ValueError) as exc:
        parser.error(f"cannot load session settings: {exc}")
    if settings is not None:
        if args.symbols is None and not args.all_symbols:
            args.all_symbols = settings.symbols is None
            if settings.symbols is not None:
                args.symbols = ",".join(settings.symbols)
        args.root = args.root or settings.root
        args.universe = args.universe or settings.universe
        args.feed = args.feed or settings.feed
        args.volume_history = args.volume_history or settings.volume_history
    if args.universe is None or (args.symbols is None and not args.all_symbols):
        parser.error("use saved session settings or specify --universe and a capture scope")
    args.root = args.root or Path("outputs/session_operations")
    args.feed = args.feed or "sip"
    if args.delay_minutes is None:
        args.delay_minutes = settings.delay_minutes if settings else 20
    refresh_minutes = settings.refresh_minutes if settings else 5
    if args.max_windows is None:
        args.max_windows = refresh_minutes // 5
    wall = datetime.now(timezone.utc)
    asof = _time(args.asof) if args.asof else wall
    if (asof > wall or args.delay_minutes < 0 or args.max_windows < 1 or args.shards < 1
            or (args.revision_reason is not None and not args.revision_reason.strip())):
        parser.error("invalid cycle clock, limits or revision reason")
    try:
        batch_size = market_batch_size(args.feed, args.market_batch_size)
        workers = capture_worker_count(args.feed, args.capture_workers)
        sec_workers = sec_worker_count(args.sec_workers, live_sip=args.feed == "sip")
    except ValueError as exc:
        parser.error(str(exc))
    symbols = tuple(s.strip().upper() for s in args.symbols.split(",") if s.strip()) if args.symbols else None
    if not args.all_symbols and (not symbols or all(symbol == "QQQ" for symbol in symbols)):
        parser.error("select at least one stock in addition to QQQ")
    env = dotenv_values(ROOT / ".env")
    if not env.get("ALPACA_API_KEY") or not env.get("ALPACA_API_SECRET"):
        parser.error("Alpaca market-data access requires the local .env settings")
    universe_path = args.universe.resolve(strict=True)
    universe_raw = universe_path.read_bytes()
    config_path = args.config.resolve(strict=True)
    config_raw = config_path.read_bytes()
    config = load_config(str(config_path))
    extra_args = ["--sec-workers", str(sec_workers)]
    volume_sha = None
    if args.volume_history:
        volume = args.volume_history.resolve(strict=True)
        extra_args += ["--volume-history", str(volume)]
        volume_sha = hashlib.sha256(volume.read_bytes()).hexdigest()
    config_identity = {
        "config": vars(config), "volume_sha256": volume_sha,
        "baseline_root": str(args.baseline_root.resolve()),
    }
    config_sha = hashlib.sha256(json.dumps(config_identity, sort_keys=True, default=str).encode()).hexdigest()
    root = args.root.resolve()
    reports = root / "reports"
    if not args.no_enrichment_cache:
        extra_args += ["--enrichment-cache-root", str(root / "enrichment_cache" / args.feed)]
    network = NetworkMonitor()
    publication_timing = {}

    def capture(destination: Path) -> dict:
        with open_capture_history(DATA, env["ALPACA_API_KEY"], env["ALPACA_API_SECRET"], feed=args.feed,
                                  workers=workers, monitor=network) as history:
            return run_capture_cycle(None, root=destination, universe_raw=universe_raw, now=asof, feed=args.feed,
                                     delay_minutes=args.delay_minutes, shard_count=args.shards, batch_size=batch_size,
                                     max_windows=args.max_windows, symbols=symbols, history_reader=history,
                                     refresh_minutes=refresh_minutes)

    def prepare(market: Path, target: Path) -> None:
        if (universe_path.read_bytes() != universe_raw or config_path.read_bytes() != config_raw
                or (args.volume_history and hashlib.sha256(volume.read_bytes()).hexdigest() != volume_sha)):
            raise ValueError("frozen task inputs changed during the operation")
        subprocess.run([
            sys.executable, str(ROOT / "scripts" / "prepare_session_research.py"),
            "--capture-clock", "--quote-backed-only", "--market-evidence", str(market), "--universe", str(universe_path),
            "--baseline-root", str(args.baseline_root.resolve()), "--config", str(config_path),
            "--output", str(target), *extra_args,
        ], cwd=ROOT, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def publish(market: Path, inputs: Path) -> Path:
        selection_began = perf_counter()
        try:
            selection = build_session_selection(market, inputs, config, delay_seconds=0, capture_clock=True)
        finally:
            publication_timing["selection_wall_seconds"] = round(perf_counter() - selection_began, 3)
        if selection.market.get("benchmark_quote") is None:
            raise ValueError("required benchmark quote is unavailable")
        report_began = perf_counter()
        try:
            return write_session_report(reports, selection, config_sha256=config_sha, revision_reason=args.revision_reason)
        finally:
            publication_timing["report_write_wall_seconds"] = round(perf_counter() - report_began, 3)

    receipt = run_session_operation(root=root, report_root=reports, feed=args.feed, asof=asof,
                                    config_sha256=config_sha, capture=capture, prepare=prepare, publish=publish,
                                    capture_network=network.to_dict, publication_timing=publication_timing,
                                    revision_reason=args.revision_reason)
    if (settings and settings_path.resolve() == homepage_settings.resolve()
            and reports == settings.report_root and args.feed == settings.feed and receipt["status"] == "published"):
        index = index_root / "reports" / "index.html"
        try:
            if (not receipt["reused_publication"] or not index.is_file()
                    or index.stat().st_mtime < _time(receipt["verified_readable_at_utc"]).timestamp()):
                export_reading_reports(baseline)
                receipt["reading_homepage"] = str(index)
        except (OSError, ValueError) as exc:
            receipt["reading_homepage_error"] = str(exc)
            print(f"Session published. Reading homepage update failed: {exc}", file=sys.stderr)
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return int(receipt["status"] not in BENIGN_STATES)


if __name__ == "__main__":
    raise SystemExit(main())
