import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from ai_value_scanner.market_data import official_eod_window
from ai_value_scanner.session_replay import _time
from scripts.audit_session_sip_bars import STAGES, VERSION, compare, stage_at, write_new


DAY = date(2026, 12, 4)
CLOCKS = ("2026-12-04T21:20:17Z", "2026-12-05T01:20:02Z", "2026-12-07T09:00:05Z")


def observation(stage, volume):
    requested = _time(CLOCKS[stage])
    return {"contract": VERSION, "symbols": ["AAPL", "MISSING"], "session": DAY.isoformat(), "feed": "sip",
            "adjustment": "raw", "stage": STAGES[stage], "requested_at_utc": requested.isoformat(),
            "received_at_utc": (requested + timedelta(seconds=2)).isoformat(),
            "start": (DAY - timedelta(days=7)).isoformat(), "end_utc": official_eod_window(requested)[1],
            "config_sha256": "1" * 64, "thresholds": {"min_price": 1, "min_dollar_volume": 2_000_000},
            "bars": {"AAPL": [{"t": "2026-12-04T05:00:00Z", "o": 199, "h": 201, "l": 197, "c": 200, "v": volume}],
                     "MISSING": [{"t": "2026-12-03T05:00:00Z", "c": 50, "v": 100_000}]}}


def encode(*records):
    return [json.dumps(item).encode() for item in records]


class SessionSIPBarAuditTests(unittest.TestCase):
    def test_observation_windows_follow_regular_and_late_sessions(self):
        self.assertEqual([stage_at(DAY, _time(stamp)) for stamp in CLOCKS], list(STAGES))
        early = date(2026, 11, 27)
        self.assertEqual(stage_at(early, _time("2026-11-27T18:20:00Z")), STAGES[0])
        self.assertEqual(stage_at(early, _time("2026-11-27T22:20:00Z")), STAGES[1])
        for miss in ("2026-12-04T21:19:59Z", "2026-12-04T21:25:00Z", "2026-12-05T12:00:00Z",
                     "2026-12-07T14:30:00Z"):
            with self.subTest(miss=miss), self.assertRaises(ValueError):
                stage_at(DAY, _time(miss))

    def test_comparison_distinguishes_volume_drift_eligibility_and_no_data(self):
        close, late, morning = observation(0, 9999), observation(1, 10000), observation(2, 10000)
        self.assertFalse(compare(encode(close, late))["complete"])
        result = compare(encode(morning, close, late))
        self.assertTrue(result["complete"])
        for stage in STAGES[1:]:
            self.assertEqual(result["comparisons_to_close"][stage]["AAPL"], {
                "bar_status": "comparable", "fields_changed": ["v"], "eligible_changed": True,
            })
            missing = result["comparisons_to_close"][stage]["MISSING"]
            self.assertEqual(missing["bar_status"], "both_missing")
            self.assertFalse(missing["eligible_changed"])

    def test_compare_rejects_false_clocks_scope_and_duplicate_bar(self):
        close, late = observation(0, 9999), observation(1, 10000)
        for rejected in ({**late, "received_at_utc": "2026-12-05T01:25:00Z"},
                         {**late, "config_sha256": "2" * 64},
                         {**late, "symbols": ["AAPL", "WRONG"]},
                         {**late, "bars": {"AAPL": late["bars"]["AAPL"] * 2}}, close):
            with self.subTest(rejected=rejected), self.assertRaises(ValueError):
                compare(encode(close, rejected))

    def test_audit_output_cannot_overwrite_an_observation(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "observed.json"
            write_new(path, observation(0, 10_000))
            first = path.read_bytes()
            with self.assertRaises(FileExistsError):
                write_new(path, observation(1, 20_000))
            self.assertEqual(path.read_bytes(), first)
