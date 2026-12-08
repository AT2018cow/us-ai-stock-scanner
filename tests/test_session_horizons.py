import json
import unittest
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from unittest.mock import Mock, patch

from ai_value_scanner.research.session_economics import PAPER_BUDGET, PROTOCOL, SCENARIOS
from ai_value_scanner.research.session_action_review import BASIS, CASH_TERMINATION, REVIEW_VERSION, event_sha256
from ai_value_scanner.research.session_execution import CashMergerEntitlement, settle_position
from ai_value_scanner.research.session_horizons import (
    DATA_DELAY, VERSION, adjusted_position, digest, plan_windows, settle_horizons, window_key,
)
from scripts.evaluate_session_horizons import capture


CASE = {"case_id": "nov25", "trade_date": "2026-11-25", "phase": "pre_market", "signal_feed": "sip",
        "report_available_at": "2026-11-25T13:45:00+00:00", "groups": {"A": ["ABCD"], "B": [], "C": ["ABCD"]},
        "universe_mode": "fixture", "cap": 15}


def record(calendar, sell, buy, *, size=100):
    return {**calendar.to_dict(), "complete": True, "quotes": [
        {"t": calendar.start.isoformat(), "bp": sell, "ap": buy, "bs": size, "as": size, "bx": "Q", "ax": "P"},
    ]}


class SessionHorizonTests(unittest.TestCase):
    def test_cash_merger_is_an_entitlement_and_does_not_use_exit_quotes_or_fees(self):
        raw = json.dumps({"protocol": PROTOCOL, "scenarios": SCENARIOS, "budget": PAPER_BUDGET,
                          "cases": [CASE]}).encode()
        plan = plan_windows(CASE, SCENARIOS["primary"], "5d", "at_signal")
        attrs = {"id": "terminal", "acquiree_symbol": "ABCD", "acquiree_cusip": "123456789",
                 "effective_date": "2026-11-30", "rate": 13.60}
        terminal = {"kind": "cash_mergers", "event": attrs}
        before = {"kind": "cash_dividends", "event": {"id": "pre", "symbol": "ABCD",
                   "ex_date": "2026-11-27", "rate": 0.10, "foreign": False}}
        after = {"kind": "cash_dividends", "event": {"id": "post", "symbol": "ABCD",
                  "ex_date": "2026-12-01", "rate": 1000, "foreign": False}}
        evidence = {"protocol": VERSION, "cohort_sha256": digest(raw), "horizons": ["5d"],
                    "entry_modes": ["at_signal"], "asof_utc": "2026-12-07T06:00:00Z",
                    "corporate_action_process_date_span": ["2026-09-01", "2026-12-06"],
                    "actions": {CASE["case_id"]: {"at_signal": {"ABCD": [terminal, before, after], "QQQ": []}}},
                    "quotes": {window_key(plan.entry): {"ABCD": record(plan.entry, 10, 12, size=8)}}}
        source = json.dumps(evidence).encode()
        entry = {"symbol": "ABCD", "event_id": attrs["id"], "event_sha256": event_sha256(terminal),
                 "effective_date": attrs["effective_date"], "acquiree_cusip": attrs["acquiree_cusip"],
                 "usd_gross_per_share": "13.60", "cash_only": True, "effect": CASH_TERMINATION,
                 "sources": [{"url": "https://example.com/filing", "published_date": "2026-11-30"}], "note": "fixture"}
        review = {"contract": REVIEW_VERSION, "cohort_sha256": digest(raw), "execution_sha256": digest(source),
                  "dividend_basis": BASIS, "reviews": [entry]}

        def settled(terms, blob=source):
            return settle_horizons(raw, blob, action_review_raw=json.dumps(terms).encode() if terms else None)

        def primary(result):
            return next(x for x in result["ledger"] if x["group"] == "A" and x["scenario"] == "primary")

        self.assertEqual(primary(settled(None))["status"], "holding_adjustment_unavailable")
        found = primary(settled(review))
        self.assertEqual(found["status"], "cash_merger_settled")
        self.assertEqual((found["shares"], found["exit_shares"], found["cash_dividends"]), (8, 0, 0.8))
        self.assertIsNone(found["exit_price"])
        self.assertIsNone(found["exit_venue"])
        self.assertIsNone(found["exit_at"])
        self.assertTrue(found["cash_termination"]["entry_partial"])
        self.assertEqual(found["cash_termination"]["effective_date"], "2026-11-30")
        self.assertEqual(found["cash_termination"]["gross_receivable_usd"], 108.8)
        self.assertAlmostEqual(found["pnl"], 108.8 + 0.8 - 8 * 12 * 1.0002)
        self.assertEqual(found["reviewed_action_ids"], ["terminal"])

        def with_evidence(**changes):
            payload = json.dumps({**evidence, **changes}).encode()
            return settled({**review, "execution_sha256": digest(payload)}, payload)

        # Even a quote in the original exit window cannot turn a completed
        # merger into a market sale. Unfunded slots cannot receive proceeds.
        self.assertEqual(found, primary(with_evidence(quotes={**evidence["quotes"],
            window_key(plan.exit): {"ABCD": record(plan.exit, 999, 1000)}})))
        unfilled = primary(with_evidence(quotes={window_key(plan.entry): {
            "ABCD": {**plan.entry.to_dict(), "complete": True, "quotes": []},
        }}))
        self.assertEqual((unfilled["status"], unfilled["pnl"]), ("unfilled", 0))
        self.assertNotIn("cash_termination", unfilled)
        pending = with_evidence(asof_utc="2026-12-02T13:00:00Z",
                                corporate_action_process_date_span=["2026-09-01", "2026-12-01"])
        self.assertFalse(pending["ledger"])   # The comparison horizon is still pending.
        for update in ({"cash_only": False}, {"usd_gross_per_share": "13.61"}, {"acquiree_cusip": "123456708"}):
            with self.assertRaisesRegex(ValueError, "contradictory"):
                settled({**review, "reviews": [{**entry, **update}]})

        charts = {"entry": record(plan.entry, 10, 12, size=8), "exit": record(plan.exit, 900, 901)}
        deferred = CashMergerEntitlement("terminal", date(2026, 11, 30), None, 8, Fraction("13.6"), 0.8)
        charged = settle_position(plan.entry, plan.exit, charts, budget=1000, slippage_bps=10, fee_bps=9,
                                  adjust_holding=lambda _: deferred)
        self.assertAlmostEqual(charged.pnl, 108.8 + 0.8 - 8 * 12 * 1.001 * 1.0009)

    def test_cash_merger_on_an_execution_date_requires_resolved_intraday_order(self):
        plan = plan_windows(CASE, SCENARIOS["primary"], "5d", "at_signal")

        def check(effective, stamp=None, *, before=None):
            raw = {"kind": "cash_mergers", "event": {"id": "terminal", "effective_date": effective}}
            review = {"event_id": "terminal", "effective_date": effective, "effect": CASH_TERMINATION,
                      "usd_gross_per_share": "13.60", "effective_at_utc": stamp}
            return adjusted_position([*(before or []), raw], symbol="ABCD", shares=4, opened=plan.entry_trade_date,
                                     closed=plan.exit_trade_date, reviews={"terminal": review},
                                     entry_window=plan.entry, exit_window=plan.exit)

        self.assertIsNone(check("2026-11-25"))
        self.assertIsNone(check("2026-12-03"))
        self.assertIsNone(check("2026-11-24"))
        self.assertEqual(check("2026-12-04"), (4, 0))
        self.assertEqual(check("2026-12-03", plan.exit.end.isoformat()), (4, 0))
        self.assertIsNone(check("2026-12-03", (plan.exit.start + timedelta(seconds=1)).isoformat()))
        self.assertIsInstance(check("2026-12-03", (plan.exit.start - timedelta(seconds=1)).isoformat()),
                              CashMergerEntitlement)
        split = {"kind": "forward_splits", "event": {"id": "split", "symbol": "ABCD", "ex_date": "2026-11-27",
                 "old_rate": 1, "new_rate": 2}}
        self.assertEqual(check("2026-11-30", before=[split]).eligible_shares, 8)
        split["event"]["ex_date"] = "2026-11-30"
        self.assertIsNone(check("2026-11-30", before=[split]))

    def test_action_review_restores_cash_without_changing_execution_or_the_raw_event(self):
        plan = plan_windows(CASE, SCENARIOS["primary"], "5d", "at_signal")
        raw = json.dumps({"protocol": PROTOCOL, "scenarios": SCENARIOS, "budget": PAPER_BUDGET,
                          "cases": [CASE]}).encode()
        event = {"id": "foreign-div", "symbol": "ABCD", "cusip": "123456789", "ex_date": "2026-12-01",
                 "record_date": "2026-12-01", "payable_date": "2026-12-11", "rate": 0.375,
                 "special": False, "foreign": True}
        foreign = {"kind": "cash_dividends", "event": event}
        rename = {"kind": "name_changes", "event": {"id": "rename", "old_symbol": "ABCD", "new_symbol": "ABCD",
                   "old_cusip": "123456789", "new_cusip": "123456701", "process_date": "2026-12-04"}}
        acquirer = {"kind": "stock_mergers", "event": {"id": "acquirer", "acquirer_symbol": "ABCD",
                     "acquirer_cusip": "123456789", "acquiree_symbol": "EFGH", "effective_date": "2026-11-30"}}
        evidence = {"protocol": VERSION, "cohort_sha256": digest(raw), "horizons": ["5d"],
                    "entry_modes": ["at_signal"], "asof_utc": "2026-12-07T06:00:00Z",
                    "corporate_action_process_date_span": ["2026-09-01", "2026-12-06"],
                    "actions": {CASE["case_id"]: {"at_signal": {"ABCD": [foreign, rename, acquirer], "QQQ": []}}},
                    "quotes": {window_key(w): {"ABCD": record(w, 99, 100)} for w in (plan.entry, plan.exit)}}
        original = json.dumps(evidence).encode()

        def review(item, **fields):
            return {"symbol": "ABCD", "event_id": item["event"]["id"], "event_sha256": event_sha256(item),
                    "sources": [{"url": "https://www.example.com/primary", "published_date": "2026-12-04"}],
                    "note": "Independent binding fixture", **fields}

        proof = {"contract": REVIEW_VERSION, "cohort_sha256": digest(raw), "execution_sha256": digest(original),
                 "dividend_basis": BASIS, "reviews": [
                    review(foreign, effect="regular_cash_dividend_usd_gross", effective_date="2026-12-01",
                           cusip=event["cusip"], usd_gross_per_share="0.50", record_date="2026-12-01",
                           payable_date="2026-12-11"),
                    review(rename, effect="same_symbol_one_for_one", effective_date="2026-12-04",
                           old_cusip="123456789", new_cusip="123456701", exchange_ratio="1"),
                    review(acquirer, effect="acquirer_existing_common_unchanged", effective_date="2026-11-30",
                           acquirer_cusip="123456789", acquiree_symbol="EFGH"),
                 ]}

        def position(payload, body=original):
            settled = settle_horizons(raw, body, action_review_raw=json.dumps(payload).encode() if payload else None)
            return next(x for x in settled["ledger"] if x["group"] == "A" and x["scenario"] == "primary")

        before, after = position(None), position(proof)
        self.assertEqual(before["status"], "holding_adjustment_unavailable")
        self.assertEqual((after["shares"], after["exit_shares"], after["cash_dividends"]), (6, 6, 3))
        self.assertEqual(after["reviewed_action_ids"], ["acquirer", "foreign-div", "rename"])
        self.assertEqual(before["entry_at"], after["entry_at"])
        self.assertEqual(json.loads(original)["actions"][CASE["case_id"]]["at_signal"]["ABCD"][0]["event"]["rate"], 0.375)
        with self.assertRaisesRegex(ValueError, "does not match"):
            position(proof, original + b" ")
        for field, value, message in (
            ("event_sha256", "wrong", "absent, different or ambiguous"),
            ("record_date", "2026-12-02", "contradictory"),
            ("cusip", "1234567890", "contradictory"),
            ("sources", [{"url": "https://example.com/after", "published_date": "2026-12-07"}], "missing dated"),
        ):
            changed = deepcopy(proof)
            changed["reviews"][0][field] = value
            with self.assertRaisesRegex(ValueError, message):
                position(changed)
        changed = deepcopy(proof)
        changed["reviews"][1]["exchange_ratio"] = "2"
        with self.assertRaisesRegex(ValueError, "contradictory"):
            position(changed)
        duplicate = {**foreign, "event": {**event, "rate": 0.25}}
        altered = deepcopy(evidence)
        altered["actions"][CASE["case_id"]]["at_signal"]["ABCD"].append(duplicate)
        conflict = json.dumps(altered).encode()
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            position({**proof, "execution_sha256": digest(conflict)}, conflict)
        shorter = json.dumps({**evidence, "corporate_action_process_date_span": ["2026-09-01", "2026-12-02"]}).encode()
        self.assertIsNone(position({**proof, "execution_sha256": digest(shorter)}, shorter)["pnl"])

    def test_default_settlement_does_not_assume_cover_through_exit_day(self):
        plan = plan_windows(CASE, SCENARIOS["primary"], "first_close", "at_signal")
        raw = json.dumps({"protocol": PROTOCOL, "scenarios": SCENARIOS, "budget": PAPER_BUDGET,
                          "cases": [CASE]}).encode()
        evidence = {"protocol": VERSION, "cohort_sha256": digest(raw), "horizons": ["first_close"],
                    "entry_modes": ["at_signal"], "asof_utc": "2026-11-25T21:25:00+00:00",
                    "corporate_action_process_date_span": ["2026-09-01", "2026-11-24"],
                    "actions": {CASE["case_id"]: {"at_signal": {"ABCD": [], "QQQ": []}}},
                    "quotes": {window_key(w): {"ABCD": record(w, 99, 100)} for w in (plan.entry, plan.exit)}}
        result = settle_horizons(raw, json.dumps(evidence).encode())
        funded = next(x for x in result["daily"] if x["group"] == "A" and x["scenario"] == "primary")
        self.assertTrue(funded["mature"])
        self.assertIsNone(funded["return"])
        no_position = next(x for x in result["daily"] if x["group"] == "B" and x["scenario"] == "primary")
        self.assertEqual(no_position["return"], 0)
        evidence.update(asof_utc="2026-11-26T05:15:00+00:00",
                        corporate_action_process_date_span=["2026-09-01", "2026-11-25"])
        result = settle_horizons(raw, json.dumps(evidence).encode())
        funded = next(x for x in result["daily"] if x["group"] == "A" and x["scenario"] == "primary")
        self.assertIsNotNone(funded["return"])

    def test_exit_dates_follow_trade_calendar_covering_holiday_and_early_close(self):
        scenario = SCENARIOS["primary"]
        close = plan_windows(CASE, scenario, "first_close", "at_signal")
        self.assertEqual(close.exit.end.isoformat(), "2026-11-25T21:00:00+00:00")
        morning = plan_windows(CASE, scenario, "next_open", "at_signal")
        self.assertEqual(morning.exit.start.isoformat(), "2026-11-25T14:30:00+00:00")
        delayed = plan_windows(CASE, scenario, "next_open", "wait_open")
        self.assertEqual(delayed.entry.start, morning.exit.start)
        self.assertEqual(delayed.exit.start.isoformat(), "2026-11-27T14:30:00+00:00")
        five = plan_windows(CASE, scenario, "5d", "at_signal")
        self.assertEqual(five.exit.end.isoformat(), "2026-12-03T21:00:00+00:00")
        post = {**CASE, "phase": "post_market", "report_available_at": "2026-11-25T22:15:00+00:00"}
        self.assertEqual(plan_windows(post, scenario, "first_close", "at_signal").exit.end.isoformat(),
                         "2026-11-27T18:00:00+00:00")
        for horizon in ("20d", "60d", "120d"):
            plan = plan_windows(CASE, scenario, horizon, "at_signal")
            self.assertGreater(plan.exit.start, five.exit.end)

    def test_split_and_cash_have_real_share_basis_and_no_entry_day_entitlement(self):
        actions = [
            {"kind": "cash_dividends", "event": {"id": "ex_entry", "symbol": "ABCD",
                                                "ex_date": "2026-11-25", "rate": 9, "foreign": False}},
            {"kind": "forward_splits", "event": {"id": "split", "symbol": "ABCD", "ex_date": "2026-11-27",
                                                "old_rate": 1, "new_rate": 2}},
            {"kind": "cash_dividends", "event": {"id": "dividend", "symbol": "ABCD",
                                                "ex_date": "2026-12-01", "currency": "USD", "rate": 0.5}},
        ]
        plan = plan_windows(CASE, SCENARIOS["primary"], "5d", "at_signal")

        def adjust(shares):
            return adjusted_position(actions, symbol="ABCD", shares=shares, opened=plan.entry_trade_date,
                                     closed=plan.exit_trade_date)

        trade = {"entry": record(plan.entry, 99, 100), "exit": record(plan.exit, 55, 56, size=24)}
        found = settle_position(plan.entry, plan.exit, trade, budget=1000, slippage_bps=0, fee_bps=0,
                                adjust_holding=adjust)
        self.assertEqual((found.shares, found.exit_shares, found.cash_dividends, found.pnl), (10, 20, 10, 110))
        trade["exit"]["quotes"][0]["bs"] = 12
        held = settle_position(plan.entry, plan.exit, trade, budget=1000, slippage_bps=0, fee_bps=0,
                               adjust_holding=adjust)
        self.assertEqual((held.status, held.pnl), ("exit_partial_unknown_remainder", None))
        self.assertIsNone(adjusted_position(
            [{"kind": "reverse_splits", "event": {"id": "rev", "symbol": "ABCD", "ex_date": "2026-11-30",
                                                 "old_rate": 3, "new_rate": 1}}],
            symbol="ABCD", shares=10, opened=date(2026, 11, 25), closed=date(2026, 12, 3),
        ))

    def test_actual_time_order_does_not_put_a_fraction_before_the_whole_second(self):
        plan = plan_windows(CASE, SCENARIOS["primary"], "next_open", "at_signal")
        entry = record(plan.entry, 95, 100)
        first = entry["quotes"][0]
        first["t"] = plan.entry.start.strftime("%Y-%m-%dT%H:%M:%SZ")
        entry["quotes"].insert(0, {**first, "t": first["t"].replace("Z", ".000000001Z"), "ap": 110})
        result = settle_position(plan.entry, plan.exit, {"entry": entry, "exit": record(plan.exit, 110, 111)},
                                 budget=1000, slippage_bps=0, fee_bps=0, adjust_holding=lambda shares: (shares, 0))
        self.assertEqual(result.entry_price, 100)

    def test_pending_and_mature_missing_evidence_are_distinct_from_cash(self):
        raw = json.dumps({"protocol": PROTOCOL, "scenarios": SCENARIOS, "budget": PAPER_BUDGET,
                          "cases": [CASE]}).encode()
        plan = plan_windows(CASE, SCENARIOS["primary"], "next_open", "at_signal")
        evidence = {"protocol": VERSION, "cohort_sha256": digest(raw), "horizons": ["first_close", "next_open"],
                    "entry_modes": ["at_signal"], "asof_utc": (plan.exit.end + DATA_DELAY).isoformat(),
                    "actions": {CASE["case_id"]: {"at_signal": {"ABCD": [], "QQQ": []}}},
                    "quotes": {window_key(plan.entry): {"ABCD": record(plan.entry, 99, 100)}}}
        result = settle_horizons(raw, json.dumps(evidence).encode())
        states = {(r["horizon"], r["group"]): r for r in result["daily"] if r["scenario"] == "primary"}
        self.assertIsNone(states["first_close", "B"]["return"])
        self.assertFalse(states["first_close", "B"]["mature"])
        self.assertEqual(states["next_open", "B"]["return"], 0)
        self.assertEqual(states["next_open", "A"]["unknown_outcomes"], 1)
        self.assertIsNone(states["next_open", "A"]["return"])
        trade = next(r for r in result["ledger"] if r["group"] == "A" and r["scenario"] == "primary")
        self.assertEqual(trade["status"], "exit_unavailable")
        with self.assertRaisesRegex(ValueError, "not bound"):
            settle_horizons(raw + b" ", json.dumps(evidence).encode())

    def test_capture_fetches_only_mature_exact_windows_and_reuses_the_exit(self):
        raw = json.dumps({"protocol": PROTOCOL, "scenarios": SCENARIOS, "budget": PAPER_BUDGET,
                          "cases": [CASE]}).encode()

        def history(_client, symbols, *, kind, feed, start, end):
            return {s: [] for s in symbols}

        with patch("scripts.evaluate_session_horizons.historical_events", side_effect=history) as price, patch(
            "scripts.evaluate_session_horizons._action_rows", return_value=({"ABCD": [], "QQQ": []}, ["first", "last"]),
        ):
            asof = datetime(2026, 11, 27, 2, tzinfo=timezone.utc)
            evidence = capture(raw, Mock(), horizons=["first_close", "5d", "20d"], entry_modes=["at_signal"], asof=asof)
        self.assertEqual(price.call_count, 3)
        self.assertTrue(all(call.kwargs["end"] + DATA_DELAY <= asof for call in price.call_args_list))
        self.assertEqual(len(evidence["quotes"]), 3)

    def test_extend_same_clock_retains_explicit_empty_quotes_and_action_receipts(self):
        raw = json.dumps({"protocol": PROTOCOL, "scenarios": SCENARIOS, "budget": PAPER_BUDGET,
                          "cases": [CASE]}).encode()
        start = datetime(2026, 12, 7, 6, tzinfo=timezone.utc)
        with patch("scripts.evaluate_session_horizons.historical_events",
                   side_effect=lambda client, symbols, **kw: {s: [] for s in symbols}) as price, patch(
            "scripts.evaluate_session_horizons._action_rows", return_value=({"ABCD": [], "QQQ": []},
                                                                          ["2026-08-01", "2026-12-06"]),
        ) as actions:
            first = capture(raw, Mock(), horizons=["first_close"], entry_modes=["at_signal"], asof=start)
            price.reset_mock()
            actions.reset_mock()
            reuse = json.dumps(first).encode()
            extended = capture(raw, Mock(), horizons=["first_close", "after_first_close_open"],
                               entry_modes=["at_signal"], asof=start, reuse_raw=reuse)
            price.assert_called_once()
            actions.assert_not_called()
            self.assertEqual(price.call_args.kwargs["start"].date(), date(2026, 11, 27))
            self.assertTrue(extended["reused_actions"])
            self.assertEqual((extended["reused_quote_slots"], extended["new_quote_slots"]), (6, 2))
            self.assertEqual(extended["reused_execution_sha256"], digest(reuse))
            for key in first["quotes"]:
                self.assertEqual(extended["quotes"][key], first["quotes"][key])
            with self.assertRaisesRegex(ValueError, "same frozen cohort and maturity clock"):
                capture(raw, Mock(), horizons=["first_close"], entry_modes=["at_signal"],
                        asof=start + timedelta(days=1), reuse_raw=reuse)
            with self.assertRaisesRegex(ValueError, "offline extension is missing a required frozen quote window"):
                capture(raw, None, horizons=["after_first_close_open"], entry_modes=["at_signal"], asof=start, reuse_raw=reuse)
            offline = capture(raw, None, horizons=["first_close", "after_first_close_open"], entry_modes=["at_signal"],
                              asof=start, reuse_raw=json.dumps(extended).encode())
            self.assertEqual(offline["quotes"], extended["quotes"])
            self.assertEqual((offline["reused_quote_slots"], offline["new_quote_slots"]), (8, 0))
