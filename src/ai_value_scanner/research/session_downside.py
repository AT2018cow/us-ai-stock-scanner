"""Freeze independent downside research groups before accessing outcome data."""

from collections import defaultdict
from datetime import timedelta
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from ..decision.discovery import TICKER_PATTERN
from ..market_calendar import NYSE_TZ
from ..session_calendar import Venue, session_clock
from ..session_replay import _time
from .session_economics import MAIN_CLOCK, PAPER_BUDGET, SCENARIOS, _observed_report_clock, capture_requirements
from .session_execution import settle_short_quote_scenario
from .short_research_v1 import MAX_SHORT_CANDIDATES, SHORT_RESEARCH_RULE_VERSION, ShortResearchResult
from .swing_statistics import distribution
from .top15_backtest import block_interval

SESSION_DOWNSIDE_COHORT_VERSION = "session_sip_downside_cohort_v1"
SESSION_DOWNSIDE_STUDY = "session_sip_downside_study_v1"
GROUPS = ("S0", "S1", "S2")
ASSUMED_CARRY = {"trade_cost_only": [0.0, 0.0], "base_carry": [0.05, 0.02], "stress_carry": [0.15, 0.04]}


def _views(groups: dict) -> dict:
    same = min(MAX_SHORT_CANDIDATES, *(len(groups[group]) for group in GROUPS))
    financial = min(MAX_SHORT_CANDIDATES, len(groups["S0"]), len(groups["S1"]))
    return {name: {"slot_count": limit, "slot_weight": 1 / limit if limit else 0.0,
                   "members": {group: groups[group][:limit] for group in active}}
            for name, limit, active in (("fixed_5", MAX_SHORT_CANDIDATES, GROUPS), ("same_slot", same, GROUPS),
                                        ("financial_matched", financial, GROUPS[:2]))}


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def freeze_session_downside_cohort(result: ShortResearchResult, market: dict, scope: dict) -> dict:
    """Preserve ranks and vacant seats, including complete all-cash dates."""
    complete = result.status in {"ready", "no_candidates"}
    rows = sorted((row for row in result.records if row.signal_groups), key=lambda row: (row.rs60_sic, row.symbol))
    groups = {group: [row.symbol for row in rows if group in row.signal_groups] for group in GROUPS}
    if complete and (not scope["complete"] or any(len(groups[group]) != result.funnel[f"{group.lower()}_rows"]
                                                  for group in GROUPS)):
        raise ValueError("downside research membership differs from its frozen full-scope result")
    if not complete:
        groups = {group: [] for group in GROUPS}
    return {"contract": SESSION_DOWNSIDE_COHORT_VERSION, "trade_date": market["trade_date"],
            "feed": market["feed"], "phase": market["phase"], "market_cutoff_utc": market["cutoff_utc"],
            "market_information_available_utc": market["available_at_utc"], "clock_mode": market["mode"],
            "market_sha256": market["input_sha256"], "scope": scope, "status": result.status,
            "rule_version": result.rule_version, "funnel": dict(result.funnel), "reason_codes": list(result.reason_codes),
            "ranked": groups, "members": [row.to_dict() for row in rows] if complete else [],
            "views": _views(groups) if complete else {}}


def _snapshot_file(snapshot: Path, manifest: dict, name: str) -> tuple[bytes, dict]:
    raw = (snapshot / name).read_bytes()
    if _sha(raw) != manifest["files_sha256"].get(name):
        raise ValueError(f"downside evidence differs from its manifest: {name}")
    return raw, json.loads(raw)


def freeze_session_downside_study(
    snapshots: list[Path], *, smoke: bool, recorded_report_root: Path | None = None,
) -> bytes:
    """Use only hashed report inputs and either the observed readback or the stated model clock."""
    cases, seen = [], set()
    for snapshot in snapshots:
        manifest_raw = (snapshot / "run_manifest.json").read_bytes()
        manifest = json.loads(manifest_raw)
        member_raw, member = _snapshot_file(snapshot, manifest, "session_downside_cohort.json")
        _, screen = _snapshot_file(snapshot, manifest, "short_research.json")
        _, market = _snapshot_file(snapshot, manifest, "market.json")
        day, phase, feed = member["trade_date"], member["phase"], member["feed"]
        cutoff = _time(member["market_cutoff_utc"])
        if (member["contract"] != SESSION_DOWNSIDE_COHORT_VERSION or member["rule_version"] != SHORT_RESEARCH_RULE_VERSION
                or feed != "sip" or phase not in MAIN_CLOCK or not smoke and cutoff.astimezone(NYSE_TZ).time() != MAIN_CLOCK[phase]
                or member["scope"] != manifest.get("downside_scope") or member["market_sha256"] != manifest["market_sha256"]
                or member["status"] != screen["status"] or member["funnel"] != screen["funnel"]
                or member["reason_codes"] != screen["reason_codes"] or screen["signal_date"] != day
                or screen["market_data_feed"] != feed or screen["rule_version"] != member["rule_version"]
                or member["market_information_available_utc"] != market["available_at_utc"]
                or member["clock_mode"] != market["mode"] or member["clock_mode"] != manifest["clock_mode"]
                or member["market_cutoff_utc"] != market["cutoff_utc"] or member["market_cutoff_utc"] != manifest["cutoff_utc"]
                or (day, phase, feed) != (market["trade_date"], market["phase"], market["feed"])
                or (day, phase, feed) != (manifest["trade_date"], manifest["phase"], manifest["feed"])):
            raise ValueError("downside cohort differs from the registered market or rule identity")
        if member["status"] not in {"ready", "no_candidates", "unavailable"}:
            raise ValueError("unrecognized downside screening status")
        complete = member["status"] != "unavailable"
        ranks = member["ranked"]
        rows = member["members"]
        if (set(ranks) != set(GROUPS) or any(len(group) != len(set(group)) or any(
            not TICKER_PATTERN.fullmatch(item) or item == "QQQ" for item in group
        ) for group in ranks.values()) or not set(ranks["S2"]) <= set(ranks["S1"]) <= set(ranks["S0"])):
            raise ValueError("invalid nested downside membership")
        if complete:
            expected = {group: [row["symbol"] for row in sorted(rows, key=lambda r: (r["rs60_sic"], r["symbol"]))
                                if group in row["signal_groups"]] for group in GROUPS}
            if (not member["scope"]["complete"] or {row["symbol"] for row in rows} != set(ranks["S0"])
                    or len(rows) != len({row["cik"] for row in rows}) or len(rows) != len(ranks["S0"])
                    or ranks != expected or member["views"] != _views(ranks)
                    or any(len(ranks[group]) != screen["funnel"][f"{group.lower()}_rows"] for group in GROUPS)
                    or [r["symbol"] for r in screen["selected"]] != ranks["S2"][:MAX_SHORT_CANDIDATES]
                    or (member["status"] == "ready") != bool(ranks["S2"])):
                raise ValueError("downside ranks or slot membership differ from the frozen screen")
        elif member["views"] or rows or any(ranks.values()) or screen["selected"]:
            raise ValueError("unavailable downside evidence cannot supply a cash or selected portfolio")
        evidence = {"report_clock_mode": "modeled_history"}
        if recorded_report_root is not None:
            available, evidence = _observed_report_clock(recorded_report_root, snapshot, manifest, market)
        elif market["mode"] == "historical_research":
            available = _time(market["simulated_available_at_utc"])
        else:
            raise ValueError("recorded downside report requires its verified readback receipt")
        venue_clock = session_clock(cutoff - timedelta(microseconds=1), Venue.NYSE_ARCA).window
        last_reaction = timedelta(minutes=max(s["latency_minutes"] for s in SCENARIOS.values()) + 5)
        if (not venue_clock or venue_clock.phase != phase or venue_clock.trade_date.isoformat() != day
                or not cutoff <= available or available + last_reaction > venue_clock.end or (day, phase) in seen):
            raise ValueError("invalid or repeated downside observation date/phase or resolved execution clock")
        seen.add((day, phase))
        manifest_sha, members_sha = _sha(manifest_raw), _sha(member_raw)
        case_id = _sha((manifest_sha + members_sha + evidence.get("publication_receipt_sha256", "")).encode())
        cases.append({"case_id": case_id, "trade_date": day, "phase": phase, "signal_feed": feed,
                      "cutoff_utc": cutoff.isoformat(), "report_available_at": available.isoformat(),
                      "delay_seconds": manifest["clock_delay_seconds"], "scope": member["scope"],
                      "screen_status": member["status"], "reason_codes": member["reason_codes"],
                      "manifest_sha256": manifest_sha, "members_sha256": members_sha,
                      "views": member["views"], "groups": {group: ranks[group][:MAX_SHORT_CANDIDATES] for group in GROUPS},
                      **evidence})
    if not cases:
        raise ValueError("empty downside study")
    data = {"protocol": SESSION_DOWNSIDE_STUDY, "scope": "smoke" if smoke else "fixed_clock",
            "budget": PAPER_BUDGET, "scenarios": SCENARIOS, "assumed_carry": ASSUMED_CARRY,
            "cases": sorted(cases, key=lambda item: (item["cutoff_utc"], item["case_id"]))}
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n").encode()


def settle_session_downside_study(study_raw: bytes, execution_raw: bytes) -> dict:
    study, execution = map(json.loads, (study_raw, execution_raw))
    if (study.get("protocol") != SESSION_DOWNSIDE_STUDY or execution.get("protocol") != SESSION_DOWNSIDE_STUDY
            or execution.get("cohort_sha256") != _sha(study_raw) or study.get("budget") != PAPER_BUDGET
            or study.get("scenarios") != SCENARIOS or study.get("assumed_carry") != ASSUMED_CARRY):
        raise ValueError("downside quote evidence is not bound to the frozen study")
    ledger, daily, paired, gaps = [], [], [], []
    buckets = defaultdict(list)
    for case in study["cases"]:
        day, phase = case["trade_date"], case["phase"]
        if case["screen_status"] == "unavailable":
            gaps.append({"trade_date": day, "phase": phase, "reason_codes": case["reason_codes"]})
            continue
        if case["views"] != _views(case["groups"]):
            raise ValueError("downside study view differs from its frozen members")
        cache = {}
        for scenario, settings in SCENARIOS.items():
            entry, exit = capture_requirements(case, settings)
            seconds = timedelta(minutes=20)
            received = _time(execution["processed_at_utc"])
            mature = exit.end < received - seconds
            records = execution["cases"].get(case["case_id"], {}).get(scenario, {})
            for view, portfolio in case["views"].items():
                slots = portfolio["slot_count"]
                returns = {}
                for group, symbols in portfolio["members"].items():
                    positions = [settle_short_quote_scenario(entry, exit, records.get(name), budget=PAPER_BUDGET / slots,
                                                              slippage_bps=settings["slippage_bps"],
                                                              fee_bps=settings["fee_bps"], quote_cache=cache)
                                 for name in symbols] if mature else []
                    net = defaultdict(float)
                    for symbol, position in zip(symbols, positions):
                        costs = None
                        if position.pnl is not None:
                            held = max(1, (_time(position.exit_at).astimezone(NYSE_TZ).date() -
                                           _time(position.entry_at).astimezone(NYSE_TZ).date()).days) if position.shares else 0
                            costs = {name: (position.dollars_invested or 0) * sum(rates) * held / 365
                                     for name, rates in ASSUMED_CARRY.items()}
                            for cost, charge in costs.items():
                                net[cost] += position.pnl - charge
                        ledger.append({"case_id": case["case_id"], "phase": phase, "trade_date": day,
                                       "scenario": scenario, "view": view, "group": group, "symbol": symbol,
                                       **position.to_dict(), "assumed_carry_usd": costs})
                    unknown = len(symbols) - sum(p.pnl is not None for p in positions)
                    outputs = {cost: (net[cost] / PAPER_BUDGET if slots and mature and not unknown else None)
                               for cost in ASSUMED_CARRY}
                    returns[group] = outputs
                    daily.append({"trade_date": day, "phase": phase, "report_clock_mode": case["report_clock_mode"],
                                  "delay_seconds": case["delay_seconds"], "scenario": scenario, "view": view,
                                  "group": group, "mature": mature, "slots": slots, "members": symbols,
                                  "cash_slots": slots - len(symbols), "unknown": unknown, "returns": outputs})
                for later, prior in (("S1", "S0"), ("S2", "S1"), ("S2", "S0")):
                    if later not in returns or prior not in returns:
                        continue
                    for cost in ASSUMED_CARRY:
                        a, b = returns[later][cost], returns[prior][cost]
                        key = (phase, case["report_clock_mode"], str(case["delay_seconds"]), scenario, view, cost, f"{later}-{prior}")
                        delta = a - b if a is not None and b is not None else None
                        buckets[key].append((day, delta))
    for (phase, clock, delay, scenario, view, cost, pair), values in sorted(buckets.items()):
        dates, actual = zip(*[(day, value) for day, value in values if value is not None]) if any(
            value is not None for _, value in values
        ) else ((), ())
        lo, hi, block = block_interval(np.asarray(actual), pd.Series(dates, dtype="object"), horizon=1)
        paired.append({"phase": phase, "report_clock_mode": clock, "delay_seconds": None if delay == "None" else int(delay),
                       "scenario": scenario, "view": view, "carry": cost, "pair": pair,
                       "paired_dates": list(dates), "unpaired_count": len(values) - len(dates),
                       "bootstrap_95pct": [lo, hi], "block_size": block, **distribution(actual)})
    return {"protocol": SESSION_DOWNSIDE_STUDY, "cohort_sha256": _sha(study_raw), "execution_sha256": _sha(execution_raw),
            "scope": study["scope"], "result_kind": "hypothetical_price_path_with_assumed_costs_not_borrow_verified",
            "borrow_verified_returns": None, "ledger": ledger, "daily": daily, "pairs": paired, "unavailable": gaps}
