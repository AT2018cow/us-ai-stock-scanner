"""Read-only attribution of a frozen portfolio and its settled research ledger."""

from collections import Counter, defaultdict
from hashlib import sha256
from math import fsum, isclose, isfinite
import json
from statistics import mean

from ..session_replay import _time
from .session_economics import PAPER_BUDGET, PROTOCOL, SCENARIOS, comparison_pairs
from .session_horizons import DATA_DELAY, ENTRY_MODES, HORIZONS, VERSION as HORIZON_VERSION, plan_windows, read_cohort
from .swing_statistics import distribution

ATTRIBUTION_VERSION = "session_fixed_slot_attribution_v1"


def _sha(raw):
    return sha256(raw).hexdigest()


def _key(row):
    return (row["case_id"], row["scenario"], row.get("horizon", "first_close"), row.get("entry_mode", "at_signal"))


def _amount(value, *, absent=False):
    if absent and value is None:
        return None
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("nonfinite or missing settlement amount")
    return float(value)


def _books(cohort, result):
    by_case = {c["case_id"]: c for c in cohort["cases"]}
    if len(by_case) != len(cohort["cases"]):
        raise ValueError("duplicate frozen case")
    horizons = result.get("horizons", []) if result["protocol"] == HORIZON_VERSION else ["first_close"]
    entry_modes = result.get("entry_modes", []) if result["protocol"] == HORIZON_VERSION else ["at_signal"]
    asof = _time(result["asof_utc"]) if result["protocol"] == HORIZON_VERSION else None
    for values, supported in ((horizons, HORIZONS), (entry_modes, ENTRY_MODES)):
        if not values or len(values) != len(set(values)) or not set(values).issubset(supported):
            raise ValueError("unrecognized or duplicate settlement modes")
    daily, fills = defaultdict(dict), defaultdict(dict)
    for row in result["daily"]:
        bucket, group = _key(row), row["group"]
        if group in daily[bucket]:
            raise ValueError("duplicate daily portfolio")
        daily[bucket][group] = row
    for row in result["ledger"]:
        key, symbol = (_key(row), row["group"]), row["symbol"]
        if symbol in fills[key]:
            raise ValueError("duplicate ledger position")
        fills[key][symbol] = row
    if set(daily) != {(c, s, h, e) for c in by_case for s in SCENARIOS for h in horizons for e in entry_modes}:
        raise ValueError("settlement and frozen case scopes differ")
    if any(group not in daily.get(bucket, {}) for bucket, group in fills):
        raise ValueError("ledger contains unbound positions")
    for bucket, totals in daily.items():
        case = by_case[bucket[0]]
        groups = {**case["groups"], "QQQ": ["QQQ"]}
        windows = {}
        if asof is not None:
            plan = plan_windows(case, SCENARIOS[bucket[1]], bucket[2], bucket[3])
            windows = {"entry_window": plan.entry.to_dict(), "exit_window": plan.exit.to_dict(),
                       "mature": plan.exit.end + DATA_DELAY <= asof}
        if set(totals) != set(groups):
            raise ValueError("settlement and frozen group scopes differ")
        for group, members in groups.items():
            row, book = totals[group], fills.get((bucket, group), {})
            cap = 1 if group == "QQQ" else case["cap"]
            if (row["trade_date"] != case["trade_date"] or row["phase"] != case["phase"]
                    or row.get("signal_feed", row.get("feed")) != case["signal_feed"]
                    or any(row.get(k) != v for k, v in windows.items())
                    or type(cap) is not int or len(set(members)) != len(members) or not 0 <= row["cash_slots"] == cap - len(members)
                    or set(book) != (set(members) if row.get("mature", True) else set())):
                raise ValueError("settlement portfolio does not match its frozen slots")
            vals, deployed = [], []
            for trade in book.values():
                if (trade["trade_date"] != case["trade_date"] or any(trade.get(k) != v for k, v in windows.items())
                        or not isclose(_amount(trade["dollars_planned"]), PAPER_BUDGET / cap)):
                    raise ValueError("position does not match its frozen slot weight")
                vals.append(_amount(trade["pnl"], absent=True))
                funding = _amount(trade["dollars_invested"], absent=True)
                if funding is not None and not 0 <= funding <= PAPER_BUDGET / cap + 1e-8:
                    raise ValueError("position funding exceeds its slot weight")
                deployed.append(funding)
            unknown = any(v is None for v in vals) or not row.get("mature", True)
            observed = _amount(row["return"], absent=True)
            if (observed is None) != unknown or (not unknown and not isclose(observed, fsum(vals) / PAPER_BUDGET, abs_tol=1e-10)):
                raise ValueError("daily portfolio return does not reconcile to its ledger")
            funding = _amount(row["funding_ratio"], absent=True)
            funding_unknown = any(f is None for f in deployed)
            # v1 reports a lower bound with an explicit incomplete flag.
            # Multi-horizon results instead use null when entry is unknown.
            expects_unknown = asof is not None and (funding_unknown or not row["mature"])
            if ((funding is None) != expects_unknown or (funding is not None and not isclose(
                    funding, fsum(f for f in deployed if f is not None) / PAPER_BUDGET, abs_tol=1e-10))
                    or ("funding_incomplete" in row and row["funding_incomplete"] != funding_unknown)):
                raise ValueError("daily portfolio funding does not reconcile to its ledger")
    return by_case, daily, fills


def _members_and_pnl(totals, case, pairs, fills, bucket):
    groups = {**case["groups"], "QQQ": ["QQQ"]}
    for new, old in pairs:
        a, b = set(groups[new]), set(groups[old])
        entered, dropped, common = sorted(a - b), sorted(b - a), sorted(a & b)
        added = fills.get((bucket, new), {})
        removed = fills.get((bucket, old), {})
        status = ("pending" if not totals[new].get("mature", True) else
                  "no_prior_quality" if "E" in (new, old) and not case.get("prior_quality_coverage") else
                  "unsettled" if None in (totals[new]["return"], totals[old]["return"]) else "paired")
        values = {}
        if status == "paired":
            net_add = fsum(added[s]["pnl"] for s in entered) / PAPER_BUDGET
            net_drop = fsum(removed[s]["pnl"] for s in dropped) / PAPER_BUDGET
            net_common = fsum(added[s]["pnl"] - removed[s]["pnl"] for s in common) / PAPER_BUDGET
            # With equal slot weights, shared names must have shared executions.
            if "QQQ" not in (new, old) and any(
                    any(added[s].get(k) != removed[s].get(k) for k in
                        ("pnl", "entry_at", "exit_at", "entry_price", "exit_price", "shares", "dollars_invested"))
                    for s in common):
                raise ValueError("common positions were not settled at a common clock and cost")
            values = {"added_pnl": net_add, "removed_pnl": net_drop, "common_pnl_difference": net_common,
                      "difference": totals[new]["return"] - totals[old]["return"]}
            if not isclose(net_add - net_drop + net_common, values["difference"], abs_tol=1e-10):
                raise ValueError("paired portfolio difference does not reconcile")
        yield {
            "case_id": bucket[0], "scenario": bucket[1], "horizon": bucket[2], "entry_mode": bucket[3],
            "date": case["trade_date"], "phase": case["phase"], "feed": case["signal_feed"],
            "clock_mode": case.get("report_clock_mode", "modeled"), "delay_seconds": case["delay_seconds"],
            "universe_mode": case["universe_mode"], "sampling_mode": case.get("sampling_mode"),
            "discovery_scope": case.get("discovery_scope"), "baseline_regime": case.get("baseline_regime"),
            "pair": f"{new}-{old}", "status": status, "added": entered, "removed": dropped, "common": common,
            "identical_membership": a == b, "cash_slots": [totals[g]["cash_slots"] for g in (new, old)],
            "funding": [totals[g]["funding_ratio"] for g in (new, old)],
            "observed_candidate_count": case.get("observable_count"), "prior_quality_count": case.get("prior_quality_coverage"),
            "unconfirmed_up_count": case.get("unconfirmed_up_count"), **values,
        }


def _after_close_open(daily, cases):
    out = []
    for (identity, scenario, horizon, mode), groups in daily.items():
        if horizon not in {"next_open", "after_first_close_open"} or "entry_window" not in groups["QQQ"]:
            continue
        if horizon == "next_open" and (identity, scenario, "after_first_close_open", mode) in daily:
            continue  # Prefer the explicitly registered endpoint for the same contrast.
        first = daily.get((identity, scenario, "first_close", mode))
        if not first:
            continue
        case = cases[identity]
        plan = plan_windows(case, SCENARIOS[scenario], "after_first_close_open", mode)
        for group, later in groups.items():
            earlier = first[group]
            # An overnight signal's next opening is often before first close.
            if later["exit_window"] != plan.exit.to_dict() or later["entry_window"] != earlier["entry_window"]:
                continue
            close, after = earlier["return"], later["return"]
            out.append({"case_id": identity, "phase": case["phase"], "feed": case["signal_feed"], "date": case["trade_date"],
                        "scenario": scenario, "entry_mode": mode, "group": group, "source_horizon": horizon,
                        "after_close_open_minus_first_close": after - close if None not in (close, after) else None})
    return out


def _turnover(cases):
    buckets = defaultdict(list)
    for c in cases.values():
        key = (c["phase"], c["signal_feed"], c.get("report_clock_mode", "modeled"), str(c["delay_seconds"]),
               c["universe_mode"], c.get("sampling_mode") or "", c.get("discovery_scope") or "",
               c.get("baseline_regime") or "", c["cap"])
        buckets[key].append(c)
    rows = []
    for (*labels, cap), dates in sorted(buckets.items()):
        ordered = sorted(dates, key=lambda c: _time(c["cutoff_utc"]))
        for previous, current in zip(ordered, ordered[1:]):
            if _time(previous["cutoff_utc"]) >= _time(current["cutoff_utc"]):
                raise ValueError("ambiguous cutoff in a turnover series")
            for group, members in sorted(current["groups"].items()):
                old = set(previous["groups"][group])
                new = set(members)
                acquired, sold = new - old, old - new
                rows.append({"prior_case_id": previous["case_id"], "case_id": current["case_id"], "group": group,
                             "prior_date": previous["trade_date"], "date": current["trade_date"],
                             "phase": labels[0], "feed": labels[1], "discovery_scope": labels[6] or None,
                             "added": sorted(acquired), "removed": sorted(sold),
                             "planned_turnover_including_cash": max(len(acquired), len(sold)) / cap})
    return rows


def _group_summary(rows, fills):
    fields = ("phase", "feed", "clock_mode", "delay_seconds", "universe_mode", "sampling_mode", "discovery_scope",
              "baseline_regime", "horizon", "entry_mode", "scenario", "pair")
    segments = defaultdict(list)
    for row in rows:
        segments[tuple(row[f] for f in fields)].append(row)
    output = []
    for identity, entries in sorted(segments.items(), key=lambda item: tuple(str(v) for v in item[0])):
        if len({item["date"] for item in entries}) != len(entries):
            raise ValueError("multiple cases at the same paired evaluation date")
        statuses = Counter(item["status"] for item in entries)
        known = sorted((item for item in entries if item["status"] == "paired"), key=lambda item: item["date"])
        values = [item["difference"] for item in known]
        per_symbol = defaultdict(float)
        for item in known:
            key, (new, old) = _key(item), item["pair"].split("-")
            for group, sign in ((new, 1), (old, -1)):
                for s, trade in fills.get((key, group), {}).items():
                    per_symbol[s] += sign * trade["pnl"] / PAPER_BUDGET / len(known)
        best = min((s for s in per_symbol if per_symbol[s] > 1e-14), key=lambda s: (-per_symbol[s], s), default=None)
        output.append({
            **dict(zip(fields, identity)), "statuses": dict(statuses), "paired_dates": [item["date"] for item in known],
            "identical_membership_cases": sum(item["identical_membership"] for item in entries),
            "positive_funding_on_both_sides_paired": sum(min(item["funding"]) > 0 for item in known),
            **distribution(values), "largest_positive_ticker": best,
            "mean_without_largest_positive_ticker": mean(values) - per_symbol[best] if best else (mean(values) if values else None),
            "mean_without_best_day": (fsum(values) - max(values)) / (len(values) - 1) if len(values) > 1 else None,
        })
    return output


def attribute_frozen_result(cohort_raw: bytes, result_raw: bytes, *, execution_sha256: str) -> dict:
    cohort, result = read_cohort(cohort_raw), json.loads(result_raw)
    if (result.get("protocol") not in {PROTOCOL, HORIZON_VERSION} or result.get("cohort_sha256") != _sha(cohort_raw)
            or result.get("execution_sha256") != execution_sha256):
        raise ValueError("settled result does not match the supplied frozen inputs")
    cases, daily, fills = _books(cohort, result)
    comparisons = []
    for key, totals in sorted(daily.items()):
        case = cases[key[0]]
        pairs = comparison_pairs(case["universe_mode"], case.get("discovery_scope"))
        comparisons.extend(_members_and_pnl(totals, case, pairs, fills, key))
    return {
        "protocol": ATTRIBUTION_VERSION, "cohort_sha256": _sha(cohort_raw), "result_sha256": _sha(result_raw),
        "execution_sha256": execution_sha256, "scope": cohort["scope"],
        "return_unit": "dollars divided by fixed paper budget",
        "risk_path": "not measured from endpoint settlement windows",
        "comparisons": comparisons, "summary": _group_summary(comparisons, fills),
        "planned_ticker_turnover": _turnover(cases), "after_first_close_open": _after_close_open(daily, cases),
    }
