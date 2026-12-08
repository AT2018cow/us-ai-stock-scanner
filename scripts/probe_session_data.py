"""Check actual Alpaca SIP/BOATS market-data coverage without scan side effects."""

import argparse
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

import requests
from dotenv import dotenv_values

from ai_value_scanner.alpaca_session_data import historical_events
from ai_value_scanner.decision.discovery import TICKER_PATTERN
from ai_value_scanner.research.session_economics import SCOPE_PLAN_VERSION
from ai_value_scanner.scanner import AlpacaClient, RequestRateLimiter
from ai_value_scanner.session_calendar import Venue, session_clock

ROOT = Path(__file__).resolve().parents[1]
ALPACA_DATA_ENDPOINT = "https://data.alpaca.markets"


def _clock(text: str) -> datetime:
    stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("history end requires a timezone")
    return stamp


def summarize(rows: dict, symbols: list[str]) -> dict:
    output = {}
    for symbol in symbols:
        items = rows.get(symbol, [])
        if isinstance(items, dict):
            items = [items]
        output[symbol] = {
            "count": len(items),
            "first_event": min((row["t"] for row in items), default=None),
            "last_event": max((row["t"] for row in items), default=None),
        }
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--symbols")
    scope.add_argument("--scope-plan", type=Path, help="Use the frozen A/B/C pilot scope and cutoff")
    parser.add_argument("--history-end", help="End of historical interval in ISO 8601")
    parser.add_argument("--minutes", type=int)
    parser.add_argument("--history-feed", choices=("sip", "boats"))
    parser.add_argument("--history-only", action="store_true")
    parser.add_argument("--archive", type=Path, help="Write complete raw history to a new local JSON file")
    parser.add_argument("--anchor-from-phase-open", action="store_true",
                        help="Capture phase opening quotes and the final ten minutes for a fixed-clock replay")
    parser.add_argument("--continuous-prefix", action="store_true",
                        help="Capture up to the first 30 minutes continuously for a historical smoke")
    args = parser.parse_args()
    if args.continuous_prefix and (not args.archive or not args.history_end or args.minutes is not None
                                   or args.scope_plan or args.anchor_from_phase_open):
        parser.error("continuous smoke requires an explicit archive and end clock, without a separate duration or plan")
    if args.continuous_prefix:
        args.history_only = True
    plan_digest = None
    if args.scope_plan:
        raw = args.scope_plan.read_bytes()
        plan = json.loads(raw)
        if not args.archive or plan.get("contract") != SCOPE_PLAN_VERSION:
            parser.error("a valid scope plan and new --archive are required")
        if args.history_end or args.history_feed or args.minutes is not None:
            parser.error("the historic clock, feed and window are defined by the scope plan")
        args.symbols = ",".join([*plan["symbols"], "QQQ"])
        args.history_only = args.anchor_from_phase_open = True
        args.history_end, args.history_feed, args.minutes = plan["cutoff_utc"], plan["feed"], 10
        plan_digest = hashlib.sha256(raw).hexdigest()
    else:
        args.symbols = args.symbols or "QQQ,AAPL,MSFT"
        args.history_feed = args.history_feed or "sip"
        args.minutes = 2 if args.minutes is None else args.minutes
    symbols = sorted({symbol.strip().upper() for symbol in args.symbols.split(",") if symbol.strip()})
    limit = 25 if args.archive and args.history_only else 10
    if (not 1 <= len(symbols) <= limit or not 1 <= args.minutes <= 10
            or any(not TICKER_PATTERN.fullmatch(symbol) for symbol in symbols)):
        parser.error(f"probe accepts 1–{limit} symbols and a 1–10 minute interval")
    if args.archive and not args.history_only:
        parser.error("--archive requires --history-only")
    if args.archive and (args.archive.exists() or not args.archive.parent.is_dir()):
        parser.error("--archive requires an existing parent and a new file")
    if args.anchor_from_phase_open and (not args.archive or args.minutes != 10 or not args.history_end):
        parser.error("anchor-and-tail requires a new archive, --history-end and --minutes 10")

    secrets = dotenv_values(ROOT / ".env")
    key, secret = secrets.get("ALPACA_API_KEY"), secrets.get("ALPACA_API_SECRET")
    if not key or not secret:
        parser.error("Alpaca market-data credentials missing from .env")
    now = datetime.now(timezone.utc)
    end = _clock(args.history_end) if args.history_end else now - timedelta(minutes=21)
    start = end - timedelta(minutes=args.minutes)
    if start >= now or end > now:
        parser.error("historical interval must not be in the future")
    clock = session_clock(start, Venue.BOATS if args.history_feed == "boats" else Venue.NYSE_ARCA)
    if args.continuous_prefix:
        if (not clock.window or not timedelta(minutes=10) <= end - clock.window.start <= timedelta(minutes=30)
                or end > clock.window.end or (end - clock.window.start) % timedelta(minutes=5)):
            parser.error("continuous smoke requires a five-minute boundary 10–30 minutes after the phase opens")
        start = clock.window.start
    anchor_end = None
    if args.anchor_from_phase_open:
        if not clock.window or clock.window.start + timedelta(minutes=2) > start or end > clock.window.end:
            parser.error("phase opening and tail must be disjoint and in the same open market phase")
        anchor_end = clock.window.start + timedelta(minutes=2)
    evidence = {
        "checked_at_utc": now.isoformat(),
        "history": {"start": start.isoformat(), "end": end.isoformat(), "feed": args.history_feed,
                    "phase_at_start": clock.phase,
                    "trade_date_at_start": clock.window.trade_date.isoformat() if clock.window else None},
        "probes": [],
    }
    archive = {}
    if anchor_end is not None:
        evidence["history"].update(sampling_mode="fixed_clock_anchor_and_tail", start=clock.window.start.isoformat(),
                                   tail_start=start.isoformat(), anchor_end=anchor_end.isoformat())
    if args.continuous_prefix:
        evidence["history"]["sampling_mode"] = "continuous_phase_prefix"
    if plan_digest:
        if plan["phase"] != clock.phase or plan["trade_date"] != clock.window.trade_date.isoformat():
            parser.error("scope plan phase or trade-date identity changed")
        evidence["history"]["scope_plan_sha256"] = plan_digest

    with TemporaryDirectory() as temp, requests.Session() as session:
        client = AlpacaClient(session, ALPACA_DATA_ENDPOINT, ALPACA_DATA_ENDPOINT, key, secret,
                              "sip", limit, RequestRateLimiter(3), Path(temp), False, 0, 0, 0)
        for kind in ("quotes", "trades"):
            requests_to_try = [(args.history_feed, False)]
            if not args.history_only:
                requests_to_try.extend([("sip", True), ("delayed_sip", True)])
            for feed, latest in requests_to_try:
                probe = {"kind": kind, "feed": feed, "mode": "latest" if latest else "history"}
                try:
                    if latest:
                        url = f"{ALPACA_DATA_ENDPOINT}/v2/stocks/{kind}/latest"
                        rows = client._get(url, params={"symbols": ",".join(symbols), "feed": feed}).json()[kind]
                    else:
                        rows = historical_events(client, symbols, kind=kind, feed=feed, start=start, end=end)
                        if anchor_end is not None and kind == "quotes":
                            open_rows = historical_events(
                                client, symbols, kind=kind, feed=feed, start=clock.window.start, end=anchor_end,
                            )
                            rows = {symbol: open_rows[symbol] + contents for symbol, contents in rows.items()}
                        if args.archive:
                            archive[kind] = rows
                    probe.update(status=200, symbols=summarize(rows, symbols))
                except requests.HTTPError as exc:
                    probe["status"] = exc.response.status_code
                except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
                    probe["error_type"] = type(exc).__name__
                evidence["probes"].append(probe)
    print(json.dumps(evidence, indent=2, ensure_ascii=False))
    if args.archive:
        if set(archive) != {"quotes", "trades"}:
            return 1
        with NamedTemporaryFile(dir=args.archive.parent, mode="w", encoding="utf-8") as staged:
            json.dump({"schema_version": 1, **evidence, **archive}, staged, ensure_ascii=False, separators=(",", ":"))
            staged.flush()
            os.link(staged.name, args.archive)
    return 0 if any(probe.get("status") == 200 for probe in evidence["probes"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
