"""Freeze comparable historical window volume for a predeclared research scope."""

import argparse
import hashlib
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

import requests
from dotenv import dotenv_values

from ai_value_scanner.alpaca_session_data import historical_events
from ai_value_scanner.decision.review import issuer_cik
from ai_value_scanner.market_calendar import NYSE_TZ, latest_completed_session
from ai_value_scanner.market_data import SIP_PUBLICATION_DELAY
from ai_value_scanner.research.session_baseline import RECONSTRUCTED_SCOPE
from ai_value_scanner.research.session_economics import SCOPE_PLAN_VERSION
from ai_value_scanner.scanner import AlpacaClient, RequestRateLimiter
from ai_value_scanner.session_calendar import Venue, trading_windows
from ai_value_scanner.session_discovery import WINDOW, _dollars
from ai_value_scanner.session_replay import _series, _time

ROOT = Path(__file__).resolve().parents[1]
DATA = "https://data.alpaca.markets"


def comparable_windows(plan: dict, days: int):
    if plan.get("contract") != SCOPE_PLAN_VERSION or not 1 <= days <= 20:
        raise ValueError("requires a frozen comparison scope and at most 20 dates")
    cutoff = _time(plan["cutoff_utc"]).astimezone(NYSE_TZ)
    signal_date = date.fromisoformat(plan["trade_date"])
    offset = cutoff.date() - signal_date
    venue = Venue.BOATS if plan["feed"] == "boats" else Venue.NYSE_ARCA
    found = []
    for age in range(1, 46):
        day = signal_date - timedelta(days=age)
        end = datetime.combine(day + offset, cutoff.time(), NYSE_TZ).astimezone(timezone.utc)
        if any(w.phase == plan["phase"] and w.start + 2 * WINDOW <= end <= w.end for w in trading_windows(day, venue)):
            found.append((day, end))
        if len(found) >= days:
            break
    return found


def _ticker_basis(path: Path, wanted: set[str]) -> tuple[dict, str | None]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}, None
    result = {}
    for entry in json.loads(raw):
        symbol = entry["symbol"]
        if symbol in wanted:
            result.setdefault(symbol, set()).add(issuer_cik(entry.get("cik")))
    mapping = {s: next(iter(ciks)) for s, ciks in result.items() if len(ciks) == 1 and None not in ciks}
    return mapping, hashlib.sha256(raw).hexdigest()


def write_new(path: Path, item: dict) -> str:
    raw = (json.dumps(item, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()
    with NamedTemporaryFile(dir=path.parent) as staged:
        staged.write(raw)
        staged.flush()
        os.link(staged.name, path)
    return hashlib.sha256(raw).hexdigest()


def build_volume(plan_bytes: bytes, root: Path, output_dir: Path, client, *, days: int = 20,
                 identity_history_root: Path | None = None) -> dict:
    plan = json.loads(plan_bytes)
    windows = comparable_windows(plan, days)
    digest = hashlib.sha256(plan_bytes).hexdigest()
    feed = plan["feed"]
    requested = set(plan["symbols"])
    signal_archive = root / plan["official_session"] / "production"
    if hashlib.sha256((signal_archive / "run_manifest.json").read_bytes()).hexdigest() != plan["official_manifest_sha256"]:
        raise ValueError("official reference manifest changed")
    current, reference = _ticker_basis(signal_archive / "ticker_map_rows.json", requested)
    if not current:
        raise ValueError("no usable issuer mapping for the signal scope")
    if plan.get("scope") == RECONSTRUCTED_SCOPE and plan["baseline_evidence"]["ticker_map_sha256"] != reference:
        raise ValueError("frozen comparison issuer mapping changed")
    amounts, identities, receipts, known = {}, {}, {}, []
    for day, end in windows:
        key = day.isoformat()
        prior = latest_completed_session(end - 2 * WINDOW - SIP_PUBLICATION_DELAY)
        historical_archive = (identity_history_root or root) / prior.isoformat() / "production"
        historical, verified_hash = _ticker_basis(historical_archive / "ticker_map_rows.json", requested)
        eligible = sorted(s for s, cik in current.items() if historical.get(s) == cik)
        path = output_dir / f"{key}.json"
        binding = {"plan": digest, "official_map_sha256": reference, "prior_map_sha256": verified_hash,
                   "feed": feed, "window_end": end.isoformat(), "ticker_class": {s: current[s] for s in eligible}}
        if path.is_file():
            raw = path.read_bytes()
            evidence = json.loads(raw)
            if evidence.get("identity") != binding:
                raise ValueError(f"volume checkpoint identity mismatch: {path}")
            raw_hash = hashlib.sha256(raw).hexdigest()
        else:
            rows = (historical_events(client, [*eligible, "QQQ"], kind="trades", feed=feed,
                                      start=end - 2 * WINDOW, end=end) if eligible else {})
            evidence = {"identity": binding, "received_utc": datetime.now(timezone.utc).isoformat(), "trades": rows}
            raw_hash = write_new(path, evidence)
        rows = evidence["trades"]
        # A successful empty response outside service coverage is not a zero
        # volume baseline. Insist on a same-window benchmark observation.
        receipts[key] = {"raw_sha256": raw_hash, "benchmark_trades": len(rows.get("QQQ", ())),
                         "verified_ticker_classes": len(eligible)}
        if not rows.get("QQQ"):
            continue
        if set(rows) != set(eligible) | {"QQQ"}:
            raise ValueError(f"incomplete archived trade window: {path}")
        known.append(end + timedelta(seconds=plan["delay_seconds"]))
        for symbol in eligible:
            series = _series(feed, [], rows[symbol], timedelta(0), verified=False)
            amount = _dollars(series.trades, end - 2 * WINDOW, end, end, {})
            if amount is not None:
                amounts.setdefault(symbol, {})[key] = amount
                identities.setdefault(symbol, {})[key] = f"sec-ticker:{current[symbol]}:{symbol}"
    return {
        "source": "Alpaca historical trades with retrospective archived SEC ticker/issuer identity",
        "feed": feed, "phase": plan["phase"], "scope_plan_sha256": digest, "clock_basis": "modeled_history",
        "clock_et": _time(plan["cutoff_utc"]).astimezone(NYSE_TZ).time().isoformat(),
        "available_at_utc": max(known, default=_time(plan["cutoff_utc"])).isoformat(),
        "security_ids": identities, "symbols": amounts, "coverage": receipts,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope-plan", required=True, type=Path)
    parser.add_argument("--baseline-root", type=Path, default=ROOT / "outputs" / "decisions")
    parser.add_argument("--identity-history-root", type=Path, help="Separate archive root for prior SEC ticker identity maps only")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--days", type=int, default=20)
    parser.add_argument("--attach-to", type=Path, help="Create a new cross-section from local volume and prior frozen fundamentals")
    parser.add_argument("--cross-section-output", type=Path)
    args = parser.parse_args()
    destination = args.output_dir / "volume.json"
    if args.attach_to is not None:
        if (not args.cross_section_output or args.cross_section_output.exists()
                or "decisions" in args.cross_section_output.resolve().parts):
            parser.error("attachment requires a new cross-section output outside official decisions")
        inputs_raw = args.attach_to.read_bytes()
        inputs = json.loads(inputs_raw)
        volume_raw = destination.read_bytes()
        volume = json.loads(volume_raw)
        digest = hashlib.sha256(args.scope_plan.read_bytes()).hexdigest()
        if (not digest == inputs.get("scope_plan_sha256") == volume.get("scope_plan_sha256")
                or "volume_history" in inputs):
            parser.error("scope identities differ or the cross-section already has volume evidence")
        inputs["volume_history"] = volume
        inputs["volume_history_sha256"] = hashlib.sha256(volume_raw).hexdigest()
        inputs["base_cross_section_sha256"] = hashlib.sha256(inputs_raw).hexdigest()
        write_new(args.cross_section_output, inputs)
        print(args.cross_section_output)
        return 0
    if args.cross_section_output:
        parser.error("--cross-section-output requires --attach-to")
    if destination.exists() or "decisions" in destination.resolve().parts:
        parser.error("volume evidence must use a new output outside official decisions")
    env = dotenv_values(ROOT / ".env")
    if not env.get("ALPACA_API_KEY") or not env.get("ALPACA_API_SECRET"):
        parser.error("Alpaca market-data access requires settings in .env")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as cache, requests.Session() as session:
        client = AlpacaClient(session, DATA, DATA, env["ALPACA_API_KEY"], env["ALPACA_API_SECRET"], "sip",
                              25, RequestRateLimiter(3), Path(cache), False, 0, 0, 0)
        evidence = build_volume(args.scope_plan.read_bytes(), args.baseline_root, args.output_dir, client, days=args.days,
                                identity_history_root=args.identity_history_root)
    write_new(destination, evidence)
    sizes = [len(values) for values in evidence["symbols"].values()]
    print(f"{destination} · {len(sizes)} securities, {sum(n >= 10 for n in sizes)} with at least 10 observations")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
