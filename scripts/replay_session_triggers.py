"""Reproduce first lead and first confirmed signal from continuous session evidence."""

import argparse
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from ai_value_scanner.session_trigger_history import replay_first_triggers


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--price-basis", required=True, type=Path)
    parser.add_argument("--volume-history", action="append", default=[], type=Path)
    parser.add_argument("--capture-clock", action="store_true")
    parser.add_argument("--include-lifecycle", action="store_true",
                        help="Also show active, returned, weakened, withdrawn and evidence-lost transitions")
    parser.add_argument("--delay-seconds", type=int, default=900)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists() or "decisions" in args.output.resolve().parts:
        parser.error("choose a new output outside the official decisions archive")
    result = replay_first_triggers(args.archive, args.price_basis, delay_seconds=args.delay_seconds,
                                   capture_clock=args.capture_clock, volume_paths=tuple(args.volume_history),
                                   include_lifecycle=args.include_lifecycle)
    with NamedTemporaryFile(dir=args.output.parent, mode="w", encoding="utf-8") as staging:
        json.dump(result, staging, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True)
        staging.write("\n")
        staging.flush()
        os.link(staging.name, args.output)
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
