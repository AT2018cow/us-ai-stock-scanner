"""Observe whether formal SIP daily-bar inputs change after the regular close."""

import argparse
import hashlib
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

import pandas as pd
import requests
from dotenv import dotenv_values

from ai_value_scanner.config import load_config
from ai_value_scanner.decision.discovery import TICKER_PATTERN
from ai_value_scanner.decision.universe import apply_price_liquidity_prefilter
from ai_value_scanner.market_calendar import is_session_day, session_open_utc
from ai_value_scanner.market_data import SIP_PUBLICATION_DELAY, completed_bar, official_eod_window
from ai_value_scanner.scanner import AlpacaClient, RequestRateLimiter, price_from_snapshot
from ai_value_scanner.session_calendar import Phase, Venue, trading_windows
from ai_value_scanner.session_replay import _time

ROOT = Path(__file__).resolve().parents[1]
DATA = "https://data.alpaca.markets"
VERSION = "session_sip_daily_input_audit_v1"
STAGES = ("close_plus_20", "late_session_plus_20", "next_premarket")


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def stage_at(day: date, stamp: datetime) -> str:
    if official_eod_window(stamp)[0] != day:
        raise ValueError("observation clock does not target this official session")
    post = next(window for window in trading_windows(day, Venue.NYSE_ARCA) if window.phase == Phase.POST_MARKET)
    successor = day + timedelta(days=1)
    while not is_session_day(successor):
        successor += timedelta(days=1)
    next_premarket = next(window for window in trading_windows(successor, Venue.NYSE_ARCA)
                          if window.phase == Phase.PRE_MARKET)
    for name, anchor in ((STAGES[0], post.start), (STAGES[1], post.end)):
        start = anchor + SIP_PUBLICATION_DELAY
        if start <= stamp < start + timedelta(minutes=5):
            return name
    if next_premarket.start <= stamp < session_open_utc(successor):
        return STAGES[2]
    raise ValueError("outside the audit windows for this session")


def summarize(day: date, symbols: list[str], bars: dict, thresholds: dict) -> dict:
    if (not isinstance(symbols, list) or not 1 <= len(symbols) <= 25
            or any(not isinstance(symbol, str) or not TICKER_PATTERN.fullmatch(symbol) for symbol in symbols)
            or symbols != sorted(set(symbols)) or not isinstance(bars, dict) or set(bars) - set(symbols)):
        raise ValueError("SIP response differs from the requested symbol scope")
    selected, pricing = {}, []
    for symbol in symbols:
        rows = bars.get(symbol, [])
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("invalid SIP daily bars")
        expected = day.isoformat()
        if sum(str(row.get("t", ""))[:10] == expected for row in rows) > 1:
            raise ValueError("multiple daily bars for the same symbol and session")
        bar = completed_bar(rows, day)
        price, dollars = price_from_snapshot({"dailyBar": bar} if bar else {})
        selected[symbol] = {"bar": bar, "price": price, "dollar_volume": dollars}
        pricing.append({"symbol": symbol, "price": price, "dollar_volume": dollars})
    eligible, rejected = apply_price_liquidity_prefilter(pd.DataFrame(pricing), market_data_feed="sip", **thresholds)
    included = set(eligible["symbol"])
    reasons = {row["symbol"]: row["reason_code"] for row in rejected}
    for symbol, row in selected.items():
        row.update(eligible=symbol in included, reason=reasons.get(symbol))
    return selected


def compare(raw_inputs: list[bytes]) -> dict:
    loads = {}
    identity = None
    for raw in raw_inputs:
        record = json.loads(raw)
        if record["contract"] != VERSION or record["feed"] != "sip" or record["adjustment"] != "raw":
            raise ValueError("different SIP bar observation contract")
        day, requested, received = date.fromisoformat(record["session"]), _time(record["requested_at_utc"]), _time(
            record["received_at_utc"],
        )
        stage = stage_at(day, requested)
        if (stage != record["stage"] or stage in loads or stage_at(day, received) != stage or received < requested
                or record["end_utc"] != official_eod_window(requested)[1]
                or record["start"] != (day - timedelta(days=7)).isoformat()):
            raise ValueError("invalid or duplicate SIP bar observation clock")
        comparable = {key: record[key] for key in ("session", "symbols", "config_sha256", "thresholds")}
        if identity is None:
            identity = comparable
        if comparable != identity:
            raise ValueError("observations differ in date, scope or policy configuration")
        loads[stage] = {"sha256": sha(raw), "requested_at_utc": requested.isoformat(),
                        "received_at_utc": received.isoformat(),
                        "symbols": summarize(day, record["symbols"], record["bars"], record["thresholds"])}
    if not 2 <= len(loads) <= 3 or STAGES[0] not in loads:
        raise ValueError("comparison requires the close observation and at least one later observation")
    comparisons = {}
    first = loads[STAGES[0]]["symbols"]
    for stage in STAGES[1:]:
        if stage not in loads:
            continue
        changes = {}
        for symbol, initial in first.items():
            later = loads[stage]["symbols"][symbol]
            old, new = initial["bar"], later["bar"]
            changes[symbol] = {
                "bar_status": ("both_missing" if old is None and new is None else
                               "missing_at_close" if old is None else "missing_later" if new is None else "comparable"),
                "fields_changed": sorted(key for key in set(old or {}) | set(new or {})
                                         if (old or {}).get(key) != (new or {}).get(key)),
                "eligible_changed": initial["eligible"] != later["eligible"],
            }
        comparisons[stage] = changes
    return {"contract": VERSION, **identity, "complete": len(loads) == 3, "observations": loads,
            "comparisons_to_close": comparisons,
            "scope": "raw official daily-bar and price/liquidity inputs, not full Action List parity"}


def write_new(path: Path, data: dict) -> None:
    raw = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    with NamedTemporaryFile(dir=path.parent) as staged:
        staged.write(raw)
        staged.flush()
        os.fsync(staged.fileno())
        os.link(staged.name, path)


def capture(day: date, symbols: list[str], config_path: Path) -> dict:
    config_raw = config_path.read_bytes()
    config = load_config(str(config_path))
    if config_raw != config_path.read_bytes() or config.official_market_mode != "sip_eod":
        raise ValueError("capture requires an unchanged official SIP configuration")
    thresholds = {"min_price": float(config.min_price), "min_dollar_volume": float(config.min_dollar_volume)}
    env = dotenv_values(ROOT / ".env")
    if not env.get("ALPACA_API_KEY") or not env.get("ALPACA_API_SECRET"):
        raise ValueError("Alpaca market-data settings are missing from the local .env")
    requested = datetime.now(timezone.utc)
    stage = stage_at(day, requested)
    _, end = official_eod_window(requested)
    start = (day - timedelta(days=7)).isoformat()
    with TemporaryDirectory() as tmp, requests.Session() as http:
        client = AlpacaClient(http, DATA, DATA, env["ALPACA_API_KEY"], env["ALPACA_API_SECRET"], "sip",
                              15, RequestRateLimiter(3), Path(tmp), False, 0, 0, 0)
        client.eod_session, client.daily_end_iso = day, end
        bars = client.get_daily_bars(symbols, start, len(symbols))
        received = datetime.now(timezone.utc)
    if stage_at(day, received) != stage:
        raise ValueError("market data did not arrive in the audit window")
    summarize(day, symbols, bars, thresholds)
    return {"contract": VERSION, "feed": "sip", "adjustment": "raw", "stage": stage, "session": day.isoformat(),
            "requested_at_utc": requested.isoformat(), "received_at_utc": received.isoformat(), "start": start,
            "end_utc": end, "symbols": symbols, "config_sha256": sha(config_raw), "thresholds": thresholds, "bars": bars}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_subparsers(dest="command", required=True)
    live = options.add_parser("capture", help="Read a bounded SIP sample using the actual clock and no caches")
    live.add_argument("--session", type=date.fromisoformat, required=True)
    live.add_argument("--symbols", required=True)
    live.add_argument("--config", type=Path, default=ROOT / "configs/config.production.json")
    replay = options.add_parser("compare", help="Compare previously frozen observations offline")
    replay.add_argument("input", type=Path, nargs="+")
    for option in (live, replay):
        option.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("--output requires an existing parent and a new file")
    try:
        if args.command == "capture":
            symbols = sorted({symbol.strip().upper() for symbol in args.symbols.split(",") if symbol.strip()})
            if not 1 <= len(symbols) <= 25 or any(not TICKER_PATTERN.fullmatch(symbol) for symbol in symbols):
                raise ValueError("capture requires 1–25 valid symbols")
            result = capture(args.session, symbols, args.config)
        else:
            result = compare([path.read_bytes() for path in args.input])
        write_new(args.output, result)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"SIP audit did not produce evidence ({type(exc).__name__}). Check the clock, inputs and permissions.\n")
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
