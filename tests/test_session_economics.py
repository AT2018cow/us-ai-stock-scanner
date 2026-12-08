import hashlib
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from ai_value_scanner.research.session_economics import (
    PAPER_BUDGET, PROTOCOL, SCENARIOS, capture_requirements, freeze_session_portfolios, settle_session_portfolios,
)
from ai_value_scanner.research.session_execution import execution_windows, settle_position
from ai_value_scanner.session_selection import SESSION_SELECTION_VERSION
from scripts.evaluate_session_research import _capture, read_execution, write_execution


def quotes(window, *, bid=100, ask=101, shares=50):
    return {**window.to_dict(), "complete": True, "quotes": [
        {"t": window.start.isoformat(), "bp": bid, "ap": ask,
         "bs": shares, "as": shares, "bx": "Q", "ax": "P"},
    ]}


class SessionExecutionTests(unittest.TestCase):
    def test_historical_freeze_requires_both_entry_windows_to_fit_before_same_phase_end(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def freeze(day, cutoff_hour, cutoff_minute, *, smoke):
                cutoff = datetime.fromisoformat(f"{day}T{cutoff_hour:02}:{cutoff_minute:02}:00+00:00")
                identity = {"trade_date": day, "phase": "post_market", "feed": "sip", "cutoff_utc": cutoff.isoformat()}
                files = {}
                for name, payload in (
                    ("coverage.json", {"coverage": {"AAA": "scored"}}),
                    ("market.json", {**identity, "mode": "historical_research",
                                     "simulated_available_at_utc": (cutoff + timedelta(minutes=15)).isoformat()}),
                ):
                    raw = json.dumps(payload).encode()
                    (root / name).write_bytes(raw)
                    files[name] = hashlib.sha256(raw).hexdigest()
                (root / "run_manifest.json").write_text(json.dumps({
                    **identity, "contract": SESSION_SELECTION_VERSION, "baseline_trade_date": "2026-11-25",
                    "clock_mode": "historical_research", "clock_delay_seconds": 900, "files_sha256": files,
                    "official_comparison_members": ["AAA"], "repriced_comparison_members": ["AAA"],
                    "shortlist": ["AAA"], "universe_mode": "fixture", "attention_cap": 15,
                }))
                return json.loads(freeze_session_portfolios([root], smoke=smoke))["cases"][0]

            with self.assertRaisesRegex(ValueError, "same-phase primary and stress"):
                freeze("2026-11-27", 22, 0, smoke=False)
            with self.assertRaisesRegex(ValueError, "same-phase primary and stress"):
                freeze("2026-11-27", 21, 31, smoke=True)
            early = freeze("2026-11-27", 21, 30, smoke=True)
            stress, _ = capture_requirements(early, SCENARIOS["stress"])
            self.assertEqual(stress.end.isoformat(), "2026-11-27T22:00:00+00:00")
            normal = freeze("2026-11-30", 22, 0, smoke=False)
            self.assertEqual(normal["phase"], "post_market")

    def test_later_capture_checks_and_reuses_exact_entry_windows_without_downloading_them(self):
        case = {"case_id": "example", "trade_date": "2026-12-04", "phase": "pre_market", "signal_feed": "sip",
                "report_available_at": "2026-12-04T13:45:00+00:00", "groups": {"A": ["OLD"], "B": [], "C": ["NEW"]}}
        raw = json.dumps({"protocol": PROTOCOL, "budget": PAPER_BUDGET, "scenarios": SCENARIOS, "cases": [case]}).encode()

        def reply(_, symbols, *, kind, feed, start, end):
            self.assertEqual((kind, feed), ("quotes", "sip"))
            return {name: [] if name == "OLD" else [{"t": start.isoformat(), "bp": 100, "ap": 101}]
                    for name in symbols}

        client = Mock()
        with patch("scripts.evaluate_session_research.datetime", wraps=datetime) as clock, patch(
            "scripts.evaluate_session_research.historical_events", side_effect=reply,
        ) as provider, patch("scripts.evaluate_session_research._actions", side_effect=lambda _client, names, *_span: {
            name: [] for name in names
        }) as actions:
            clock.now.return_value = datetime.fromisoformat("2026-12-04T14:21:00+00:00")
            first = _capture(raw, client)
            self.assertEqual(provider.call_count, 2)
            self.assertFalse(actions.called)
            raw_first = json.dumps(first).encode()
            clock.now.return_value = datetime.fromisoformat("2026-12-04T21:21:00+00:00")
            provider.reset_mock()
            later = _capture(raw, client, reuse_entry=raw_first)
            self.assertEqual((provider.call_count, actions.call_count), (1, 1))
            self.assertEqual(provider.call_args.kwargs["start"].isoformat(), "2026-12-04T20:55:00+00:00")
            self.assertEqual(later["reused_entry_evidence_sha256"], hashlib.sha256(raw_first).hexdigest())
            self.assertEqual(later["reused_entry_window_symbols"], 6)
            for recorded, final in zip(first["cases"]["example"].values(), later["cases"]["example"].values()):
                for symbol, row in recorded.items():
                    self.assertEqual(row["entry"], final[symbol]["entry"])
                    self.assertIn("exit", final[symbol])
            self.assertEqual(later["cases"]["example"]["primary"]["OLD"]["entry"]["quotes"], [])
            corrupted = json.loads(raw_first)
            corrupted["cases"]["example"]["primary"]["NEW"]["entry"]["quotes"][0]["t"] = "2026-12-04T14:21:00+00:00"
            with self.assertRaisesRegex(ValueError, "differ from the observed bound window"):
                _capture(raw, client, reuse_entry=json.dumps(corrupted).encode())
            with self.assertRaisesRegex(ValueError, "does not match the frozen quote study"):
                _capture(raw + b" ", client, reuse_entry=raw_first)

    def test_compressed_evidence_preserves_exact_protocol_bytes(self):
        payload = {"source": "冻结报价", "cases": {"one": [{"bp": 101.2, "ap": 101.3}]}}
        with tempfile.TemporaryDirectory() as directory:
            plain, compressed, retry = (Path(directory) / name for name in ("data.json", "data.json.gz", "retry.json.gz"))
            for path in (plain, compressed, retry):
                write_execution(path, payload)
            self.assertEqual(read_execution(compressed), plain.read_bytes())
            self.assertEqual(compressed.read_bytes(), retry.read_bytes())
            with self.assertRaises(FileExistsError):
                write_execution(compressed, {"cases": {}})

    def test_after_regular_cutoff_rolls_through_weekend(self):
        friday = datetime(2026, 12, 4, 20, 53, tzinfo=timezone.utc)
        entry, exit = execution_windows(date(2026, 12, 4), friday, entry_feed="sip", latency_minutes=5)
        self.assertEqual(entry.start.hour, 20)
        self.assertEqual(exit.start, datetime(2026, 12, 7, 20, 55, tzinfo=timezone.utc))

    def test_spread_depth_missing_cash_and_action_statuses(self):
        ready = datetime(2026, 12, 4, 13, tzinfo=timezone.utc)
        entry, exit = execution_windows(date(2026, 12, 4), ready, entry_feed="sip", latency_minutes=5)
        record = {"entry": quotes(entry, shares=4), "exit": quotes(exit, bid=104, ask=105, shares=50),
                  "corporate_action_status": "none_in_holding_window"}
        result = settle_position(entry, exit, record, budget=1000, slippage_bps=0, fee_bps=0)
        self.assertEqual((result.status, result.dollars_invested, result.pnl), ("entry_partial", 404, 12))
        self.assertEqual((result.entry_venue, result.exit_venue), ("P", "Q"))
        result = settle_position(entry, exit, {**record, "exit": quotes(exit, shares=1)},
                                 budget=1000, slippage_bps=0, fee_bps=0)
        self.assertEqual((result.status, result.pnl), ("exit_partial_unknown_remainder", None))
        result = settle_position(entry, exit, {**record, "entry": {**quotes(entry), "quotes": []}},
                                 budget=1000, slippage_bps=0, fee_bps=0)
        self.assertEqual((result.status, result.pnl), ("unfilled", 0))
        result = settle_position(entry, exit, None, budget=1000, slippage_bps=0, fee_bps=0)
        self.assertEqual((result.status, result.pnl), ("entry_unavailable", None))
        result = settle_position(entry, exit, {**record, "corporate_action_status": "requires_adjustment"},
                                 budget=1000, slippage_bps=0, fee_bps=0)
        self.assertEqual((result.status, result.pnl), ("holding_adjustment_unavailable", None))

    def test_legacy_quote_depth_requires_lot_evidence(self):
        ready = datetime(2025, 10, 3, 13, tzinfo=timezone.utc)
        entry, exit = execution_windows(ready.date(), ready, entry_feed="sip", latency_minutes=5)
        record = {"entry": quotes(entry, shares=1), "exit": quotes(exit, shares=1),
                  "corporate_action_status": "none_in_holding_window"}
        pending = settle_position(entry, exit, record, budget=1000, slippage_bps=0, fee_bps=0)
        self.assertEqual(pending.status, "entry_unknown_quote_size_unit")
        outcome = settle_position(entry, exit, {**record, "round_lot_shares": 100},
                                  budget=1000, slippage_bps=0, fee_bps=0)
        self.assertEqual(outcome.shares, 9)

    def test_missing_portfolio_outcome_does_not_pollute_other_pairs(self):
        case = {"case_id": "example", "trade_date": "2026-12-04", "phase": "pre_market",
                "signal_feed": "sip", "delay_seconds": 900, "universe_mode": "fixture",
                "report_available_at": "2026-12-04T13:45:00+00:00", "cap": 15,
                "groups": {"A": ["OLD"], "B": [], "C": ["NEW"]}}
        raw = json.dumps({"protocol": PROTOCOL, "scope": "engineering_smoke", "budget": PAPER_BUDGET,
                          "scenarios": SCENARIOS, "cases": [case]}).encode()
        entry, exit = capture_requirements(case, SCENARIOS["primary"])
        archive = {"protocol": PROTOCOL, "cohort_sha256": hashlib.sha256(raw).hexdigest(),
                   "cases": {"example": {"primary": {"NEW": {
                       "entry": quotes(entry), "exit": quotes(exit, bid=102, ask=103),
                       "corporate_action_status": "none_in_holding_window",
                   }}}}}
        results = settle_session_portfolios(raw, json.dumps(archive).encode())
        primary = {r["group"]: r for r in results["daily"] if r["scenario"] == "primary"}
        self.assertIsNone(primary["A"]["return"])
        self.assertEqual(primary["B"]["cash_slots"], 15)
        self.assertEqual(primary["B"]["return"], 0)
        self.assertGreater(primary["C"]["return"], 0)
        pairs = {r["pair"]: r for r in results["pairs"] if r["scenario"] == "primary"}
        self.assertEqual(pairs["C-A"]["n"], 0)
        self.assertEqual(pairs["C-B"]["n"], 1)
        self.assertEqual(pairs["C-B"]["bootstrap_95pct"], [None, None])
        with self.assertRaisesRegex(ValueError, "not bound"):
            settle_session_portfolios(raw + b" ", json.dumps(archive).encode())

    def test_fixed_five_keeps_unused_cash_but_does_not_invent_a_quality_comparison(self):
        case = {"case_id": "example", "trade_date": "2026-12-04", "phase": "pre_market",
                "signal_feed": "sip", "delay_seconds": 900, "universe_mode": "fixture",
                "report_available_at": "2026-12-04T13:45:00+00:00", "cap": 5,
                "discovery_scope": "outside_official_pool", "observable_count": 2,
                "prior_quality_coverage": 0, "unconfirmed_up_count": 1,
                "groups": {"D": ["NEW"], "E": [], "F": []}}
        raw = json.dumps({"protocol": PROTOCOL, "scope": "fixed_clock", "budget": PAPER_BUDGET,
                          "scenarios": SCENARIOS, "cases": [case]}).encode()
        entry, exit = capture_requirements(case, SCENARIOS["primary"])
        archive = {"protocol": PROTOCOL, "cohort_sha256": hashlib.sha256(raw).hexdigest(),
                   "cases": {"example": {"primary": {"NEW": {
                       "entry": quotes(entry), "exit": quotes(exit, bid=105, ask=106),
                       "corporate_action_status": "none_in_holding_window",
                   }}}}}
        result = settle_session_portfolios(raw, json.dumps(archive).encode())
        d = next(row for row in result["daily"] if row["group"] == "D" and row["scenario"] == "primary")
        self.assertEqual(d["cash_slots"], 4)
        self.assertLessEqual(d["funding_ratio"], 0.2)
        pairs = {row["pair"]: row for row in result["pairs"] if row["scenario"] == "primary"}
        self.assertEqual(pairs["F-D"]["n"], 1)
        self.assertEqual(pairs["F-E"]["n"], 0)
        self.assertEqual(pairs["F-E"]["unobserved_prior_quality_days"], 1)
