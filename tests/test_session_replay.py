import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ai_value_scanner.session_replay import replay_discovery


class SessionReplayTests(unittest.TestCase):
    def test_sparse_fixed_clock_capture_never_falls_back_to_late_quotes_for_open(self):
        start = datetime(2026, 12, 7, 2, tzinfo=timezone.utc)

        def stamp(minutes):
            return (start + timedelta(minutes=minutes)).isoformat()

        def quote(minutes, price):
            return {"t": stamp(minutes), "bp": price - 0.01, "ap": price + 0.01, "bs": 10, "as": 10}

        payload = {
            "schema_version": 1, "checked_at_utc": stamp(100),
            "history": {"feed": "sip", "start": stamp(0), "end": stamp(60),
                        "tail_start": stamp(50), "anchor_end": stamp(2),
                        "sampling_mode": "fixed_clock_anchor_and_tail"},
            "quotes": {"QQQ": [quote(1, 100), quote(54, 100), quote(59, 100)],
                       "NEW": [quote(51, 100), quote(54, 103), quote(59, 104)]},
            "trades": {"QQQ": [], "NEW": []},
        }
        basis = {"trade_date": "2026-12-07", "symbols": {
            s: {"verified_at_utc": stamp(0), "source": "fixture", "reference_close": 100}
            for s in ("QQQ", "NEW")
        }}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "archive.json"
            path.write_text(json.dumps(payload))
            result = replay_discovery(path, delay_seconds=900, input_basis=basis)
            self.assertEqual(result["sampling_mode"], "fixed_clock_anchor_and_tail")
            self.assertEqual(result["rows"][0]["reason"], "synchronized_phase_baseline_missing")
            self.assertEqual(result["rows"][0]["current_quote"]["price"], 104)
            with self.assertRaisesRegex(ValueError, "does not prove a fixed-clock decision"):
                replay_discovery(path, delay_seconds=900, capture_clock=True)

    def test_frozen_quote_and_trade_input_produces_a_reproducible_lead(self):
        start = datetime(2026, 12, 7, 2, tzinfo=timezone.utc)

        def stamp(seconds):
            return (start + timedelta(seconds=seconds)).isoformat()

        def quotes(values):
            return [{"t": stamp(t), "bp": p - 0.01, "ap": p + 0.01, "bs": 10, "as": 10}
                    for t, p in values]

        archive = {
            "schema_version": 1,
            "checked_at_utc": stamp(1800),
            "history": {"feed": "sip", "start": stamp(0), "end": stamp(600)},
            "quotes": {
                "QQQ": quotes([(2, 100), (293, 100.1), (593, 100.1)]),
                "NEW": quotes([(1, 100), (291, 102), (591, 102.5)]),
            },
            "trades": {
                "QQQ": [],
                "NEW": [{"t": stamp(t), "x": "D", "z": "C", "i": 1, "p": 102, "s": 400}
                        for t in (120, 408)],
            },
        }
        basis = {"trade_date": "2026-12-07", "symbols": {
            s: {"verified_at_utc": stamp(0), "source": "fixture", "reference_close": 100}
            for s in ("QQQ", "NEW")
        }}

        with tempfile.TemporaryDirectory() as d:
            data = Path(d) / "archive.json"
            verified = Path(d) / "basis.json"
            data.write_text(json.dumps(archive))
            verified.write_text(json.dumps(basis))
            without_basis = replay_discovery(data, delay_seconds=900)
            self.assertEqual(without_basis["rows"][0]["reason"], "price_basis_unverified")
            result = replay_discovery(data, delay_seconds=900, price_basis_path=verified)
            self.assertEqual(result, replay_discovery(data, delay_seconds=900, price_basis_path=verified))
            self.assertEqual((result["phase"], result["trade_date"]), ("overnight", "2026-12-07"))
            self.assertEqual(result["simulated_available_at_utc"], stamp(1500))
            self.assertEqual([(r["symbol"], r["state"]) for r in result["rows"]], [("NEW", "research_lead")])
            basis["symbols"]["NEW"]["verified_at_utc"] = stamp(1501)
            verified.write_text(json.dumps(basis))
            corrected = replay_discovery(data, delay_seconds=900, price_basis_path=verified)
            self.assertEqual(corrected["rows"][0]["reason"], "price_basis_unverified")
