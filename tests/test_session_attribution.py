from hashlib import sha256
import json
from datetime import date
import unittest

from ai_value_scanner.research.session_attribution import attribute_frozen_result
from ai_value_scanner.research.session_economics import (
    PAPER_BUDGET, PROTOCOL, SCENARIOS, capture_requirements, settle_session_portfolios,
)
from ai_value_scanner.research.session_horizons import VERSION, plan_windows, settle_horizons
from test_session_horizons import CASE, record


def pack(doc):
    return json.dumps(doc).encode()


def case(on, groups):
    return {**CASE, "case_id": on, "trade_date": on, "cutoff_utc": f"{on}T13:30:00Z",
            "report_available_at": f"{on}T13:45:00Z", "groups": groups, "cap": 4, "delay_seconds": 900}


def study():
    dates = [case("2026-12-02", {"A": ["DROP", "BASE"], "B": ["DROP", "BASE"], "C": ["ADD", "BASE"]}),
             case("2026-12-03", {"A": ["DROP", "BASE"], "B": ["DROP", "BASE"], "C": ["BASE"]})]
    raw = pack({"protocol": PROTOCOL, "budget": PAPER_BUDGET, "scenarios": SCENARIOS, "scope": "fixed_clock", "cases": dates})
    cases = {}
    for c in dates:
        cases[c["case_id"]] = {}
        for tag, config in SCENARIOS.items():
            entry, exit = capture_requirements(c, config)
            records = {s: {"entry": record(entry, 19, 20), "exit": record(exit, bid, bid + 1),
                           "corporate_action_status": "none_in_holding_window"}
                       for s, bid in (("BASE", 20), ("DROP", 18), ("ADD", 22), ("QQQ", 21))}
            # The shared holding cannot be settled on the second date.
            if c["trade_date"] == "2026-12-03":
                records["BASE"].pop("exit")
            cases[c["case_id"]][tag] = records
    exec_raw = pack({"protocol": PROTOCOL, "cohort_sha256": sha256(raw).hexdigest(), "cases": cases})
    return raw, exec_raw, settle_session_portfolios(raw, exec_raw)


class SessionAttributionTests(unittest.TestCase):
    def test_relative_profit_separates_add_and_drop_from_fixed_cash_slots(self):
        raw, evidence, result = study()
        report = attribute_frozen_result(raw, pack(result), execution_sha256=sha256(evidence).hexdigest())
        comparisons = [r for r in report["comparisons"] if r["pair"] == "C-B" and r["scenario"] == "primary"]
        a, b = comparisons
        self.assertEqual((a["added"], a["removed"], a["common"]), (["ADD"], ["DROP"], ["BASE"]))
        self.assertEqual(a["common_pnl_difference"], 0.0)
        self.assertGreater(a["added_pnl"], 0)
        self.assertLess(a["removed_pnl"], 0)
        self.assertAlmostEqual(a["difference"], a["added_pnl"] - a["removed_pnl"])
        self.assertEqual((b["status"], b["cash_slots"]), ("unsettled", [3, 2]))
        self.assertNotIn("difference", b)
        turn, = [r for r in report["planned_ticker_turnover"] if r["group"] == "C"]
        self.assertEqual(turn["planned_turnover_including_cash"], 0.25)
        self.assertEqual(report["after_first_close_open"], [])

    def test_changed_identity_and_inconsistent_ledger_are_rejected(self):
        raw, evidence, result = study()
        with self.assertRaisesRegex(ValueError, "does not match"):
            attribute_frozen_result(raw, pack(result), execution_sha256="a" * 64)
        result["ledger"].append(result["ledger"][0].copy())
        with self.assertRaisesRegex(ValueError, "duplicate ledger"):
            attribute_frozen_result(raw, pack(result), execution_sha256=sha256(evidence).hexdigest())
        result["ledger"].pop()
        result["daily"][0]["return"] += 0.01
        with self.assertRaisesRegex(ValueError, "does not reconcile"):
            attribute_frozen_result(raw, pack(result), execution_sha256=sha256(evidence).hexdigest())

    def test_actual_following_open_is_different_from_next_open_after_signal(self):
        scenario = SCENARIOS["primary"]
        first = plan_windows(CASE, scenario, "first_close", "at_signal")
        next_open = plan_windows(CASE, scenario, "next_open", "at_signal")
        after = plan_windows(CASE, scenario, "after_first_close_open", "at_signal")
        self.assertEqual(first.entry, after.entry)
        self.assertLess(next_open.exit.end, first.exit.end)
        self.assertEqual(after.exit_trade_date, date(2026, 11, 27))  # Thanksgiving is closed.
        self.assertGreater(after.exit.start, first.exit.end)

    def test_audit_binds_open_and_close_windows_even_when_both_are_empty(self):
        c = case("2026-11-25", {"A": [], "B": [], "C": []})
        raw = pack({"protocol": PROTOCOL, "budget": PAPER_BUDGET, "scenarios": SCENARIOS, "scope": "fixed_clock", "cases": [c]})
        windows = pack({"protocol": VERSION, "asof_utc": "2026-12-06T00:00:00Z", "cohort_sha256": sha256(raw).hexdigest(),
                        "horizons": ["first_close", "next_open", "after_first_close_open"], "entry_modes": ["at_signal"],
                        "quotes": {}, "actions": {}})
        result = settle_horizons(raw, windows)
        audit = attribute_frozen_result(raw, pack(result), execution_sha256=sha256(windows).hexdigest())
        self.assertEqual({row["source_horizon"] for row in audit["after_first_close_open"]}, {"after_first_close_open"})
        first = next(row for row in result["daily"] if row["horizon"] == "first_close")
        first["exit_window"]["end"] = "2026-11-25T23:59:00Z"
        with self.assertRaisesRegex(ValueError, "settlement portfolio does not match"):
            attribute_frozen_result(raw, pack(result), execution_sha256=sha256(windows).hexdigest())
