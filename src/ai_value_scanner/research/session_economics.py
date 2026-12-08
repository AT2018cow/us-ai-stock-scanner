"""Freeze A/B/C membership first, then settle quote-based paired outcomes."""

import hashlib
import json
from collections import Counter, defaultdict
from datetime import date, time, timedelta
from pathlib import Path
from statistics import median

import numpy as np
import pandas as pd

from ..decision.discovery import TICKER_PATTERN
from ..market_calendar import NYSE_TZ
from ..session_calendar import Venue, session_clock
from ..session_replay import _time
from ..session_selection import SESSION_SELECTION_VERSION
from .session_baseline import FROZEN_DATASET_SCOPES, RESEARCH_SCOPES, validate_research_baseline
from .session_execution import WAIT, execution_windows, settle_position
from .swing_statistics import distribution
from .top15_backtest import block_interval

PROTOCOL = "session_abc_top15_v1"
SCOPE_PLAN_VERSION = "session_abc_scope_v1"
MAIN_CLOCK = {"overnight": time(23), "pre_market": time(8, 30), "regular": time(12), "post_market": time(17)}
PAPER_BUDGET = 10_000
SCENARIOS = {
    "primary": {"latency_minutes": 5, "slippage_bps": 2.0, "fee_bps": 0.0},
    "stress": {"latency_minutes": 10, "slippage_bps": 4.0, "fee_bps": 0.0},
}
PAIRS = (("B", "A"), ("C", "B"), ("C", "A"))
DISCOVERY_SCOPES = ("outside_shortlist", "official_pool", "outside_official_pool")
DISCOVERY_PAIRS = (("F", "D"), ("F", "E"), ("D", "E"), ("F", "QQQ"))


def comparison_pairs(mode: str, discovery_scope: str) -> tuple:
    if discovery_scope:
        return DISCOVERY_PAIRS
    if mode in FROZEN_DATASET_SCOPES.values():
        return (("B", "A"), ("B", "QQQ"))
    return (*PAIRS, ("C", "QQQ"))


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pack(value: dict) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def _require_same_phase_entry(manifest: dict, available, *, clock_label: str) -> None:
    cutoff = _time(manifest["cutoff_utc"])
    venue = Venue.BOATS if manifest["feed"] == "boats" else Venue.NYSE_ARCA
    window = session_clock(cutoff - timedelta(microseconds=1), venue).window
    reaction = timedelta(minutes=max(scenario["latency_minutes"] for scenario in SCENARIOS.values()))
    if (not window or window.phase != manifest["phase"] or window.trade_date.isoformat() != manifest["trade_date"]
            or available < cutoff or available + reaction + WAIT > window.end):
        raise ValueError(f"{clock_label} report is too late or invalid for the same-phase primary and stress entry windows")


def _observed_report_clock(root: Path, snapshot: Path, manifest: dict, market: dict) -> tuple:
    from ..reporting.session import read_session_publication_receipt

    if (manifest.get("clock_mode") != "recorded_capture" or market.get("mode") != "recorded_capture"
            or manifest["clock_delay_seconds"] is not None or market.get("simulated_available_at_utc") is not None
            or any(market.get(k) != manifest[k] for k in ("feed", "phase", "trade_date", "cutoff_utc"))):
        raise ValueError(f"observed settlement requires the matching recorded capture report: {snapshot}")
    try:
        receipt = read_session_publication_receipt(root, snapshot)
    except FileNotFoundError as exc:
        raise ValueError(f"no verified publication receipt for {snapshot}") from exc
    cutoff = _time(manifest["cutoff_utc"])
    available = _time(receipt["verified_readable_at_utc"])
    if not cutoff <= _time(market["available_at_utc"]) <= available:
        raise ValueError("verified publication precedes receipt of the complete market input")
    _require_same_phase_entry(manifest, available, clock_label="observed")
    return available, {
        "report_clock_mode": "observed_readback", "publication_receipt_sha256": receipt["receipt_sha256"],
        "readback_kind": receipt["readback_kind"], "observed_report_lag_seconds": (available - cutoff).total_seconds(),
    }


def freeze_session_portfolios(
    snapshots: list[Path], *, smoke: bool, discovery_scope: str | None = None, recorded_report_root: Path | None = None,
) -> bytes:
    """Accept verified session manifests only. No execution data is read here."""
    if discovery_scope == "all":
        studies = [json.loads(freeze_session_portfolios(
            snapshots, smoke=smoke, discovery_scope=scope, recorded_report_root=recorded_report_root))
                   for scope in DISCOVERY_SCOPES]
        merged = {**studies[0], "cases": sorted((case for study in studies for case in study["cases"]),
                                               key=lambda case: (case["cutoff_utc"], case["discovery_scope"]))}
        return _pack(merged)
    cases, keys = [], set()
    for snapshot in snapshots:
        raw = (snapshot / "run_manifest.json").read_bytes()
        manifest = json.loads(raw)
        if manifest.get("contract") != SESSION_SELECTION_VERSION or not manifest.get("baseline_trade_date"):
            raise ValueError(f"missing session or official baseline evidence: {snapshot}")
        phase, day = manifest["phase"], manifest["trade_date"]
        feed, delay = manifest["feed"], manifest["clock_delay_seconds"]
        cutoff = _time(manifest["cutoff_utc"])
        actual_time = cutoff.astimezone(NYSE_TZ).time()
        if phase not in MAIN_CLOCK or feed not in {"sip", "boats"}:
            raise ValueError(f"unsupported session regime: {snapshot}")
        if not smoke and actual_time != MAIN_CLOCK[phase]:
            raise ValueError(f"cutoff must be {MAIN_CLOCK[phase].isoformat()} ET for {phase}")
        coverage_data = (snapshot / "coverage.json").read_bytes()
        if _digest(coverage_data) != manifest["files_sha256"].get("coverage.json"):
            raise ValueError(f"invalid coverage evidence: {snapshot}")
        coverage = json.loads(coverage_data)["coverage"]
        names = {
            "A": manifest["official_comparison_members"],
            "B": manifest["repriced_comparison_members"],
            "C": manifest["shortlist"],
        }
        frozen_reference = manifest["universe_mode"] in FROZEN_DATASET_SCOPES.values()
        if frozen_reference:
            if discovery_scope is not None or names.pop("C") != names["B"]:
                raise ValueError("frozen daily dataset scopes do not measure outside-pool discovery")
        cap = manifest["attention_cap"]
        discovery_metadata = {}
        if discovery_scope is not None:
            if discovery_scope not in DISCOVERY_SCOPES:
                raise ValueError("unknown discovery comparison scope")
            raw_controls = (snapshot / "discovery_comparison.json").read_bytes()
            if _digest(raw_controls) != manifest["files_sha256"].get("discovery_comparison.json"):
                raise ValueError("discovery comparison identity mismatch")
            controls = json.loads(raw_controls)[discovery_scope]
            names, cap = controls["groups"], 5
            observed = controls["observed_candidates"]
            if (set(names) != {"D", "E", "F"} or len(set(observed)) != len(observed)
                    or any(not set(group).issubset(observed) for group in names.values())
                    or not set(controls["research_leads_up"]).issubset(observed)
                    or not 0 <= controls["prior_quality_coverage"] <= len(observed)
                    or set(observed).intersection(manifest["official_comparison_members"])):
                raise ValueError("discovery control contains invalid candidates or coverage")
            discovery_metadata = {"discovery_scope": discovery_scope, "observable_count": len(observed),
                                  "prior_quality_coverage": controls["prior_quality_coverage"],
                                  "unconfirmed_up_count": len(controls["research_leads_up"])}
        for group in names.values():
            if (len(group) > cap or len(group) != len(set(group))
                    or any(not TICKER_PATTERN.fullmatch(symbol) or symbol == "QQQ" for symbol in group)):
                raise ValueError(f"invalid portfolio membership: {snapshot}")
        market_data = (snapshot / "market.json").read_bytes()
        if _digest(market_data) != manifest["files_sha256"].get("market.json"):
            raise ValueError(f"invalid quote decision evidence: {snapshot}")
        market = json.loads(market_data)
        clock_evidence = {}
        if recorded_report_root is not None:
            available, clock_evidence = _observed_report_clock(recorded_report_root, snapshot, manifest, market)
        elif market.get("mode") == "historical_research":
            available = _time(market["simulated_available_at_utc"])
            _require_same_phase_entry(manifest, available, clock_label="historical")
        else:
            raise ValueError(f"recorded capture has no simulated report clock: {snapshot}")
        baseline_evidence = manifest.get("baseline_evidence")
        if manifest["universe_mode"] in RESEARCH_SCOPES:
            if recorded_report_root is not None or not manifest.get("scope_plan_sha256"):
                raise ValueError("reconstructed comparison requires the predeclared historical scope")
            validate_research_baseline(baseline_evidence, scope=manifest["universe_mode"], asof=available)
            if frozen_reference and (
                baseline_evidence.get("effective_config_sha256") != manifest.get("config_sha256")
                or baseline_evidence["signal_date"] != manifest["baseline_trade_date"]
            ):
                raise ValueError("frozen dataset reference config or date differs from the selection")
        elif baseline_evidence is not None:
            raise ValueError("reconstructed comparison evidence cannot be used in an ordinary cohort")
        sampling = market.get("sampling_mode")
        if sampling is not None and sampling not in {"fixed_clock_anchor_and_tail", "continuous_phase_prefix"}:
            raise ValueError(f"unknown market sampling mode: {snapshot}")
        if manifest.get("sampling_mode") != sampling:
            raise ValueError(f"manifest sampling mismatch: {snapshot}")
        scope_identity = market.get("scope_plan_sha256")
        if manifest.get("scope_plan_sha256") != scope_identity:
            raise ValueError(f"manifest scope mismatch: {snapshot}")
        key = (day, phase, feed, delay, manifest["universe_mode"], sampling)
        if key in keys:
            raise ValueError(f"more than one selection at the same daily evaluation key: {key}")
        keys.add(key)
        if available < cutoff:
            raise ValueError("a report cannot be published before its cutoff")
        case_identity = raw if discovery_scope is None else raw + discovery_scope.encode()
        if clock_evidence:
            case_identity += clock_evidence["publication_receipt_sha256"].encode()
        case = {
            "case_id": _digest(case_identity),
            "trade_date": day, "phase": phase, "signal_feed": feed,
            "delay_seconds": delay, "universe_mode": manifest["universe_mode"], "cutoff_utc": cutoff.isoformat(),
            "report_available_at": available.isoformat(), "cap": cap, "groups": names,
            "coverage": dict(Counter(coverage.values())),
            "official_members_with_session_score": sum(
                coverage.get(s) == "scored" for s in manifest["official_comparison_members"]),
            **({"sampling_mode": sampling} if sampling is not None else {}),
            **({"baseline_evidence": baseline_evidence} if baseline_evidence is not None else {}),
            **({"baseline_regime": baseline_evidence["baseline_regime"]} if frozen_reference else {}),
            **discovery_metadata, **clock_evidence,
        }
        if scope_identity is not None:
            case["scope_plan_sha256"] = scope_identity
            case["coverage_by_official_member"] = {
                s: coverage.get(s, "not_in_session_scope") for s in manifest["official_comparison_members"]
            }
        cases.append(case)
    if not cases:
        raise ValueError("empty session research")
    scopes = ("engineering_smoke", "fixed_clock") if recorded_report_root is None else (
        "observed_capture_smoke", "observed_capture_fixed_clock")
    return _pack({"protocol": PROTOCOL, "scope": scopes[not smoke],
                  "budget": PAPER_BUDGET, "scenarios": SCENARIOS,
                  "cases": sorted(cases, key=lambda case: (case["cutoff_utc"], case["case_id"]))})


def capture_requirements(case: dict, scenario: dict):
    return execution_windows(date.fromisoformat(case["trade_date"]), _time(case["report_available_at"]),
                             entry_feed=case["signal_feed"], latency_minutes=scenario["latency_minutes"])


def _settle_case(case: dict, execution: dict, scenarios: dict, budget: float) -> tuple[list, list]:
    ledger, portfolio = [], []
    for name, scenario in scenarios.items():
        entry, exit = capture_requirements(case, scenario)
        records = execution.get(name, {})
        groups = {**case["groups"], "QQQ": ["QQQ"]}
        discovery_additions = set(groups.get("C", ())) - set(groups.get("B", ()))
        for group, members in groups.items():
            cap = 1 if group == "QQQ" else case["cap"]
            outcomes = []
            for symbol in members:
                result = settle_position(
                    entry, exit, records.get(symbol), budget=budget / cap,
                    slippage_bps=scenario["slippage_bps"], fee_bps=scenario["fee_bps"],
                )
                outcomes.append(result)
                ledger.append({"case_id": case["case_id"], "trade_date": case["trade_date"], "scenario": name,
                               "group": group, "symbol": symbol,
                               "added_by_discovery_comparison": group == "C" and symbol in discovery_additions,
                               **result.to_dict()})
            unknown = sum(outcome.pnl is None for outcome in outcomes)
            known = sum(o.pnl for o in outcomes if o.pnl is not None)
            additions = [outcome.pnl for symbol, outcome in zip(members, outcomes)
                         if group == "C" and symbol in discovery_additions]
            portfolio.append({
                "case_id": case["case_id"], "trade_date": case["trade_date"], "phase": case["phase"],
                "signal_feed": case["signal_feed"], "delay_seconds": case["delay_seconds"],
                "universe_mode": case["universe_mode"], "scenario": name, "group": group,
                **({"sampling_mode": case["sampling_mode"]} if "sampling_mode" in case else {}),
                **({"baseline_regime": case["baseline_regime"]} if "baseline_regime" in case else {}),
                **({"official_members_with_session_score": case["official_members_with_session_score"],
                    "official_baseline_member_count": len(case["groups"]["A"])}
                   if "scope_plan_sha256" in case and "A" in case["groups"] else {}),
                **({key: case[key] for key in ("discovery_scope", "observable_count", "prior_quality_coverage",
                                              "unconfirmed_up_count")} if "discovery_scope" in case else {}),
                "return": None if unknown else known / budget,
                "funding_ratio": sum(o.dollars_invested or 0 for o in outcomes) / budget,
                "funding_incomplete": any(o.dollars_invested is None for o in outcomes),
                "cash_slots": cap - len(members), "unknown_outcomes": unknown,
                "unfilled": sum(outcome.status == "unfilled" for outcome in outcomes),
                "partial_entries": sum(outcome.status == "entry_partial" for outcome in outcomes),
                "discovery_additions": len(additions) if group == "C" else None,
                "discovery_addition_pnl_as_return": (
                    None if group != "C" or any(pnl is None for pnl in additions) else sum(additions) / budget
                ),
            })
    return ledger, portfolio


def _report(cohorts: list[dict]) -> list[dict]:
    regimes = defaultdict(lambda: defaultdict(dict))
    for row in cohorts:
        key = (*(row[k] for k in ("phase", "signal_feed", "delay_seconds", "universe_mode")),
               row.get("sampling_mode", ""), row["scenario"], row.get("discovery_scope", ""),
               row.get("baseline_regime", ""))
        regimes[key][row["trade_date"]][row["group"]] = row
    summaries = []
    for (phase, feed, delay, mode, sampling, scenario, discovery_scope, baseline_regime), by_date in sorted(regimes.items()):
        for later, prior in comparison_pairs(mode, discovery_scope):
            def quality_comparable(groups):
                quality = groups.get("E")
                return not quality or "E" not in (later, prior) or bool(quality["prior_quality_coverage"])

            pairs = [(day, groups[later]["return"] - groups[prior]["return"]) for day, groups in sorted(by_date.items())
                     if groups[later]["return"] is not None and groups[prior]["return"] is not None
                     and quality_comparable(groups)]
            dates, values = [day for day, _ in pairs], [value for _, value in pairs]
            lo, hi, block = block_interval(np.asarray(values), pd.Series(dates, dtype="object"), horizon=1)
            summaries.append({
                "phase": phase, "feed": feed, "delay_seconds": delay, "universe_mode": mode,
                **({"sampling_mode": sampling} if sampling else {}),
                **({"baseline_regime": baseline_regime} if baseline_regime else {}),
                **({"discovery_scope": discovery_scope, "unobserved_prior_quality_days": sum(
                    not groups["E"]["prior_quality_coverage"] for groups in by_date.values()
                )} if discovery_scope else {}),
                "scenario": scenario, "pair": f"{later}-{prior}", "date_count": len(by_date),
                "paired_dates": dates, "unknown_pair_days": len(by_date) - len(dates),
                **distribution(values), "median": median(values) if values else None,
                "block_size": block, "bootstrap_95pct": [lo, hi],
                "mean_funding_ratio_later": (sum(by_date[day][later]["funding_ratio"] for day in dates) / len(dates)
                                             if dates else None),
                "mean_funding_ratio_prior": (sum(by_date[day][prior]["funding_ratio"] for day in dates) / len(dates)
                                             if dates else None),
                "mean_without_max_day": ((sum(values) - max(values)) / (len(values) - 1)) if len(values) > 1 else None,
            })
    return summaries


def settle_session_portfolios(cohort_bytes: bytes, execution_bytes: bytes) -> dict:
    cohort, execution = map(json.loads, (cohort_bytes, execution_bytes))
    if (cohort.get("protocol") != PROTOCOL or execution.get("protocol") != PROTOCOL
            or execution.get("cohort_sha256") != _digest(cohort_bytes)):
        raise ValueError("execution evidence is not bound to this frozen cohort")
    if cohort.get("scenarios") != SCENARIOS or cohort.get("budget") != PAPER_BUDGET:
        raise ValueError("cohort changed the registered execution protocol")
    ledger, daily = [], []
    for case in cohort["cases"]:
        rows, results = _settle_case(case, execution["cases"].get(case["case_id"], {}), SCENARIOS, PAPER_BUDGET)
        ledger.extend(rows)
        daily.extend(results)
    return {"protocol": PROTOCOL, "scope": cohort["scope"], "cohort_sha256": _digest(cohort_bytes),
            "execution_sha256": _digest(execution_bytes), "ledger": ledger, "daily": daily, "pairs": _report(daily)}
