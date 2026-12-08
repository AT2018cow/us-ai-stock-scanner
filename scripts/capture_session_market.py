"""Capture bounded market slices and assemble them for session discovery."""

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from dotenv import dotenv_values

from ai_value_scanner.alpaca_session_data import capture_worker_count, open_capture_history
from ai_value_scanner.session_capture import (
    assemble_market_slices, build_comparable_volume_history, build_market_slice, capture_shard_symbols,
    load_market_archive, market_batch_size,
)
from ai_value_scanner.session_cycle import run_capture_cycle
from ai_value_scanner.session_replay import _time
from ai_value_scanner.session_volume_catalog import build_volume_catalog

ROOT = Path(__file__).resolve().parents[1]
DATA_HOST = "https://data.alpaca.markets"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("slice")
    capture.add_argument("--universe", type=Path, required=True)
    mode = capture.add_mutually_exclusive_group(required=True)
    mode.add_argument("--symbols", help="Explicit symbols, including QQQ in one shard")
    mode.add_argument("--shard", help="Capture a stable subset of the eligible pool using NUM/TOTAL (one-based)")
    capture.add_argument("--feed", choices=("sip", "boats"), default="sip")
    capture.add_argument("--market-batch-size", type=int, help="Symbols per quote/trade query (default SIP 100, BOATS 25)")
    capture.add_argument("--capture-workers", type=int, help="Market fetch workers under one rate cap (default SIP 4, BOATS 1)")
    capture.add_argument("--end", help="Five-minute boundary, defaults to latest boundary with 20-minute delay")
    capture.add_argument("--output", type=Path, required=True)
    cycle = commands.add_parser("cycle")
    cycle.add_argument("--root", type=Path, required=True)
    cycle.add_argument("--universe", type=Path, required=True)
    cycle.add_argument("--symbols", help="Optional explicit pilot scope. Default is all eligible securities.")
    cycle.add_argument("--feed", choices=("sip", "boats"), default="sip")
    cycle.add_argument("--market-batch-size", type=int, help="Symbols per quote/trade query (default SIP 100, BOATS 25)")
    cycle.add_argument("--capture-workers", type=int, help="Market fetch workers under one rate cap (default SIP 4, BOATS 1)")
    cycle.add_argument("--delay-minutes", type=int, default=20)
    cycle.add_argument("--shards", type=int, default=1)
    cycle.add_argument("--max-windows", type=int, default=1)
    cycle.add_argument("--asof", help="Optional earlier UTC clock for bounded recoveries")
    combine = commands.add_parser("assemble")
    combine.add_argument("--output", type=Path, required=True)
    combine.add_argument("--indexed", action="store_true", help="Save references to shards beside the output")
    combine.add_argument("slices", nargs="+", type=Path)
    materialize = commands.add_parser("materialize")
    materialize.add_argument("--archive", type=Path, required=True)
    materialize.add_argument("--output", type=Path, required=True)
    volume = commands.add_parser("volume-history")
    volume.add_argument("--output", type=Path, required=True)
    volume.add_argument("--modeled-delay-seconds", type=int)
    volume.add_argument("archives", nargs="+", type=Path)
    catalog = commands.add_parser("volume-catalog", help="Freeze same-directory histories across many session clocks")
    catalog.add_argument("--output", type=Path, required=True)
    catalog.add_argument("histories", nargs="+", type=Path)
    args = parser.parse_args()
    if args.command != "cycle" and (args.output.exists() or "decisions" in args.output.resolve().parts):
        parser.error("select a new output outside the official decisions tree")
    if args.command in {"slice", "cycle"}:
        try:
            batch_size = market_batch_size(args.feed, args.market_batch_size)
            workers = capture_worker_count(args.feed, args.capture_workers)
        except ValueError as exc:
            parser.error(str(exc))
    if args.command == "slice":
        end = _time(args.end) if args.end else datetime.now(timezone.utc) - timedelta(minutes=20)
        if args.end is None:
            end = end.replace(minute=end.minute // 5 * 5, second=0, microsecond=0)
        env = dotenv_values(ROOT / ".env")
        if not env.get("ALPACA_API_KEY") or not env.get("ALPACA_API_SECRET"):
            parser.error("Alpaca market-data credentials required in .env")
        universe_raw = args.universe.read_bytes()
        if args.symbols is not None:
            symbols = sorted({s.strip().upper() for s in args.symbols.split(",") if s.strip()})
        else:
            try:
                number, count = map(int, args.shard.split("/"))
            except ValueError:
                parser.error("shard must use NUM/TOTAL")
            symbols = capture_shard_symbols(universe_raw, end=end, feed=args.feed, number=number, count=count)
        with open_capture_history(DATA_HOST, env["ALPACA_API_KEY"], env["ALPACA_API_SECRET"], feed=args.feed,
                                  workers=workers) as history:
            result = build_market_slice(None, universe_raw, end=end, feed=args.feed, symbols=symbols,
                                        batch_size=batch_size, history_reader=history)
    elif args.command == "cycle":
        env = dotenv_values(ROOT / ".env")
        if not env.get("ALPACA_API_KEY") or not env.get("ALPACA_API_SECRET"):
            parser.error("Alpaca market-data credentials required in .env")
        observed_now = datetime.now(timezone.utc)
        asof = _time(args.asof) if args.asof else observed_now
        if asof > observed_now:
            parser.error("cycle clock must not be in the future")
        symbols = tuple(s.strip().upper() for s in args.symbols.split(",") if s.strip()) if args.symbols else None
        with open_capture_history(DATA_HOST, env["ALPACA_API_KEY"], env["ALPACA_API_SECRET"], feed=args.feed,
                                  workers=workers) as history:
            result = run_capture_cycle(
                None, root=args.root, universe_raw=args.universe.read_bytes(), now=asof,
                feed=args.feed, delay_minutes=args.delay_minutes, shard_count=args.shards,
                max_windows=args.max_windows, symbols=symbols, batch_size=batch_size, history_reader=history,
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    elif args.command == "assemble":
        if args.indexed and any(shard.resolve().parent != args.output.parent.resolve() for shard in args.slices):
            parser.error("an indexed archive must be written beside its source shards")
        result = assemble_market_slices(args.slices, indexed=args.indexed)
    elif args.command == "materialize":
        _, result = load_market_archive(args.archive)
    elif args.command == "volume-catalog":
        result = build_volume_catalog(args.histories, parent=args.output.parent)
    else:
        result = build_comparable_volume_history(args.archives, modeled_delay=args.modeled_delay_seconds)
    with NamedTemporaryFile(dir=args.output.parent, mode="w", encoding="utf-8") as staged:
        json.dump(result, staged, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        staged.flush()
        os.link(staged.name, args.output)
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
