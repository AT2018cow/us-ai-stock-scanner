"""Inspect the live publication status and locate the latest Action List."""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ai_value_scanner.reporting.publication import format_list_status, latest_list_status
from ai_value_scanner.reporting.session import session_publications
from ai_value_scanner.session_operations import BENIGN_STATES, session_operation_status


def _historical_replay_status(reports: Path, feed: str) -> tuple[list, list]:
    replays, errors = [], []
    for snapshot, manifest in session_publications(reports, feed=feed, include_offline_replays=True, ignore_invalid=True):
        if not manifest.get("offline_replay") or not manifest.get("discovery_thresholds"):
            continue
        try:
            content = (snapshot / "market.json").read_bytes()
            if hashlib.sha256(content).hexdigest() != manifest["files_sha256"]["market.json"]:
                raise ValueError("offline replay market identity mismatch")
            market = json.loads(content)
            pending = [{"symbol": row["symbol"], "first_window": gap["first_window_available_at_utc"],
                        "two_window_state": row["discovery_branches"]["opening_gap"]["state"]}
                       for row in market["rows"] if (gap := row.get("opening_gap"))
                       and gap["first_window_state"] == "pending_second_window"]
            replays.append({"snapshot": str(snapshot.relative_to(reports)), "phase": manifest["phase"],
                            "clock": "offline_replay", "cutoff_utc": manifest["cutoff_utc"],
                            "market_available_at_utc": market["available_at_utc"],
                            "symbols_queried": len(market["rows"]),
                            "symbols_with_quotes": sum(bool(row["current_quote"]) for row in market["rows"]),
                            "sampling_mode": market["sampling_mode"], "window_coverage": market["window_coverage"],
                            "first_window_previews": pending})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append({"phase": manifest["phase"], "error_type": type(exc).__name__})
    return replays, errors


def _opening_window_status(paths: list[Path], inputs: Path, prior: Path, *, recorded: bool) -> dict:
    from ai_value_scanner.session_calendar import Venue, session_clock
    from ai_value_scanner.session_capture import read_market_slice
    from ai_value_scanner.session_discovery import WINDOW, opening_gap
    from ai_value_scanner.session_gap import load_gap_references
    from ai_value_scanner.session_replay import _series, _time

    slices = [read_market_slice(path) for path in paths]
    first = slices[0]
    feed, day, phase, universe_hash = first.identity
    window = session_clock(first.start, Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA).window
    if (window is None or (window.trade_date.isoformat(), window.phase) != (day, phase)
            or first.start != window.start or first.end != window.start + WINDOW
            or any((part.start, part.end, part.identity) != (first.start, first.end, first.identity) for part in slices)):
        raise ValueError("opening preview requires the first sealed interval for a single phase and source")
    data = json.loads(inputs.read_bytes())
    basis = data["price_basis"]
    if data.get("universe_source_sha256") != universe_hash or basis.get("trade_date") != day:
        raise ValueError("opening preview does not match the frozen listed universe or trade date")
    delay = timedelta(minutes=20)
    available = max(part.receipt for part in slices) if recorded else first.end + delay
    identities = {name: identity for part in slices for name, identity in part.security_ids.items()}
    securities = data["universe"]["symbols"]
    if any(securities.get(name, {}).get("security_id") != identity for name, identity in identities.items()):
        raise ValueError("opening preview input uses different share identities")
    prior_hash, references = load_gap_references(
        prior, window=window, feed=feed, identities=identities, price_basis=basis["symbols"],
        daily_history=data["daily_history"], delay=delay, capture_clock=recorded,
    )
    parsed = {}
    for part in slices:
        for name, quotes in part.quotes.items():
            if name in parsed:
                raise ValueError("duplicate symbol in the opening preview")
            evidence = basis["symbols"].get(name, {})
            verified = bool(evidence.get("source") and _time(evidence["verified_at_utc"]) <= available)
            parsed[name] = _series(feed, quotes, part.trades[name], delay, verified=verified,
                                   receive_clock={first.start: part.receipt} if recorded else None)
    if "QQQ" not in parsed:
        raise ValueError("opening preview requires a QQQ coverage slot")
    pending = []
    for name, reference in sorted(references.items()):
        preview = opening_gap(parsed[name], parsed["QQQ"], window=window, first_available_at=available, reference=reference)
        if preview and preview.first_window_state == "pending_second_window":
            pending.append({"symbol": name, **preview.provenance()})
    return {"status": "opening_window_replay", "feed": feed, "trade_date": day, "phase": phase,
            "clock": "recorded_input_replay" if recorded else "historical_delay_model",
            "cutoff_utc": first.end.isoformat(), "available_at_utc": available.isoformat(),
            "input_slice_sha256": [part.sha256 for part in slices], "prior_market_sha256": prior_hash,
            "requested_symbols": len(parsed) - 1, "matched_prior_anchors": len(references), "pending": pending}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot-root", type=Path, default=Path("outputs/decisions"))
    parser.add_argument("--style", choices=("production", "risk_off"), default="production")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--session-root", type=Path, help="Read an isolated operation root instead of official decisions")
    parser.add_argument("--session-feed", choices=("sip", "boats"), default="sip")
    parser.add_argument("--opening-window", type=Path, action="append", help="First frozen five-minute window shard")
    parser.add_argument("--opening-cross-section", type=Path, help="Frozen share and split references for the opener")
    parser.add_argument("--opening-prior-market", type=Path, help="Frozen adjacent phase tail")
    parser.add_argument("--opening-recorded-clock", action="store_true", help="Replay recorded input arrival, not the delay model")
    args = parser.parse_args()
    if any((args.opening_window, args.opening_cross_section, args.opening_prior_market, args.opening_recorded_clock)):
        if not all((args.opening_window, args.opening_cross_section, args.opening_prior_market)) or args.session_root:
            parser.error("opening replay requires the window shard(s), cross-section and prior market")
        try:
            state = _opening_window_status(args.opening_window, args.opening_cross_section,
                                           args.opening_prior_market, recorded=args.opening_recorded_clock)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            parser.error(f"invalid frozen first-window evidence: {exc}")
        if args.json:
            print(json.dumps(state, ensure_ascii=False, indent=2))
        else:
            print(f"首窗历史重放 · {state['phase']} · 行情可用 {state['available_at_utc']}")
            print(f"已查 {state['requested_symbols']} 只 · 可配对前段锚点 {state['matched_prior_anchors']} 只")
            for row in state["pending"]:
                print(f"{row['symbol']} · 跳空相对 QQQ {row['opening_excess']:+.2%} · 待第二窗确认")
        return 0
    if args.session_root is not None:
        try:
            reports = args.session_root / "reports"
            state = session_operation_status(args.session_root, reports, args.session_feed)
            replays, errors = _historical_replay_status(reports, args.session_feed)
            if replays:
                state["historical_replays"] = replays
            if errors:
                state["historical_replay_errors"] = errors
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
            for replay in state.get("historical_replays", []):
                print(f"历史重放 · {replay['phase']} · {replay['cutoff_utc']}"
                      f" · 同步报价 {replay['symbols_with_quotes']}/{replay['symbols_queried']}"
                      f" · 首窗提示 {len(replay['first_window_previews'])}")
            for failure in state.get("historical_replay_errors", []):
                print(f"历史重放证据无法读取 · {failure['phase']} · {failure['error_type']}")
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
