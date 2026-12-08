"""Run the frozen historical four-session comparison without a provider client."""

import argparse
from dataclasses import asdict, replace
from datetime import date, timedelta
import gzip
import hashlib
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from time import perf_counter

from ai_value_scanner.config import load_config
from ai_value_scanner.reporting.session import read_session_report, write_session_report
from ai_value_scanner.research.session_baseline import session_config_sha256
from ai_value_scanner.research.session_economics import _require_same_phase_entry, settle_session_portfolios
from ai_value_scanner.research.session_gap_study import (
    continuation, continuation_window, first_synchronized_mark, historical_borrow, outside_discovery, paired_summary,
    settled_discovery_comparisons,
)
from ai_value_scanner.session_calendar import Phase, Venue, trading_windows
from ai_value_scanner.session_capture import load_market_archive
from ai_value_scanner.session_discovery import DEFAULT_THRESHOLDS, WINDOW
from ai_value_scanner.session_replay import _time
from ai_value_scanner.session_selection import build_session_selection, discovery_funnel
if __package__:
    from .audit_session_sip_bars import summarize
else:
    from audit_session_sip_bars import summarize

SOURCE = Path("outputs/session_23h_research")
CONFIG = SOURCE / "fixed_clock_pilot/review-config.json"
EXISTING_COMPARISONS = (
    (SOURCE / "first_sip_fixed_clock", "cohort.json", "first-close", "historical_fixed_clock"),
    (SOURCE / "live_pre_20261207", "recorded-cohort.json", "premarket-first-close", "observed_readback"),
    (SOURCE / "live_pre_20261207", "regular-recorded-cohort.json", "regular-first-close", "observed_readback"),
)


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            result.update(block)
    return result.hexdigest()


def frozen(path: Path | str, files: dict[Path, str]) -> Path:
    resolved = Path(path).resolve()
    if resolved not in files:
        raise ValueError(f"study input not covered by the frozen manifest: {path}")
    return resolved


def save(path: Path, value: dict) -> None:
    from ai_value_scanner.session_cycle import _write

    if path.is_file():
        if json.loads(path.read_bytes()) != value:
            raise ValueError(f"historical output does not match an existing checkpoint: {path}")
    else:
        _write(path, value)


def _packed(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def comparisons(output: Path, files: dict[Path, str]) -> dict:
    report = []
    shadow = []
    for base, cohort_name, stem, clock in EXISTING_COMPARISONS:
        cohort_raw = frozen(base / cohort_name, files).read_bytes()
        execution = gzip.decompress(frozen(base / f"{stem}-execution.json.gz", files).read_bytes())
        recalculated = settle_session_portfolios(cohort_raw, execution)
        original = json.loads(frozen(base / f"{stem}-result.json", files).read_bytes())
        if recalculated != original:
            raise ValueError(f"archived settlement does not reproduce: {base}/{stem}")
        rows = settled_discovery_comparisons(json.loads(cohort_raw), recalculated)
        report.append({"clock": clock, "source": str(base / cohort_name),
                       "rows": rows, "primary_by_date": paired_summary([r for r in rows if r["scenario"] == "primary"])})
        if clock != "observed_readback":
            continue
        cohort = json.loads(cohort_raw)
        original_case, = cohort["cases"]
        candidate_summary = output / f"{original_case['phase']}.json"
        if not candidate_summary.is_file():
            continue
        study_case = json.loads(candidate_summary.read_bytes())
        model = study_case["model_comparison"]
        clock_used = _time(original_case["report_available_at"])
        if not (_time(model["earliest_common_clock"]) <= clock_used
                and study_case["cutoff_utc"] == original_case["cutoff_utc"]
                and study_case["feed"] == original_case["signal_feed"]):
            continue
        _require_same_phase_entry({**original_case, "feed": original_case["signal_feed"]}, clock_used,
                                  clock_label="conservative historical replay")
        pairs = {}
        for version in ("v1", "v2"):
            variant = {**original_case, "groups": {"A": model["A"], "B": model["B"], "C": model[f"C_{version}"]},
                       "report_clock_mode": "conservative_replay_with_original_readback_clock"}
            variant.pop("publication_receipt_sha256", None)
            variant.pop("readback_kind", None)
            variant["case_id"] = hashlib.sha256(_packed(variant)).hexdigest()
            candidate = _packed({**cohort, "scope": "paired_historical_replay_with_original_clock", "cases": [variant]})
            preserved = json.loads(execution)
            previous = preserved["cases"][original_case["case_id"]]
            rebound = _packed({**preserved, "cohort_sha256": hashlib.sha256(candidate).hexdigest(),
                               "cases": {variant["case_id"]: previous}})
            result = settle_session_portfolios(candidate, rebound)
            pairs[version] = settled_discovery_comparisons(json.loads(candidate), result)
        deltas = [{"scenario": left["scenario"], "C_v2_minus_C_v1": right["returns"]["C"] - left["returns"]["C"]
                   if left["returns"]["C"] is not None and right["returns"]["C"] is not None else None}
                  for left, right in zip(pairs["v1"], pairs["v2"], strict=True)]
        shadow.append({"phase": original_case["phase"], "trade_date": original_case["trade_date"],
                       "execution_sha256": hashlib.sha256(execution).hexdigest(),
                       "earliest_common_clock": model["earliest_common_clock"],
                       "conservative_clock": clock_used.isoformat(), "v2_vs_v1": deltas, **pairs})
    return {"cases": report, "historical_candidate_comparisons_at_conservative_common_clock": shadow}


def daily_sensitivity(files: dict[Path, str]) -> dict:
    root = SOURCE / "research_handoff_20261208"
    witness = json.loads(frozen(root / "late-input-witness.json", files).read_bytes())
    bars_path = frozen(root / "bars-provider-response.json", files)
    auction_path = frozen(root / "auctions-provider-response.json", files)
    if any(digest(path) != witness["requests"][key]["response_sha256"]
           for path, key in ((bars_path, "bars"), (auction_path, "auctions"))):
        raise ValueError("late daily evidence does not match its acquisition witness")
    response = json.loads(bars_path.read_bytes())
    bars = response["bars"]
    day = date.fromisoformat(witness["session"])
    symbols = witness["symbols"]
    thresholds = {"min_price": 1.0, "min_dollar_volume": 2_000_000.0}
    initial = summarize(day, symbols, bars, thresholds)
    flips = {}
    for change in (-20, -10, -5, 5, 10, 20):
        shifted = {name: [{**bar, "v": int(bar["v"] * (100 + change) / 100)} for bar in rows]
                   for name, rows in bars.items()}
        results = summarize(day, symbols, shifted, thresholds)
        flips[str(change)] = [name for name in symbols if initial[name]["eligible"] != results[name]["eligible"]]
    return {"trade_date": day.isoformat(), "observed_version_count_for_fixed_scope": 1, "observed_revisions": None,
            "scope": symbols, "volume_counterfactual_flips": flips, "eligibility_at_late_observation": {
                name: row["eligible"] for name, row in initial.items()},
            "auction_comparison": "use source-verified listing-venue matches in acceptance-ledger.json"}


def wide_capture_check(files: dict[Path, str]) -> dict:
    from ai_value_scanner.session_capture import read_market_slice

    root = SOURCE / "wide_sip_20261207/full"
    measurement = json.loads(frozen(root / "measurements.json", files).read_bytes())
    shard_paths = [frozen(path, files) for path in sorted(root.glob("shard-*.json"))]
    shards = [read_market_slice(path, expected_sha256=files[path], retain_events=False) for path in shard_paths]
    if (not shards or len({(row.start, row.end, row.identity) for row in shards}) != 1
            or sum(len(row.quotes) for row in shards) != len({name for row in shards for name in row.quotes})):
        raise ValueError("wide window includes conflicting symbol or clock identities")
    return {"window": [shards[0].start.isoformat(), shards[0].end.isoformat()],
            "scope": measurement["scope_limitation"],
            "requested": sum(len(row.quotes) for row in shards),
            "with_quotes": sum(row.quotes_symbols for row in shards),
            "with_trades": sum(row.trades_symbols for row in shards),
            "with_both": sum(row.both_symbols for row in shards),
            "quote_rows": sum(row.quote_rows for row in shards), "trade_rows": sum(row.trade_rows for row in shards)}


def recovery_check(case, config, output: Path, files) -> dict:
    original = frozen(case["market"], files)
    inputs = frozen(case["cross_section"], files)
    observed = json.loads((output / "pre_market.json").read_bytes())
    saved = Path(observed["snapshots"]["v2"])
    latest = output / "reports" / "latest_sip_pre_market_replay_session_discovery_v2.json"
    before = digest(latest)
    source = json.loads(original.read_bytes())
    missing, *others = [original.parent / row["file"] for row in source["shards"]]
    with TemporaryDirectory(dir=output) as temp:
        temporary = Path(temp)
        for path in (original, *others):
            copyfile(path, temporary / path.name)
        archive = temporary / original.name
        kwargs = {"delay_seconds": 0, "capture_clock": True, "discovery_version": "v2", "include_observations": True}
        try:
            build_session_selection(archive, inputs, config, **kwargs)
        except FileNotFoundError as exc:
            if Path(exc.filename).name != missing.name:
                raise
        else:
            raise ValueError("partial session evidence incorrectly produced a new decision")
        copyfile(missing, temporary / missing.name)
        resumed = build_session_selection(archive, inputs, config, **kwargs)
    if (digest(latest) != before or resumed.market != json.loads((saved / "market.json").read_bytes())
            or resumed.trigger_history != json.loads((saved / "trigger_history.json").read_bytes())):
        raise ValueError("session archive recovery changed previously verified evidence")
    return {"missing_fragment_was_rejected": missing.name, "restored_source_sha256": resumed.market["input_sha256"],
            "market_and_trigger_history_match": True, "previous_pointer_unchanged": True}


def opening_target_quotes(cases, files, *, start, end, feed, identities) -> dict:
    """Resolve the regular-open archive from its verified target window and share IDs."""
    located = {}
    for case in cases.values():
        if case["phase"] != "regular" or not start < _time(case["cutoff_utc"]):
            continue
        path = frozen(case["market"], files)
        history = json.loads(path.read_bytes())["history"]
        if (history["feed"] != feed or _time(history["start"]) != start or _time(history["end"]) < end
                or history.get("sampling_mode", "continuous_phase_prefix") != "continuous_phase_prefix"):
            continue
        _, archive = load_market_archive(path)
        if "QQQ" not in archive["quotes"]:
            continue
        for name, rows in archive["quotes"].items():
            if identities.get(name) and identities[name] == archive["history"].get("security_ids", {}).get(name):
                located.setdefault(name, (rows, archive["quotes"]["QQQ"]))
        if identities.keys() <= located.keys():
            break
    return located


def continuation_report(phase, selection, observations, spec, candidate_clock, identities, files):
    day = date.fromisoformat(selection.market["trade_date"])
    start, end = continuation_window(day, phase)
    horizon = _time(spec["historical_cutoff_utc"])
    input_locators = {}
    if end <= horizon and any(row["v2"][0] in {"confirmed", "research_lead"} for row in observations):
        feed = selection.market["feed"]
        if phase != "regular":
            input_locators = opening_target_quotes(spec["cases"], files, start=start, end=end,
                                                   feed=feed, identities=identities)
        elif feed == "sip":
            path = frozen(SOURCE / "live_pre_20261207" / "regular-first-close-execution.json.gz", files)
            case, = json.loads(gzip.decompress(path.read_bytes()))["cases"].values()
            exits = {name: item.get("exit") for name, item in case["primary"].items()}
            qqq = exits.get("QQQ") or {}
            if (qqq.get("complete") and _time(qqq["start"]) == start
                    and _time(qqq["end"]) == end and qqq["feed"] == feed):
                input_locators = {name: (item["quotes"], exits["QQQ"]["quotes"])
                                  for name, item in exits.items() if item and item["complete"]
                                  and _time(item["start"]) == start and _time(item["end"]) == end
                                  and item["feed"] == feed}
    by_symbol = {}
    for row in observations:
        by_symbol.setdefault(row["symbol"], []).append(row)
    rows = []
    for symbol, records in sorted(by_symbol.items()):
        first = next((row for row in records if row["v2"][0] in {"confirmed", "research_lead"}), None)
        if first is None:
            continue
        # Report confirmation when present, and leave cold-start leads visible separately.
        signal = next((row for row in records if row["v2"][0] == "confirmed"), first)
        state, side = signal["v2"]
        kind = signal["selected_anchor"]
        interval = signal["price_intervals"].get(kind)
        visible = max(_time(signal["available_at_utc"]), candidate_clock)
        if not interval or visible >= start or end > horizon or symbol not in input_locators:
            reason = ("insufficient_signal_prices" if not interval else "target_precedes_visibility" if visible >= start
                      else "target_not_mature_at_cutoff" if end > horizon else "target_quote_evidence_missing")
            rows.append({"symbol": symbol, "state": state, "reason": reason, "target_start_utc": start.isoformat()})
            continue
        target = first_synchronized_mark(*input_locators[symbol], start, end)
        expected = []
        path_day = day
        while path_day <= start.date():
            for part in trading_windows(path_day, Venue.NYSE_ARCA):
                if part.phase == Phase.MAINTENANCE:
                    continue
                edge = part.start + WINDOW
                while edge <= part.end and edge <= start:
                    if edge > visible:
                        expected.append(edge)
                    edge += WINDOW
            path_day += timedelta(days=1)
        path_by_time = {_time(row["cutoff_utc"]): row["price_intervals"].get(kind) for row in records}
        path = [point["final_prices"] if (point := path_by_time.get(edge)) and all(
                    _time(t) >= visible for t in point["final_quote_times_utc"]) else None for edge in expected]
        rows.append({"symbol": symbol, "state": state, "target_start_utc": start.isoformat(),
                     "reason": "priced" if target else "target_synchronized_quote_missing",
                     **continuation(side=side, anchor=interval["anchor_prices"], confirmed=interval["final_prices"],
                                    target=target, path=path, expected_windows=len(expected))})
    measured = [row["continues"] for row in rows if row["state"] == "confirmed" and row.get("continues") is not None]
    return {"rows": rows, "confirmed_priced": len(measured), "confirmed_continued": sum(measured),
            "continuation_rate": sum(measured) / len(measured) if measured else None}


def assess_phase(case, config, output: Path, *, spec, verify_inputs: dict) -> dict:
    market, inputs = frozen(case["market"], verify_inputs), frozen(case["cross_section"], verify_inputs)
    prior = frozen(case["prior_market"], verify_inputs) if case.get("prior_market") else None
    original = case.get("original_snapshot")
    old = json.loads(frozen(Path(original) / "run_manifest.json", verify_inputs).read_bytes()) if original else None
    started = perf_counter()
    selection_args = {"delay_seconds": 0 if original else 1200, "capture_clock": bool(original)}
    left = build_session_selection(market, inputs, config, **selection_args)
    right = build_session_selection(
        market, inputs, config, **selection_args, discovery_version="v2",
        prior_market_path=prior, include_observations=True,
    )
    selected_at = perf_counter()
    baseline = [decision.symbol for decision in left.shortlist]
    candidate = [decision.symbol for decision in right.shortlist]
    section = json.loads(inputs.read_bytes())
    common_clock = max(
        _time(case["cutoff_utc"]) + 4 * WINDOW,
        _time(right.market["available_at_utc"]),
        _time(section["evidence_collected_at_utc"]) if original else _time(right.market["available_at_utc"]),
    )
    borrow = historical_borrow(section.get("historical_borrow_evidence", []), section["universe"]["symbols"],
                               common_clock, brokerage=section.get("historical_borrow_brokerage"))
    if old and baseline != old["shortlist"]:
        raise ValueError(f"v1 shortlist differs from its historical archive: {market}")
    snapshots = {}
    for version, selected in (("v1", left), ("v2", right)):
        snapshots[version] = str(write_session_report(
            output / "reports", selected, config_sha256=session_config_sha256(config), offline_replay=True,
        ))
        read_session_report(Path(snapshots[version]))
    wrote_at = perf_counter()
    decisions = right.trigger_history or {}
    if right.market["sampling_mode"] == "continuous_phase_prefix" and decisions.get("status") != "ready":
        raise ValueError("continuous study input has no verified observation trace")
    observations = decisions.get("observations", [])
    findings = outside_discovery(observations, right.origins)

    def baseline_view(rows):
        return [(row["symbol"], row["cutoff_utc"], row["price_intervals"], row["v1"]) for row in rows]

    fixed_baseline = baseline_view(observations)
    leads = [
        {"symbol": row["symbol"], "origin": right.origins.get(row["symbol"]),
         "state": row["state"], "reason": row["reason"], "direction": row["direction"],
         "opening_gap": row["opening_gap"], "admission": right.admission.get(row["symbol"])}
        for row in right.market["rows"] if row["state"] in {"confirmed", "research_lead"}
    ]
    experiments = []
    for key, value in (item for item in spec["sensitivity"] if item is not None):
        chosen = replace(DEFAULT_THRESHOLDS, **{key: value})
        variant = build_session_selection(
            market, inputs, config, **selection_args, discovery_version="v2",
            prior_market_path=prior, thresholds=chosen, include_observations=True,
        )
        variant_rows = (variant.trigger_history or {}).get("observations", [])
        if baseline_view(variant_rows) != fixed_baseline or variant.origins != right.origins:
            raise ValueError("threshold sweep changed the frozen event universe or v1 baseline")
        experiments.append({
            "thresholds": asdict(chosen), "funnel": discovery_funnel(variant),
            "detection": outside_discovery(variant_rows, variant.origins),
        })
    report = {
        "phase": case["phase"], "trade_date": right.market["trade_date"], "feed": right.market["feed"],
        "original_classification": case["acceptance_classification"],
        "signal_clock_mode": "recorded_inputs_replay" if original else "historical_delay_model",
        "cutoff_utc": case["cutoff_utc"], "market_ready_at_utc": right.market["available_at_utc"],
        "original_verified_readable_at_utc": case.get("available_at_utc"), "snapshots": snapshots,
        "old_top15": baseline, "new_top15": candidate,
        "outside_additions_over_rerank": sorted(set(candidate) - {d.symbol for d in right.repriced_baseline}),
        "changed_by_v2_discovery": sorted(set(candidate) - set(baseline)),
        "model_comparison": {"status": "no_frozen_common_clock_trade_windows", "A": list(right.baseline_symbols),
                             "B": [d.symbol for d in right.repriced_baseline], "C_v1": baseline, "C_v2": candidate,
                             "earliest_common_clock": common_clock.isoformat()},
        "funnel": discovery_funnel(right), "leads": leads, "detection": findings,
        "window_trace_status": decisions.get("status"),
        "continuation": continuation_report(
            case["phase"], right, observations, spec, common_clock,
            {row["symbol"]: section["universe"]["symbols"].get(row["symbol"], {}).get("security_id")
             for row in right.market["rows"]},
            verify_inputs,
        ),
        "scope": {"quoted_symbols": sum(row["current_quote"] is not None for row in right.market["rows"]),
                  "scored_symbols": len(right.decisions), "observed_symbols": len(right.market["rows"])},
        "cutoff_to_original_readback_seconds": (_time(case["available_at_utc"]) - _time(case["cutoff_utc"])).total_seconds()
        if original else None,
        "short_scope": right.downside_scope, "short_status": right.short_research.status,
        "borrow": {"status": "historical_locates_available" if borrow else "historical_locates_unavailable",
                   "borrow_verified_count": sum(record["shortable"] for record in borrow.values()),
                   "matched_borrow_records": len(borrow),
                   "execution_returns_with_borrow": None},
        "topic_scope": (right.session_topics or {}).get("scope"), "sensitivity": experiments,
        "same_historical_market": left.market["input_sha256"] == right.market["input_sha256"],
    }
    timing = {"read_enrichment_and_select_both_seconds": round(selected_at - started, 3),
              "render_write_readback_both_seconds": round(wrote_at - selected_at, 3),
              "diagnostics_seconds": round(perf_counter() - wrote_at, 3)}
    return report, timing


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--phase", action="append", help="Run a subset of frozen case phases")
    args = parser.parse_args()
    manifest = args.frozen_root / "inputs.json"
    spec_path = args.frozen_root / "run_spec.json"
    spec = json.loads(spec_path.read_bytes())
    files = {}
    for name, expected in json.loads(manifest.read_bytes())["file_sha256"].items():
        path = Path(name).resolve()
        if path in files and files[path] != expected:
            raise ValueError(f"conflicting frozen input identities: {path}")
        if digest(path) != expected:
            raise ValueError(f"frozen input identity mismatch: {path}")
        files[path] = expected
    config_path = frozen(CONFIG, files)
    for case in spec["cases"].values():
        frozen(case["market"], files)
        frozen(case["cross_section"], files)
        if case.get("prior_market"):
            frozen(case["prior_market"], files)
        if case.get("original_snapshot"):
            frozen(Path(case["original_snapshot"]) / "run_manifest.json", files)
    if "decisions" in args.output.resolve().parts or args.output.resolve().is_relative_to(SOURCE.resolve()):
        parser.error("choose a separate research output directory")
    args.output.mkdir(parents=True, exist_ok=True)
    import ai_value_scanner.reporting.session as reporting

    save(args.output / "identity.json", {"input_sha256": digest(manifest), "run_spec_sha256": digest(spec_path),
                                        "source_sha256": reporting._source_digest(),
                                        "runner_sha256": digest(Path(__file__)), "config_sha256": files[config_path]})
    config = load_config(str(config_path))
    for phase in args.phase or sorted(spec["cases"]):
        started = perf_counter()
        output = args.output / f"{phase}.json"
        if not output.exists():
            result, timing = assess_phase(spec["cases"][phase], config, args.output, spec=spec,
                                          verify_inputs=files)
            print(f"{phase} historical report and diagnostics in {perf_counter() - started:.1f}s", flush=True)
            save(output, result)
            if not (args.output / f"{phase}-timing.json").exists():
                save(args.output / f"{phase}-timing.json", timing)
        else:
            case = json.loads(output.read_bytes())
            for path in case["snapshots"].values():
                read_session_report(Path(path))
            print(f"{phase} reused", flush=True)
    if all((args.output / f"{phase}.json").is_file() for phase in spec["cases"]):
        save(args.output / "settled-comparisons.json", comparisons(args.output, files))
        save(args.output / "daily-sensitivity.json", daily_sensitivity(files))
        save(args.output / "wide-capture.json", wide_capture_check(files))
        if not (args.output / "recovery.json").exists():
            save(args.output / "recovery.json", recovery_check(spec["cases"]["pre_market"], config, args.output, files))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
