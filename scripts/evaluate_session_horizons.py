"""Capture and settle quote-based holding periods for an immutable cohort."""

import argparse
import json
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import requests
from dotenv import dotenv_values

from ai_value_scanner.alpaca_session_data import historical_events
from ai_value_scanner.market_calendar import NYSE_TZ
from ai_value_scanner.research.session_artifacts import read_execution, write_execution
from ai_value_scanner.research.session_horizons import (
    DATA_DELAY, DEFAULT_HORIZONS, ENTRY_MODES, HORIZONS, VERSION, digest, iter_plans, read_cohort, settle_horizons, window_key,
)
from ai_value_scanner.scanner import AlpacaClient, RequestRateLimiter
from ai_value_scanner.session_replay import _time

ROOT = Path(__file__).resolve().parents[1]
DATA = "https://data.alpaca.markets"
ACTION_LOOKBACK = timedelta(days=90)


def _action_rows(client, symbols, earliest, asof):
    """Use provider process dates for querying, effective/ex dates for settlement."""
    names = sorted(symbols)
    result = {symbol: [] for symbol in names}
    first = earliest.astimezone(NYSE_TZ).date() - ACTION_LOOKBACK
    last = asof.astimezone(NYSE_TZ).date() - timedelta(days=1)
    for batch_start in range(0, len(names), 25):
        batch = names[batch_start:batch_start + 25]
        params = {"symbols": ",".join(batch), "start": first.isoformat(), "end": last.isoformat(),
                  "data_quality": "all", "limit": 500}
        seen = set()
        while True:
            response = client._get(f"{client.data_endpoint}/v1/corporate-actions", params=params).json()
            groups = response.get("corporate_actions")
            if not isinstance(groups, dict) or any(not isinstance(rows, list) for rows in groups.values()):
                raise ValueError("invalid corporate-action response")
            for kind, events in groups.items():
                for event in events:
                    related = {value for key, value in event.items() if key.endswith("symbol") and isinstance(value, str)}
                    matched = related.intersection(batch)
                    if not matched:
                        raise ValueError("unbound corporate-action response")
                    for symbol in matched:
                        result[symbol].append({"kind": kind, "event": event})
            token = response.get("next_page_token")
            if token is None:
                break
            if not isinstance(token, str) or not token or token in seen:
                raise ValueError("invalid corporate-action pagination")
            seen.add(token)
            params["page_token"] = token
    return result, [first.isoformat(), last.isoformat()]


def capture(cohort_raw, client, *, horizons, entry_modes, asof, reuse_raw=None):
    cohort = read_cohort(cohort_raw)
    prior = json.loads(reuse_raw) if reuse_raw is not None else None
    if prior is not None and (
        prior.get("protocol") != VERSION or prior.get("cohort_sha256") != digest(cohort_raw)
        or _time(prior["asof_utc"]) != asof or not isinstance(prior.get("quotes"), dict)
        or not isinstance(prior.get("actions"), dict)
    ):
        raise ValueError("previous quote evidence requires the same frozen cohort and maturity clock")
    windows, action_symbols, earliest = defaultdict(set), defaultdict(set), None
    entry_day, exit_day = None, None
    for case, _, _, entry_mode, _, plan in iter_plans(cohort, horizons, entry_modes):
        if plan.exit.end + DATA_DELAY > asof:
            continue
        symbols = {s for names in case["groups"].values() for s in names} | {"QQQ"}
        windows[plan.entry].update(symbols)
        windows[plan.exit].update(symbols)
        action_symbols[(case["case_id"], entry_mode)].update(symbols)
        earliest = plan.entry.start if earliest is None else min(earliest, plan.entry.start)
        entry_day = min(plan.entry_trade_date, entry_day or plan.entry_trade_date)
        exit_day = max(plan.exit_trade_date, exit_day or plan.exit_trade_date)
    quote_evidence = {}
    reused_slots, new_slots = 0, 0
    for window in sorted(windows, key=lambda w: (w.start, w.end, w.feed)):
        key, exact = window_key(window), window.to_dict()
        relevant = windows[window]
        saved = prior["quotes"].get(key, {}) if prior is not None else {}
        used = {}
        for symbol in sorted(relevant & saved.keys()):
            row = saved[symbol]
            if (row.get("complete") is not True or not isinstance(row.get("quotes"), list)
                    or any(row.get(k) != v for k, v in exact.items())):
                raise ValueError("previous quote evidence has a mismatched or incomplete window")
            used[symbol] = row
        reused_slots += len(used)
        needed = sorted(relevant - used.keys())
        if needed:
            if client is None:
                raise ValueError("offline extension is missing a required frozen quote window")
            events = historical_events(client, needed, kind="quotes", feed=window.feed, start=window.start, end=window.end)
            new_slots += len(events)
            used.update({s: {**exact, "complete": True, "quotes": values} for s, values in events.items()})
        quote_evidence[key] = used
    # Each cohort and entry mode gets an explicit symbol-completeness flag via
    # presence, including observed empty action lists. No missing entry/exit is relabeled as zero.
    scan_span = prior.get("corporate_action_process_date_span") if prior is not None else None
    process_start = earliest.astimezone(NYSE_TZ).date() - ACTION_LOOKBACK if earliest else None
    process_end = asof.astimezone(NYSE_TZ).date() - timedelta(days=1)
    can_reuse_actions = bool(action_symbols and scan_span and len(scan_span) == 2
                             and date.fromisoformat(scan_span[0]) <= process_start <= entry_day
                             and exit_day <= process_end <= date.fromisoformat(scan_span[1])
                             and all(all(isinstance(prior["actions"].get(case_id, {}).get(mode, {}).get(s), list) for s in symbols)
                                     for (case_id, mode), symbols in action_symbols.items()))
    actions = {}
    if not can_reuse_actions:
        if action_symbols and client is None:
            raise ValueError("offline extension is missing required frozen corporate-action coverage")
        actions, scan_span = (_action_rows(client, set().union(*action_symbols.values()), earliest, asof)
                              if action_symbols else ({}, None))
    cases = defaultdict(dict)
    for (case_id, entry_mode), symbols in sorted(action_symbols.items()):
        selected = prior["actions"][case_id][entry_mode] if can_reuse_actions else actions
        cases[case_id][entry_mode] = {s: selected[s] for s in sorted(symbols)}
    return {"protocol": VERSION, "cohort_sha256": digest(cohort_raw), "asof_utc": asof.isoformat(),
            "captured_at_utc": datetime.now(timezone.utc).isoformat(), "horizons": horizons, "entry_modes": entry_modes,
            **({"reused_execution_sha256": digest(reuse_raw), "reused_quote_slots": reused_slots,
                "new_quote_slots": new_slots, "reused_actions": can_reuse_actions} if prior is not None else {}),
            "corporate_action_process_date_span": scan_span, "quotes": quote_evidence, "actions": cases}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    collect, evaluate = sub.add_parser("capture"), sub.add_parser("evaluate")
    for command in (collect, evaluate):
        command.add_argument("--cohort", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
    collect.add_argument("--horizon", action="append", choices=tuple(HORIZONS))
    collect.add_argument("--entry-mode", action="append", choices=ENTRY_MODES)
    collect.add_argument("--asof", help="Explicit label maturity clock, defaults to now")
    collect.add_argument("--reuse-execution", type=Path, help="Extend a same-cohort, same-clock frozen quote file")
    collect.add_argument("--offline", action="store_true", help="Require all requested windows and actions in --reuse-execution")
    evaluate.add_argument("--execution", type=Path, required=True)
    evaluate.add_argument("--action-review", type=Path, help="Bound primary-source corporate-action review for a new result")
    args = parser.parse_args()
    if args.output.exists() or "decisions" in args.output.resolve().parts:
        parser.error("select a new file outside the official decisions directory")
    raw = args.cohort.read_bytes()
    if args.command == "capture":
        now = datetime.now(timezone.utc)
        reuse_raw = read_execution(args.reuse_execution) if args.reuse_execution else None
        asof = (_time(args.asof) if args.asof else
                _time(json.loads(reuse_raw)["asof_utc"]) if reuse_raw is not None else now)
        if asof > now:
            parser.error("label maturity clock is in the future")
        horizons = list(dict.fromkeys(args.horizon or DEFAULT_HORIZONS))
        entry_modes = list(dict.fromkeys(args.entry_mode or ENTRY_MODES))
        if args.offline:
            if reuse_raw is None:
                parser.error("--offline needs --reuse-execution")
            result = capture(raw, None, horizons=horizons, entry_modes=entry_modes, asof=asof, reuse_raw=reuse_raw)
        else:
            env = dotenv_values(ROOT / ".env")
            if not env.get("ALPACA_API_KEY") or not env.get("ALPACA_API_SECRET"):
                parser.error("Alpaca market-data credentials required")
            with TemporaryDirectory() as cache, requests.Session() as session:
                client = AlpacaClient(session, DATA, DATA, env["ALPACA_API_KEY"], env["ALPACA_API_SECRET"],
                                      "sip", 25, RequestRateLimiter(3), Path(cache), False, 0, 0, 0)
                result = capture(raw, client, horizons=horizons, entry_modes=entry_modes, asof=asof, reuse_raw=reuse_raw)
    else:
        proof = args.action_review.read_bytes() if args.action_review else None
        result = settle_horizons(raw, read_execution(args.execution), action_review_raw=proof)
    write_execution(args.output, result)
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
