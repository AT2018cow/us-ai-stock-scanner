"""Freeze a long or downside session study and evaluate read-only quote evidence."""

import argparse
import gzip
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import requests
from dotenv import dotenv_values

from ai_value_scanner.alpaca_session_data import historical_events
from ai_value_scanner.market_calendar import NYSE_TZ
from ai_value_scanner.research.session_artifacts import read_execution, write_execution, write_new
from ai_value_scanner.research.session_attribution import attribute_frozen_result
from ai_value_scanner.research.session_economics import (
    DISCOVERY_SCOPES, PAPER_BUDGET, PROTOCOL, SCENARIOS, capture_requirements, freeze_session_portfolios,
    settle_session_portfolios,
)
from ai_value_scanner.research.session_downside import (
    ASSUMED_CARRY, SESSION_DOWNSIDE_STUDY, freeze_session_downside_study, settle_session_downside_study,
)
from ai_value_scanner.scanner import AlpacaClient, RequestRateLimiter
from ai_value_scanner.session_replay import _time

ROOT = Path(__file__).resolve().parents[1]
ALPACA_DATA = "https://data.alpaca.markets"
QUOTE_SOURCE = "Alpaca historical consolidated or declared venue feed"


def _actions(client, symbols: list[str], start: datetime, end: datetime) -> dict:
    # Use all action types so dividends, spin-offs and symbol changes are not
    # mistaken for execution returns. Keep the raw rows for the research audit.
    params = {"symbols": ",".join(symbols), "start": start.astimezone(NYSE_TZ).date().isoformat(),
              "end": (end.astimezone(NYSE_TZ).date() + timedelta(days=1)).isoformat(),
              "data_quality": "all", "limit": 500}
    all_events = []
    seen = set()
    while True:
        payload = client._get(f"{client.data_endpoint}/v1/corporate-actions", params=params).json()
        rows = payload.get("corporate_actions")
        if not isinstance(rows, dict) or any(not isinstance(group, list) for group in rows.values()):
            raise ValueError("invalid corporate-action response")
        all_events.extend(item for group in rows.values() for item in group)
        key = payload.get("next_page_token")
        if key is None:
            break
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError("invalid corporate-action pagination")
        seen.add(key)
        params["page_token"] = key
    components = {symbol: [] for symbol in symbols}
    for action in all_events:
        related = {value for key, value in action.items() if key.endswith("symbol") and isinstance(value, str)}
        if not related.intersection(components):
            raise ValueError("unbound corporate action in the execution response")
        for symbol in related.intersection(components):
            components[symbol].append(action)
    return components


def _reusable_entries(prior_raw, *, protocol, cohort_sha, requirements, checked):
    prior = json.loads(prior_raw)
    if (prior.get("protocol") != protocol or prior.get("cohort_sha256") != cohort_sha
            or prior.get("quote_source") != QUOTE_SOURCE or not isinstance(prior.get("cases"), dict)
            or set(prior["cases"]) != set(requirements)):
        raise ValueError("previous entry evidence does not match the frozen quote study")
    observed = _time(prior["processed_at_utc"])
    if observed > checked:
        raise ValueError("previous quote evidence advertises a future observation")
    windows = {}
    for case_id, saved in prior["cases"].items():
        symbols, scenarios, _ = requirements[case_id]
        if set(saved) != set(scenarios):
            raise ValueError("previous entry evidence differs from the registered cost scenarios")
        for label, records in saved.items():
            if set(records) != set(symbols):
                raise ValueError("previous entry evidence differs from the locked symbol scope")
            entry, _ = scenarios[label]
            rows = windows.setdefault(entry, {})
            for symbol, data in records.items():
                if "entry" not in data:
                    continue
                coverage = data["entry"]
                if (entry.end >= observed - timedelta(minutes=20) or coverage.get("complete") is not True
                        or any(coverage.get(k) != v for k, v in entry.to_dict().items())
                        or not isinstance(coverage.get("quotes"), list) or any(
                            not entry.start <= _time(item.get("t")) < entry.end for item in coverage["quotes"]
                        ) or (symbol in rows and rows[symbol] != coverage["quotes"])):
                    raise ValueError("previous entry quotes differ from the observed bound window")
                rows[symbol] = coverage["quotes"]  # Keep an observed empty quote window as evidence.
    return windows


def _capture(cohort_raw: bytes, client: AlpacaClient, *, reuse_entry: bytes | None = None) -> dict:
    cohort = json.loads(cohort_raw)
    protocol = cohort.get("protocol")
    downside = protocol == SESSION_DOWNSIDE_STUDY
    if (protocol not in {PROTOCOL, SESSION_DOWNSIDE_STUDY} or cohort.get("budget") != PAPER_BUDGET
            or cohort.get("scenarios") != SCENARIOS or downside and cohort.get("assumed_carry") != ASSUMED_CARRY):
        raise ValueError("unrecognized frozen research protocol")
    checked = datetime.now(timezone.utc)
    cohort_sha = hashlib.sha256(cohort_raw).hexdigest()
    historical_limit = checked - timedelta(minutes=20)
    # All scenarios and decision clocks that reach the same execution window
    # share one source query. Keep the frozen output format unchanged.
    eligible_windows, action_spans = {}, {}
    case_requirements = {}
    for case in cohort["cases"]:
        symbols = sorted({s for group in case["groups"].values() for s in group} | (set() if downside else {"QQQ"}))
        by_scenario = {label: capture_requirements(case, scenario) for label, scenario in SCENARIOS.items()}
        first_entry = min(entry.start for entry, _ in by_scenario.values())
        last_exit = max(exit.end for _, exit in by_scenario.values())
        span = (first_entry, last_exit)
        case_requirements[case["case_id"]] = symbols, by_scenario, span
        if symbols and last_exit < historical_limit:
            action_spans.setdefault(span, set()).update(symbols)
        for windows in by_scenario.values():
            for window in windows:
                if symbols and window.end < historical_limit:
                    eligible_windows.setdefault(window, set()).update(symbols)
    reuse = (_reusable_entries(reuse_entry, protocol=protocol, cohort_sha=cohort_sha, requirements=case_requirements,
                               checked=checked) if reuse_entry is not None else {})
    cache, action_cache = {}, {}
    cases = {}
    for case in cohort["cases"]:
        symbols, by_scenario, span = case_requirements[case["case_id"]]
        cases[case["case_id"]] = scenarios = {}
        if span in action_spans and span not in action_cache:
            action_cache[span] = _actions(client, sorted(action_spans[span]), *span)
        actions = action_cache.get(span)
        for label, (entry, exit) in by_scenario.items():
            for window in (entry, exit):
                if window not in cache and window in eligible_windows:
                    from_entry = reuse.get(window, {})
                    missing = sorted(eligible_windows[window] - set(from_entry))
                    fresh = historical_events(client, missing, kind="quotes", feed=window.feed,
                                              start=window.start, end=window.end) if missing else {}
                    cache[window] = {**fresh, **from_entry}
            scenarios[label] = {
                symbol: {
                    **{key: {**window.to_dict(), "complete": True, "quotes": cache[window][symbol]}
                       for key, window in (("entry", entry), ("exit", exit)) if window in cache},
                    "corporate_action_status": ("unverified" if actions is None else
                                                "requires_adjustment" if actions[symbol] else "none_in_holding_window"),
                    "corporate_actions": actions[symbol] if actions is not None else None,
                }
                for symbol in symbols
            }
    return {"protocol": protocol, "cohort_sha256": cohort_sha, "quote_source": QUOTE_SOURCE,
            "processed_at_utc": checked.isoformat(), "cases": cases,
            **({"reused_entry_evidence_sha256": hashlib.sha256(reuse_entry).hexdigest(),
                "reused_entry_window_symbols": sum(len(rows) for rows in reuse.values())} if reuse_entry is not None else {})}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_subparsers(dest="command", required=True)
    freeze = group.add_parser("freeze")
    freeze.add_argument("--snapshot", type=Path, action="append", required=True)
    freeze.add_argument("--smoke", action="store_true")
    freeze.add_argument("--recorded-report-root", type=Path,
                        help="Use verified publication readback receipts instead of modeled report availability")
    freeze.add_argument("--discovery-five", choices=(*DISCOVERY_SCOPES, "all"),
                        help="Use fixed-five price, prior-quality and confirmed-discovery controls")
    freeze.add_argument("--output", type=Path, required=True)
    downside = group.add_parser("freeze-downside", help="Freeze same-slot and fixed-five S0/S1/S2 groups")
    downside.add_argument("--snapshot", type=Path, action="append", required=True)
    downside.add_argument("--smoke", action="store_true")
    downside.add_argument("--recorded-report-root", type=Path)
    downside.add_argument("--output", type=Path, required=True)
    capture = group.add_parser("capture")
    capture.add_argument("--cohort", type=Path, required=True)
    capture.add_argument("--reuse-entry", type=Path, help="Keep entry quotes from a prior capture of the same cohort")
    capture.add_argument("--output", type=Path, required=True, help="New .json or .json.gz evidence file")
    evaluate = group.add_parser("evaluate")
    evaluate.add_argument("--cohort", type=Path, required=True)
    evaluate.add_argument("--execution", type=Path, required=True)
    evaluate.add_argument("--output", type=Path, required=True)
    audit = group.add_parser("audit", help="Explain fixed-slot differences and turnover from an existing settled result")
    audit.add_argument("--cohort", type=Path, required=True)
    audit.add_argument("--execution", type=Path, required=True, help="Original quote evidence, SHA-256 streamed without parsing")
    audit.add_argument("--result", type=Path, required=True)
    audit.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output already exists")
    if args.command == "freeze":
        write_new(args.output, freeze_session_portfolios(
            args.snapshot, smoke=args.smoke, discovery_scope=args.discovery_five,
            recorded_report_root=args.recorded_report_root,
        ))
    elif args.command == "freeze-downside":
        write_new(args.output, freeze_session_downside_study(args.snapshot, smoke=args.smoke,
                                                            recorded_report_root=args.recorded_report_root))
    elif args.command == "audit":
        opener = gzip.open if args.execution.suffix == ".gz" else open
        with opener(args.execution, "rb") as stream:
            execution_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        payload = attribute_frozen_result(args.cohort.read_bytes(), args.result.read_bytes(),
                                          execution_sha256=execution_sha256)
        write_new(args.output, (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())
    else:
        cohort_raw = args.cohort.read_bytes()
        if args.command == "capture":
            env = dotenv_values(ROOT / ".env")
            if not env.get("ALPACA_API_KEY") or not env.get("ALPACA_API_SECRET"):
                parser.error("Alpaca market-data credentials required")
            with TemporaryDirectory() as cache, requests.Session() as session:
                client = AlpacaClient(session, ALPACA_DATA, ALPACA_DATA, env["ALPACA_API_KEY"], env["ALPACA_API_SECRET"],
                                      "sip", 25, RequestRateLimiter(3), Path(cache), False, 0, 0, 0)
                payload = _capture(cohort_raw, client, reuse_entry=read_execution(args.reuse_entry) if args.reuse_entry else None)
            write_execution(args.output, payload)
        else:
            execution = read_execution(args.execution)
            evaluator = (settle_session_downside_study if json.loads(cohort_raw).get("protocol") == SESSION_DOWNSIDE_STUDY
                         else settle_session_portfolios)
            payload = evaluator(cohort_raw, execution)
            write_new(args.output, (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
