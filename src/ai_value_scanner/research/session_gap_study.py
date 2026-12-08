"""Historical detection, continuation, and cash-aware ranking diagnostics."""

from collections import defaultdict
from datetime import date, timedelta
from math import isfinite
from statistics import median

from ..market_calendar import is_session_day, session_close_utc, session_open_utc
from ..session_discovery import BENCHMARK_MAX_SKEW, DEFAULT_THRESHOLDS, WINDOW, quote_within_spread
from ..session_replay import _time


def outside_discovery(observations: list[dict], origins: dict) -> dict:
    by_symbol = defaultdict(list)
    for row in observations:
        if origins.get(row["symbol"]) == "outside_official_pool":
            by_symbol[row["symbol"]].append(row)
    events, uncovered, tail = [], 0, 0
    excluded = set()
    alerts = {policy: set() for policy in ("v1", "v2")}
    unknown_alerts = {policy: set() for policy in alerts}
    matched_alerts = {policy: set() for policy in alerts}
    for symbol, records in sorted(by_symbol.items()):
        records.sort(key=lambda row: row["cutoff_utc"])
        if not any(row["price_intervals"] for row in records):
            uncovered += 1
        for direction, sign in (("up", 1), ("down", -1)):
            for policy in alerts:
                active_rows = [row for row in records
                               if row[policy][0] in {"research_lead", "confirmed"} and row[policy][1] == direction]
                if any(row["price_intervals"] for row in active_rows):
                    alerts[policy].add((symbol, direction))
                elif active_rows:
                    unknown_alerts[policy].add((symbol, direction))
            first = next((row for row in records if any(sign * interval["excess"] >= 0.03
                                                       for interval in row["price_intervals"].values())), None)
            if first is None:
                continue
            start = _time(first["cutoff_utc"])
            interval = [row for row in records if start <= _time(row["cutoff_utc"]) <= start + 2 * WINDOW]
            states = {}
            for policy in alerts:
                active = {row[policy][0] for row in interval if row[policy][1] == direction}
                states[policy] = "confirmed" if "confirmed" in active else "research_lead" if "research_lead" in active else None
            # Keep the denominators the same for both policies.
            if len(interval) < 3:
                tail += 1
                excluded.add((symbol, direction))
                continue
            events.append({"symbol": symbol, "direction": direction, "cutoff_utc": first["cutoff_utc"], **states})
            for policy in alerts:
                if states[policy] is not None and (symbol, direction) in alerts[policy]:
                    matched_alerts[policy].add((symbol, direction))
    alert_counts = {policy: len(symbols - excluded) for policy, symbols in alerts.items()}
    return {
        "observed_outside_symbols": len(by_symbol), "quotes_or_anchor_unavailable": uncovered, "tail_events": tail,
        "events": events, "event_denominator": len(events),
        **{policy: {"detected": sum(event[policy] is not None for event in events),
                    "confirmed": sum(event[policy] == "confirmed" for event in events),
                    "confirmed_rate": (sum(event[policy] == "confirmed" for event in events) / len(events))
                    if events else None,
                    "detection_rate": (sum(event[policy] is not None for event in events) / len(events))
                    if events else None,
                    "alert_denominator": alert_counts[policy],
                    "unpriceable_alerts": len(unknown_alerts[policy]),
                    "unmatched_alerts": alert_counts[policy] - len(matched_alerts[policy]),
                    "unmatched_per_100": (100 * (alert_counts[policy] - len(matched_alerts[policy])) / alert_counts[policy])
                    if alert_counts[policy] else None}
           for policy in alerts},
    }


def continuation_window(day: date, phase: str) -> tuple:
    if phase == "regular":
        end = session_close_utc(day)
        return end - WINDOW, end
    if phase == "post_market":
        day += timedelta(days=1)
        while not is_session_day(day):
            day += timedelta(days=1)
    start = session_open_utc(day)
    return start, start + WINDOW


def continuation(*, side: str, anchor: list, confirmed: list, target: list | None,
                 path: list[list | None], expected_windows: int) -> dict:
    sign = 1 if side == "up" else -1
    excess_at_confirmation = confirmed[0] / anchor[0] - confirmed[1] / anchor[1]
    observed = sum(pair is not None for pair in path)
    intact = target is not None and expected_windows > 0 and observed == expected_windows == len(path)
    adverse = None
    if intact:
        start_stock, start_qqq = path[0]
        returns = [sign * (stock / start_stock - qqq / start_qqq) for stock, qqq in (*path[1:], target)]
        adverse = min(0, *returns)
    end_excess = target[0] / anchor[0] - target[1] / anchor[1] if target else None
    return {"target_excess": end_excess, "continues": sign * end_excess > 0 if end_excess is not None else None,
            "incremental_excess": target[0] / confirmed[0] - target[1] / confirmed[1] if target else None,
            "retained_ratio": end_excess / excess_at_confirmation if end_excess is not None and excess_at_confirmation else None,
            "observed_windows": observed, "expected_windows": expected_windows, "sampled_adverse_excess": adverse}


def first_synchronized_mark(quotes: list[dict], benchmark: list[dict], start, stop) -> list | None:
    from ..session_replay import _series

    streams = []
    for raw in (quotes, benchmark):
        rows = [row for row in raw if start <= _time(row["t"]) < stop]
        series = _series("sip", rows, [], timedelta(0), verified=True)
        streams.append(sorted((q for q in series.quotes if quote_within_spread(q, DEFAULT_THRESHOLDS.max_spread)),
                              key=lambda q: q.event_at))
    other = iter(streams[1])
    qqq = next(other, None)
    for stock in streams[0]:
        while qqq is not None and qqq.event_at < stock.event_at - BENCHMARK_MAX_SKEW:
            qqq = next(other, None)
        if qqq is not None and qqq.event_at <= stock.event_at + BENCHMARK_MAX_SKEW:
            return [stock.mid, qqq.mid]
    return None


def historical_borrow(records: list[dict], securities: dict, available, *, brokerage: str | None) -> dict:
    """Match point-in-time fee and availability by the broker's exact share identity."""
    if not brokerage:
        return {}
    qualified = {}
    for record in records:
        name = record.get("symbol")
        identity = securities.get(name, {}).get("security_id")
        if (record.get("brokerage") != brokerage or not identity or record.get("security_id") != identity
                or type(record.get("shortable")) is not bool):
            continue
        try:
            observed = _time(record["observed_at_utc"])
            expiry = _time(record["expires_at_utc"])
        except (KeyError, ValueError, TypeError):
            continue
        if observed <= available and observed < expiry:
            qualified.setdefault(name, []).append((observed, expiry, record))
    result = {}
    for name, matches in qualified.items():
        latest = max(stamp for stamp, _, _ in matches)
        current = [(expiry, record) for stamp, expiry, record in matches if stamp == latest]
        expiry, record = current[0]
        if expiry <= available or any(item != current[0] for item in current):
            continue
        rate = record.get("annualized_fee")
        if not record["shortable"] or (type(rate) in (int, float) and isfinite(rate) and rate >= 0):
            result[name] = record
    return result


def settled_discovery_comparisons(cohort: dict, settled: dict) -> list[dict]:
    ledger, daily = defaultdict(dict), defaultdict(dict)
    for row in settled["daily"]:
        daily[(row["case_id"], row["scenario"])][row["group"]] = row
    for row in settled["ledger"]:
        ledger[(row["case_id"], row["scenario"], row["group"])][row["symbol"]] = row
    result = []
    for case in cohort["cases"]:
        groups = case["groups"]
        if not {"B", "C"} <= groups.keys():
            continue
        added = sorted(set(groups["C"]) - set(groups["B"]))
        removed = sorted(set(groups["B"]) - set(groups["C"]))
        common = sorted(set(groups["B"]) & set(groups["C"]))
        for scenario, _ in cohort["scenarios"].items():
            case_id = case["case_id"]
            rows = daily[case_id, scenario]
            if not {"B", "C"} <= rows.keys():
                continue
            left, right = ledger[case_id, scenario, "B"], ledger[case_id, scenario, "C"]

            def contributions(book, names):
                rows = [book.get(name) for name in names]
                values = [row.get("pnl") if row else None for row in rows]
                invested = sum(row.get("dollars_invested") or 0 for row in rows if row)
                pnl = sum(values) if all(value is not None for value in values) else None
                return {"pnl": pnl, "funded": invested,
                        "net_return": pnl / invested if pnl is not None and invested else None,
                        "filled": sum(bool(row and row.get("dollars_invested")) for row in rows)}

            inside, outside = contributions(right, added), contributions(left, removed)
            before, after = contributions(left, common), contributions(right, common)
            values = {group: row["return"] for group, row in rows.items()}
            valid = values["B"] is not None and values["C"] is not None
            amount = cohort["budget"]
            difference = values["C"] - values["B"] if valid else None
            shared = ((after["pnl"] - before["pnl"]) / amount
                      if after["pnl"] is not None and before["pnl"] is not None else None)
            if valid and abs(difference - ((inside["pnl"] - outside["pnl"]) / amount + shared)) > 1e-10:
                raise ValueError("cash ledger attribution differs from total paired return")
            returns_per_dollar = inside["net_return"], outside["net_return"]
            result.append({"trade_date": case["trade_date"], "phase": case["phase"], "scenario": scenario,
                           "case_id": case_id, "feed": case["signal_feed"], "universe_mode": case["universe_mode"],
                           "returns": values, "funding": {g: row["funding_ratio"] for g, row in rows.items()},
                           "C_minus_B": difference, "common_contribution": shared,
                           "B_minus_A": values["B"] - values["A"] if values.get("A") is not None
                           and values["B"] is not None else None,
                           "C_minus_A": values["C"] - values["A"] if values.get("A") is not None
                           and values["C"] is not None else None,
                           "C_minus_QQQ": values["C"] - values["QQQ"] if values.get("QQQ") is not None
                           and values["C"] is not None else None,
                           "added": added, "removed": removed, "matched_swap_slots": min(len(added), len(removed)),
                           "added_to_cash_slots": max(0, len(added) - len(removed)),
                           "additions": inside, "removals": outside,
                           "per_dollar_added_minus_removed": returns_per_dollar[0] - returns_per_dollar[1]
                           if all(value is not None for value in returns_per_dollar) else None})
    return result


def paired_summary(rows: list[dict]) -> dict:
    by_date = defaultdict(list)
    for row in rows:
        if row["C_minus_B"] is not None:
            by_date[row["trade_date"]].append(row["C_minus_B"])
    means = {day: sum(values) / len(values) for day, values in sorted(by_date.items())}
    values = list(means.values())
    return {"date_means": means, "dates": len(means), "mean": sum(values) / len(values) if values else None,
            "median": median(values) if values else None,
            "mean_without_largest_contributor": (sum(values) - max(values, key=abs)) / (len(values) - 1)
            if len(values) > 1 else None}
