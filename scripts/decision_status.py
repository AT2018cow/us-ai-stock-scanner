"""Inspect the live publication status and locate the latest Action List."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from ai_value_scanner.reporting.publication import format_list_status, latest_list_status
from ai_value_scanner.session_operations import BENIGN_STATES, session_operation_status


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot-root", type=Path, default=Path("outputs/decisions"))
    parser.add_argument("--style", choices=("production", "risk_off"), default="production")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--session-root", type=Path, help="Read an isolated operation root instead of official decisions")
    parser.add_argument("--session-feed", choices=("sip", "boats"), default="sip")
    args = parser.parse_args()
    if args.session_root is not None:
        try:
            state = session_operation_status(args.session_root, args.session_root / "reports", args.session_feed)
        except (OSError, ValueError, KeyError) as exc:
            state = {"status": "invalid", "error_type": type(exc).__name__}
        if args.json:
            print(json.dumps(state, ensure_ascii=False, indent=2))
        else:
            print(f"时段研究 {args.session_feed.upper()} · {state['status']}")
            if current := state.get("last_published"):
                print(f"上次成功 · {current['cutoff_utc']} · {current['first_readable_at_utc'] or '首次发布未留时钟'}")
                print(args.session_root / "reports" / current["snapshot"] / "daily.html")
            if attempt := state.get("last_attempt"):
                print(f"最近尝试 · {attempt['requested_asof_utc']} · {attempt['stage']}"
                      f" · {attempt.get('error_type', '未记录异常')}")
        return int(state["status"] not in BENIGN_STATES | {"not_started"})
    status = latest_list_status(args.snapshot_root, args.style, datetime.now(timezone.utc))
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
    else:
        print(format_list_status(status))
        if status.get("error"):
            print(status["error"])
        if publication := status["publication"]:
            print("Action List", args.snapshot_root / publication["action_list_md"])
            print("Weekly Review", args.snapshot_root / publication["weekly_review_md"])
    return int(status["status"] in {"overdue", "failed", "invalid"})


if __name__ == "__main__":
    raise SystemExit(main())
