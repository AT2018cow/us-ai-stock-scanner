"""Versioned multi-horizon settlement for the same frozen session selections."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction
from math import isfinite
from random import Random
from statistics import mean, median

import hashlib
import json

from ..market_calendar import NYSE_TZ, is_session_day, session_close_utc, session_open_utc
from ..session_replay import _time
from .session_action_review import BASIS, CASH_TERMINATION, REVIEW_VERSION, action_process_span, validate_action_review
from .session_economics import PAPER_BUDGET, PROTOCOL, SCENARIOS, comparison_pairs
from .session_execution import WAIT, CashMergerEntitlement, ExecutionWindow, execution_windows, settle_position
from .swing_statistics import distribution, quantile

VERSION = "session_multi_horizon_v1"
HORIZONS = {"first_close": 0, "next_open": None, "5d": 5, "20d": 20, "60d": 60, "120d": 120}
DEFAULT_HORIZONS = tuple(HORIZONS)
HORIZONS["after_first_close_open"] = None
ENTRY_MODES = ("at_signal", "wait_open")
DATA_DELAY = timedelta(minutes=20)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_cohort(raw: bytes) -> dict:
    payload = json.loads(raw)
    if (payload.get("protocol") != PROTOCOL or payload.get("budget") != PAPER_BUDGET
            or payload.get("scenarios") != SCENARIOS or not payload.get("cases")):
        raise ValueError("unrecognized frozen cohort")
    return payload


def _next_day(day: date, n: int = 1) -> date:
    for _ in range(n):
        day += timedelta(days=1)
        while not is_session_day(day):
            day += timedelta(days=1)
    return day


def _first_open_after(stamp: datetime, day: date) -> datetime:
    day = max(day, stamp.astimezone(NYSE_TZ).date())
    while not is_session_day(day) or session_open_utc(day) < stamp:
        day += timedelta(days=1)
    return session_open_utc(day)


@dataclass(frozen=True)
class HorizonPlan:
    entry: ExecutionWindow
    exit: ExecutionWindow
    entry_trade_date: date
    exit_trade_date: date


def plan_windows(case: dict, scenario: dict, horizon: str, entry_mode: str) -> HorizonPlan:
    if horizon not in HORIZONS or entry_mode not in ENTRY_MODES:
        raise ValueError("unknown holding period or entry mode")
    trade_day = date.fromisoformat(case["trade_date"])
    available = _time(case["report_available_at"])
    entry, first_close = execution_windows(trade_day, available, entry_feed=case["signal_feed"],
                                          latency_minutes=scenario["latency_minutes"])
    if entry_mode == "wait_open":
        open_at = _first_open_after(entry.start, trade_day)
        trade_day = open_at.astimezone(NYSE_TZ).date()
        entry = ExecutionWindow(open_at, open_at + WAIT, "sip")
        close_at = session_close_utc(trade_day)
        first_close = ExecutionWindow(close_at - WAIT, close_at, "sip")
    if horizon in {"next_open", "after_first_close_open"}:
        earliest = first_close.end if horizon == "after_first_close_open" else entry.end
        open_at = _first_open_after(earliest, trade_day)
        exit_window = ExecutionWindow(open_at, open_at + WAIT, "sip")
    else:
        first_exit_date = first_close.end.astimezone(NYSE_TZ).date()
        end = session_close_utc(_next_day(first_exit_date, HORIZONS[horizon]))
        exit_window = ExecutionWindow(end - WAIT, end, "sip")
    return HorizonPlan(entry, exit_window, trade_day, exit_window.end.astimezone(NYSE_TZ).date())


def window_key(window: ExecutionWindow) -> str:
    return f"{window.feed}|{window.start.isoformat()}|{window.end.isoformat()}"


def _classify_cash_event(review: dict, opened: date, closed: date, entry, exit) -> str:
    """Only use consideration when it cleanly falls between execution windows."""
    day = date.fromisoformat(review["effective_date"])
    if day > closed:
        return "after_exit"
    if day < opened:
        return "ambiguous"  # Do not bind a purchase after delisting to the old shares.
    exact = review.get("effective_at_utc")
    if exact is not None and entry is not None and exit is not None:
        stamp = _time(exact)
        if stamp >= exit.end:
            return "after_exit"
        return "during_holding" if entry.end <= stamp < exit.start else "ambiguous"
    return "during_holding" if opened < day < closed else "ambiguous"


def adjusted_position(
    events: list[dict] | None, *, symbol: str, shares: int, opened: date, closed: date,
    reviews: dict[str, dict] | None = None, considered: set[str] | None = None,
    entry_window: ExecutionWindow | None = None, exit_window: ExecutionWindow | None = None,
) -> tuple[int, float] | CashMergerEntitlement | None:
    """Apply holding events without treating an entitlement as an exchange fill."""
    if events is None:
        return None
    reviewed_cash = {key: entry for key, entry in (reviews or {}).items() if entry["effect"] == CASH_TERMINATION}
    # An overlay may bind a distinct case or entry mode where the raw record
    # is not present. It cannot create a cash event in this ledger.
    cash_terms = {}
    if reviewed_cash:
        for item in events:
            event = item.get("event")
            if isinstance(event, dict) and (key := event.get("id")) in reviewed_cash:
                cash_terms[key] = reviewed_cash[key]
    if len(cash_terms) > 1:
        return None
    terminal = next(iter(cash_terms.values())) if cash_terms else None
    if terminal:
        timing = _classify_cash_event(terminal, opened, closed, entry_window, exit_window)
        if timing == "ambiguous":
            return None
        if timing == "after_exit":
            terminal = None
    stopping_day = date.fromisoformat(terminal["effective_date"]) if terminal else closed
    amounts, seen = {}, {}
    for item in events:
        kind, event = item.get("kind"), item.get("event")
        if not isinstance(event, dict):
            return None
        if event.get("symbol") not in (None, symbol):
            return None
        reviewed = reviews.get(event.get("id")) if reviews else None
        if reviewed and reviewed["effect"] == CASH_TERMINATION:
            if terminal and considered is not None:
                considered.add(event["id"])
            continue
        if reviewed and reviewed["effect"] != "regular_cash_dividend_usd_gross":
            if considered is not None and (
                not event.get("effective_date") or opened <= date.fromisoformat(reviewed["effective_date"]) <= stopping_day
            ):
                considered.add(event["id"])
            # Reviewed 1:1 exchanges and acquirer-side events cannot change
            # either the number of shares or cash due to this holding.
            continue
        value = event.get("ex_date") or event.get("effective_date")
        try:
            day = date.fromisoformat(value)
        except (ValueError, TypeError):
            return None
        if not opened <= day <= stopping_day:
            continue
        if terminal and day == stopping_day:
            return None  # No intraday ordering for competing dated actions.
        if reviewed and considered is not None:
            considered.add(event["id"])
        if (kind not in {"cash_dividends", "forward_splits", "reverse_splits"}
                or event.get("symbol") != symbol or not event.get("id")):
            return None
        if event.get("id") in seen:
            if seen[event["id"]] != item:
                return None
            continue
        seen[event["id"]] = item
        if kind == "cash_dividends" and not reviewed and (
            event.get("special") is True or event.get("foreign") is True
            or event.get("currency") not in (None, "", "USD")
            or event.get("due_bill_on_date") or event.get("due_bill_off_date")
            or event.get("sub_type") not in (None, "")
        ):
            return None
        if kind != "cash_dividends" and (event.get("due_bill_redemption_date")
                                       or event.get("new_symbol") not in (None, "", symbol)):
            return None
        if opened == day:
            continue  # Entry trade date is already on the ex-date share basis, with no prior entitlement.
        if day in amounts:
            return None  # Same-day operation order or overlapping adjustments are ambiguous.
        amounts[day] = (kind, {**event, "rate": reviewed["usd_gross_per_share"]} if reviewed else event)
    dividends = Fraction()
    for _, (kind, event) in sorted(amounts.items()):
        try:
            if kind == "cash_dividends":
                rate = Fraction(str(event["rate"]))
                if rate <= 0:
                    return None
                dividends += shares * rate
            else:
                old = Fraction(str(event["old_rate"]))
                new = Fraction(str(event["new_rate"]))
                if old <= 0 or new <= 0:
                    return None
                quantity = shares * new / old
                if quantity <= 0 or quantity.denominator != 1:
                    return None
                shares = int(quantity)
        except (KeyError, ValueError, TypeError, ZeroDivisionError, OverflowError):
            return None
    try:
        dividend = float(dividends)
    except OverflowError:
        return None
    if not isfinite(dividend):
        return None
    if terminal:
        exact = terminal.get("effective_at_utc")
        return CashMergerEntitlement(terminal["event_id"], stopping_day, _time(exact) if exact else None,
                                     shares, Fraction(terminal["usd_gross_per_share"]), dividend)
    return shares, dividend


def iter_plans(cohort, horizons, entry_modes):
    for case in cohort["cases"]:
        for scenario, cost in SCENARIOS.items():
            for entry_mode in entry_modes:
                for horizon in horizons:
                    yield case, scenario, cost, entry_mode, horizon, plan_windows(case, cost, horizon, entry_mode)


def _rows_for_plan(case, settlement, horizon, entry_mode, plan, scenario, cost, asof, quotes, action_record, cache,
                   reviews=None, action_span=None):
    groups = {**case["groups"], "QQQ": ["QQQ"]}
    ledger, portfolios = [], []
    finalizable = plan.exit.end + DATA_DELAY <= asof
    labels = {
        "case_id": case["case_id"], "trade_date": case["trade_date"], "phase": case["phase"],
        "feed": case["signal_feed"], "universe_mode": case["universe_mode"],
        "sampling_mode": case.get("sampling_mode"), "discovery_scope": case.get("discovery_scope"),
        "prior_quality_coverage": case.get("prior_quality_coverage"),
        **({"baseline_regime": case["baseline_regime"]} if "baseline_regime" in case else {}),
        "horizon": horizon, "entry_mode": entry_mode, "scenario": scenario,
        "mature": finalizable, "entry_window": plan.entry.to_dict(), "exit_window": plan.exit.to_dict(),
    }
    for group, members in groups.items():
        cap = 1 if group == "QQQ" else case["cap"]
        results = []
        if finalizable:
            for symbol in members:
                considered = set()

                def adjust(shares, sym=symbol):
                    if action_span and not (action_span[0] <= plan.entry_trade_date <= plan.exit_trade_date <= action_span[1]):
                        return None
                    return adjusted_position(action_record.get(sym), symbol=sym, shares=shares,
                                             opened=plan.entry_trade_date, closed=plan.exit_trade_date,
                                             reviews=reviews.get(sym) if reviews else None, considered=considered,
                                             entry_window=plan.entry, exit_window=plan.exit)

                result = settle_position(
                    plan.entry, plan.exit, {k: quotes.get(window_key(window), {}).get(symbol)
                                            for k, window in (("entry", plan.entry), ("exit", plan.exit))},
                    budget=settlement / cap, slippage_bps=cost["slippage_bps"], fee_bps=cost["fee_bps"],
                    adjust_holding=adjust, quote_cache=cache,
                )
                results.append(result)
                ledger.append({**labels, "group": group, "symbol": symbol, **result.to_dict(),
                               **({"reviewed_action_ids": sorted(considered)} if considered else {})})
        unknown = sum(result.pnl is None for result in results)
        value = (sum(r.pnl for r in results) / settlement if finalizable and not unknown else None)
        portfolios.append({**labels, "group": group, "cash_slots": cap - len(members), "return": value,
                           "unknown_outcomes": unknown if finalizable else None,
                           "unfilled": sum(r.status == "unfilled" for r in results) if finalizable else None,
                           "funding_ratio": (sum(r.dollars_invested or 0 for r in results) / settlement
                                             if finalizable and all(r.dollars_invested is not None for r in results) else None)})
    return ledger, portfolios


def _report(daily, ledger):
    fields = ("phase", "feed", "universe_mode", "sampling_mode", "discovery_scope", "horizon", "entry_mode", "scenario")
    regimes = defaultdict(lambda: defaultdict(dict))
    contributions = defaultdict(lambda: defaultdict(dict))
    for row in daily:
        key = (*tuple(row[name] or "" for name in fields), row.get("baseline_regime", ""))
        regimes[key][row["trade_date"]][row["group"]] = row
    for row in ledger:
        key = (*tuple(row[name] or "" for name in fields), row.get("baseline_regime", ""))
        contributions[key][(row["trade_date"], row["group"])][row["symbol"]] = row["pnl"]
    summaries = []
    for key, days in sorted(regimes.items()):
        pairs = comparison_pairs(key[2], key[4])
        for new, old in pairs:
            mature = [day for day, groups in sorted(days.items()) if groups[new]["mature"]]
            paired = [day for day in mature if days[day][new]["return"] is not None
                      and days[day][old]["return"] is not None
                      and ("E" not in (new, old) or days[day]["E"]["prior_quality_coverage"])]
            values = [days[day][new]["return"] - days[day][old]["return"] for day in paired]
            holdings = [(days[day][new]["entry_window"]["start"], days[day][new]["exit_window"]["end"])
                        for day in paired]
            # Cover the densest actual overlapping holding interval, not the average date gap.
            block = max((sum(entry <= last for entry, _ in holdings[i:]) for i, (_, last) in enumerate(holdings)),
                        default=0)
            interval = [None, None]
            if block and len(values) >= max(2, 2 * block):
                rng = Random(61106)
                draws = [mean([values[(k + i) % len(values)]
                               for k in rng.choices(range(len(values)), k=(len(values) + block - 1) // block)
                               for i in range(block)][:len(values)]) for _ in range(2000)]
                interval = [quantile(draws, .025), quantile(draws, .975)]
            symbols = defaultdict(float)
            for day in paired:
                for group, sign in ((new, 1), (old, -1)):
                    for name, pnl in contributions[key].get((day, group), {}).items():
                        symbols[name] += sign * pnl / PAPER_BUDGET / len(paired)
            biggest = max((s for s in symbols if symbols[s] > 0), key=lambda name: (symbols[name], name), default=None)
            summaries.append({
                **dict(zip(fields, key)), "pair": f"{new}-{old}", "planned_days": len(days),
                **({"baseline_regime": key[-1]} if key[-1] else {}),
                "pending_days": len(days) - len(mature), "mature_days": len(mature),
                "unpaired_mature_days": len(mature) - len(paired), "paired_days": paired,
                **distribution(values), "median": median(values) if values else None,
                "bootstrap_95pct": interval, "overlap_block_dates": block,
                "top_positive_contributor": biggest,
                "mean_without_top_symbol": mean(values) - symbols[biggest] if biggest is not None else None,
                "mean_without_best_day": (sum(values) - max(values)) / (len(values) - 1) if len(values) > 1 else None,
            })
    return summaries


def settle_horizons(cohort_raw: bytes, evidence_raw: bytes, *, action_review_raw: bytes | None = None) -> dict:
    cohort = read_cohort(cohort_raw)
    evidence = json.loads(evidence_raw)
    if evidence.get("protocol") != VERSION or evidence.get("cohort_sha256") != digest(cohort_raw):
        raise ValueError("multi-horizon evidence is not bound to the selected cohort")
    asof = _time(evidence["asof_utc"])
    execution_sha = digest(evidence_raw)
    reviews, action_span = (validate_action_review(
        action_review_raw, cohort_sha=evidence["cohort_sha256"], execution_sha=execution_sha, evidence=evidence, asof=asof,
    ) if action_review_raw is not None else (None, action_process_span(evidence, asof)))
    horizons, entry_modes = evidence["horizons"], evidence["entry_modes"]
    if not horizons or not entry_modes or len(horizons) != len(set(horizons)) or len(entry_modes) != len(set(entry_modes)):
        raise ValueError("duplicate horizon or entry mode")
    daily, ledger, quote_cache = [], [], {}
    for case, scenario, cost, entry_mode, horizon, plan in iter_plans(cohort, horizons, entry_modes):
        actions = evidence["actions"].get(case["case_id"], {}).get(entry_mode, {})
        samples, totals = _rows_for_plan(case, PAPER_BUDGET, horizon, entry_mode, plan, scenario, cost, asof,
                                         evidence["quotes"], actions, quote_cache, reviews, action_span)
        ledger.extend(samples)
        daily.extend(totals)
    return {"protocol": VERSION, "asof_utc": evidence["asof_utc"], "horizons": horizons, "entry_modes": entry_modes,
            "cohort_sha256": digest(cohort_raw), "execution_sha256": execution_sha,
            "ledger": ledger, "daily": daily, "pairs": _report(daily, ledger),
            **({"action_review": {"contract": REVIEW_VERSION, "sha256": digest(action_review_raw),
                                  "dividend_basis": BASIS}} if action_review_raw is not None else {})}
