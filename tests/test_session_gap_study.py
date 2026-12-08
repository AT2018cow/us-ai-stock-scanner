from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai_value_scanner.research.session_gap_study import (
    continuation, continuation_window, first_synchronized_mark, historical_borrow, outside_discovery,
    settled_discovery_comparisons,
)
from ai_value_scanner.session_calendar import Phase, Venue, trading_windows
from ai_value_scanner.session_capture import SLICE_VERSION
from ai_value_scanner.session_gap import load_gap_references


class SessionGapStudyTests(unittest.TestCase):
    def test_detection_does_not_use_liquidity_or_policy_flags_for_denominator(self):
        clock = datetime(2026, 12, 7, 2, 15, tzinfo=timezone.utc)
        rows = []
        for symbol, moves in (("X", (0.04, 0.04, 0.05)), ("Y", (0.04, 0.05, 0.07)),
                              ("Z", (0.02, 0.01, 0.04))):
            for i, move in enumerate(moves):
                match = symbol == "X" and i == 2
                rows.append({"symbol": symbol, "cutoff_utc": (clock + i * timedelta(minutes=5)).isoformat(),
                             "price_intervals": {"within_phase": {"excess": move}},
                             "v1": ["no_signal", None], "v2": ["research_lead", "up"] if match else ["no_signal", None]})
        result = outside_discovery(rows, dict.fromkeys(("X", "Y", "Z"), "outside_official_pool"))
        self.assertEqual((result["event_denominator"], result["tail_events"]), (2, 1))
        self.assertEqual(result["v1"]["detection_rate"], 0)
        self.assertEqual(result["v2"]["detection_rate"], 0.5)
        self.assertEqual(result["v2"]["confirmed_rate"], 0)

    def test_endpoint_available_with_partial_path_but_drawdown_is_unknown(self):
        incomplete = continuation(side="up", anchor=[100, 100], confirmed=[105, 100], target=[106, 101],
                                  path=[[103, 100], None], expected_windows=2)
        self.assertTrue(incomplete["continues"])
        self.assertIsNone(incomplete["sampled_adverse_excess"])
        complete = continuation(side="up", anchor=[100, 100], confirmed=[105, 100], target=[109, 100],
                                path=[[110, 100], [108, 100]], expected_windows=2)
        self.assertAlmostEqual(complete["sampled_adverse_excess"], 108 / 110 - 1)
        self.assertAlmostEqual(complete["incremental_excess"], 109 / 105 - 1)
        start, end = continuation_window(date(2026, 12, 4), "post_market")
        self.assertEqual((start.date(), start.hour, start.minute), (date(2026, 12, 7), 14, 30))
        self.assertEqual(end - start, timedelta(minutes=5))

    def test_fixed_budget_difference_and_funded_swap_are_distinct(self):
        case = {"case_id": "sample", "trade_date": "2026-12-07", "phase": "regular", "signal_feed": "sip",
                "universe_mode": "test", "groups": {"A": ["X"], "B": ["X"], "C": ["Y"]}}
        cohort = {"cases": [case], "budget": 100, "scenarios": {"primary": {}}}
        daily, ledger = [], []
        for group, symbol, invested, pnl in (("B", "X", 40, -1), ("C", "Y", 20, 1)):
            key = {"case_id": "sample", "scenario": "primary", "group": group}
            ledger.append({**key, "symbol": symbol, "dollars_invested": invested, "pnl": pnl})
            daily.append({**key, "return": pnl / 100, "funding_ratio": invested / 100})
        result, = settled_discovery_comparisons(cohort, {"daily": daily, "ledger": ledger})
        self.assertAlmostEqual(result["C_minus_B"], 0.02)
        self.assertAlmostEqual(result["per_dollar_added_minus_removed"], 0.075)
        self.assertEqual(result["matched_swap_slots"], 1)

    def test_adjacent_tail_rejects_wrong_security_and_split_across_trading_dates(self):
        day = date(2026, 12, 8)
        window = next(part for part in trading_windows(day, Venue.NYSE_ARCA) if part.phase == Phase.OVERNIGHT)
        prior = next(part for part in trading_windows(day - timedelta(days=1), Venue.NYSE_ARCA)
                     if part.phase == Phase.POST_MARKET)
        quote = {"t": (prior.end - timedelta(seconds=10)).isoformat(), "bp": 99, "ap": 101, "bs": 25, "as": 25}
        data = {
            "version": SLICE_VERSION, "feed": "sip", "trade_date": prior.trade_date.isoformat(),
            "phase": prior.phase, "universe_sha256": "0" * 64, "start": (prior.end - timedelta(minutes=5)).isoformat(),
            "end": prior.end.isoformat(), "requested_at_utc": prior.end.isoformat(),
            "received_at_utc": (prior.end + timedelta(minutes=20)).isoformat(),
            "security_ids": {"X": "stock-X", "Y": "previous-Y", "Z": "stock-Z"},
            "quotes": {name: [quote] for name in ("X", "Y", "Z", "QQQ")},
            "trades": {name: [] for name in ("X", "Y", "Z", "QQQ")},
        }
        basis = {name: {"source": "fixture", "verified_at_utc": prior.end.isoformat()}
                 for name in ("X", "Y", "Z", "QQQ")}
        prices = {name: {"splits": [(day.isoformat(), 2)] if name == "Z" else []} for name in basis}
        with TemporaryDirectory() as temp:
            path = Path(temp) / "prior-slice.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            _, result = load_gap_references(
                path, window=window, feed="sip", price_basis=basis, daily_history=prices,
                identities={"X": "stock-X", "Y": "replacement-Y", "Z": "stock-Z"},
                delay=timedelta(minutes=20), capture_clock=True,
            )
        self.assertEqual(set(result), {"X"})

    def test_historical_borrow_is_bound_to_account_share_and_observation_clock(self):
        now = datetime(2026, 12, 8, 2, tzinfo=timezone.utc)
        valid = {"brokerage": "recorded", "symbol": "X", "security_id": "A", "annualized_fee": 0.05,
                 "shortable": True, "observed_at_utc": now.isoformat(),
                 "expires_at_utc": (now + timedelta(minutes=30)).isoformat()}
        securities = {"X": {"security_id": "A"}}
        expired = {**valid, "expires_at_utc": now.isoformat()}
        wrong_issuer = {**valid, "security_id": "B"}
        self.assertEqual(historical_borrow([expired, wrong_issuer], securities, now, brokerage="recorded"), {})
        self.assertEqual(historical_borrow([valid, expired], securities, now, brokerage="recorded"), {"X": valid})

    def test_later_borrow_denial_does_not_require_a_fee(self):
        now = datetime(2026, 12, 8, 2, tzinfo=timezone.utc)
        denial = {"brokerage": "recorded", "symbol": "X", "security_id": "A", "shortable": False,
                  "observed_at_utc": now.isoformat(), "expires_at_utc": (now + timedelta(minutes=30)).isoformat()}
        grant = {**denial, "shortable": True, "annualized_fee": 0.05,
                 "observed_at_utc": (now - timedelta(minutes=5)).isoformat()}
        self.assertEqual(historical_borrow([denial, grant], {"X": {"security_id": "A"}}, now,
                                           brokerage="recorded"), {"X": denial})

    def test_unpriceable_alert_is_not_a_false_positive(self):
        now = datetime(2026, 12, 8, 2, tzinfo=timezone.utc)
        row = {"symbol": "X", "cutoff_utc": now.isoformat(), "price_intervals": {},
               "v1": ["research_lead", "up"], "v2": ["unavailable", None]}
        result = outside_discovery([row], {"X": "outside_official_pool"})
        self.assertEqual(result["v1"]["unpriceable_alerts"], 1)
        self.assertEqual(result["v1"]["alert_denominator"], 0)
        self.assertIsNone(result["v1"]["unmatched_per_100"])

    def test_continuation_mark_rejects_wide_quote_before_valid_pair(self):
        start = datetime(2026, 12, 8, 14, 30, tzinfo=timezone.utc)

        def quote(offset, bid, ask):
            return {"t": (start + timedelta(seconds=offset)).isoformat(), "bp": bid, "ap": ask, "bs": 5, "as": 5}

        self.assertEqual(first_synchronized_mark([quote(1, 109.9, 110.1)],
                         [quote(0, 80, 100), quote(2, 99.9, 100.1)], start, start + timedelta(minutes=5)), [110, 100])

    def test_regular_open_evidence_matches_overnight_and_post_market_target(self):
        from scripts.evaluate_session_gap_study import opening_target_quotes

        start, end = continuation_window(date(2026, 12, 8), "overnight")
        self.assertEqual((start, end), continuation_window(date(2026, 12, 7), "post_market"))
        with TemporaryDirectory() as temp:
            path = Path(temp) / "regular.json"
            history = {"feed": "sip", "start": start.isoformat(), "end": end.isoformat(),
                       "security_ids": {"X": "stock-A", "Y": "old-Y"}}
            path.write_text(json.dumps({"history": history}), encoding="utf-8")
            cases = {"renamed_case": {"phase": "regular", "market": str(path), "cutoff_utc": end.isoformat()}}
            with patch("scripts.evaluate_session_gap_study.load_market_archive",
                       return_value=(b"", {"history": history, "quotes": {"QQQ": [], "X": [], "Y": []}})):
                self.assertEqual(opening_target_quotes(cases, {path: "pinned"}, start=start, end=end, feed="sip",
                                 identities={"X": "stock-A", "Y": "new-Y"}), {"X": ([], [])})
                with self.assertRaisesRegex(ValueError, "not covered"):
                    opening_target_quotes(cases, {}, start=start, end=end, feed="sip", identities={"X": "stock-A"})

    def test_wide_scope_fails_before_reading_an_unlisted_shard(self):
        from scripts.evaluate_session_gap_study import wide_capture_check

        with TemporaryDirectory() as temp:
            root = Path(temp)
            directory = root / "wide_sip_20261207" / "full"
            directory.mkdir(parents=True)
            measurement = directory / "measurements.json"
            measurement.write_text("{}", encoding="utf-8")
            (directory / "shard-extra.json").write_text("{}", encoding="utf-8")
            with patch("scripts.evaluate_session_gap_study.SOURCE", root), self.assertRaisesRegex(
                    ValueError, "shard-extra.json"):
                wide_capture_check({measurement: "pinned"})
