"""Build offline reading copies from locally archived production SIP reports."""
import argparse
from pathlib import Path

from ai_value_scanner.reporting.reader import export_reading_reports


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot-root", type=Path, default=Path("outputs/decisions"))
    parser.add_argument("--include-history", action="store_true", help="Also export earlier production SIP archives")
    parser.add_argument("--session-root", type=Path, help="Include validated session research copies on the homepage")
    parser.add_argument("--compare-pre-earnings-penalty", type=float, action="append", default=[],
                        metavar="0..1", help="Compare an additional H3 ranking deduction on supported frozen sessions")
    args = parser.parse_args()
    try:
        print(export_reading_reports(args.snapshot_root, include_history=args.include_history,
                                    penalties=tuple(args.compare_pre_earnings_penalty),
                                    session_root=args.session_root))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Report export failed: {exc}\n")


if __name__ == "__main__":
    main()
