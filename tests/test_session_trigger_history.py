import json
import tempfile
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ai_value_scanner.session_calendar import Venue, session_clock
from ai_value_scanner.session_replay import comparable_dates, replay_discovery
from ai_value_scanner.session_trigger_history import replay_first_triggers


class SessionTriggerHistoryTests(unittest.TestCase):
    def test_incremental_first_triggers_match_independent_cutoffs_under_both_clocks(self):
        start = datetime(2027, 2, 2, 2, tzinfo=timezone.utc)

        def stamp(n):
            return (start + timedelta(seconds=n)).isoformat()

        def quotes(values):
            return [{"t": stamp(t), "bp": p - 0.01, "ap": p + 0.01, "bs": 100, "as": 100} for t, p in values]

        archive = {
            "schema_version": 1, "checked_at_utc": stamp(3600),
            "history": {"feed": "sip", "start": stamp(0), "end": stamp(1500), "capture_slices": []},
            "quotes": {
                "QQQ": quotes([(2, 100), (292, 100), (592, 100), (725, 100), (892, 100), (1192, 100), (1492, 100)]),
                "RISE": quotes([(1, 100), (291, 100.2), (591, 101.5), (891, 102.0), (1191, 102.4), (1491, 100.2)]),
                "LATE": quotes([(721, 100), (891, 103), (1191, 105)]),
            },
            "trades": {
                symbol: [{"t": stamp(t), "p": 100, "s": 300, "z": "C", "x": "D", "i": t}
                         for t in (120, 420, 780, 1020, 1320)]
                for symbol in ("QQQ", "RISE", "LATE")
            },
        }
        symbols = set(archive["quotes"])
        for offset, known in zip((0, 300, 600, 900, 1200), (1200, 3000, 2400, 3300, 3550)):
            archive["history"]["capture_slices"].append({
                "start": stamp(offset), "received_by_symbol": {s: stamp(known) for s in symbols},
            })
        basis = {"trade_date": "2027-02-02", "symbols": {
            s: {"source": "fixture security identity", "verified_at_utc": stamp(0), "reference_close": 100} for s in symbols
        }}
        window = session_clock(start, Venue.NYSE_ARCA).window
        volume = {
            "source": "fixture past windows", "feed": "sip", "phase": "overnight", "clock_et": "21:20:00",
            "available_at_utc": stamp(0), "symbols": {
                s: {d: 10000 for d in comparable_dates(window, start + timedelta(minutes=20))} for s in symbols
            },
        }
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            file, price, volume_file, prefix = (root / p for p in ("archive", "price", "volume", "prefix"))
            for path, payload in ((file, archive), (price, basis), (volume_file, volume)):
                path.write_text(json.dumps(payload))
            for observed in (False, True):
                actual = replay_first_triggers(file, price, volume_paths=(volume_file,), capture_clock=observed,
                                               include_lifecycle=True)
                for item, seconds in zip(actual["windows"], (600, 900, 1200, 1500)):
                    limit = stamp(seconds)
                    payload = {**archive, "history": {
                        **archive["history"], "end": limit, "capture_slices": archive["history"]["capture_slices"][:seconds//300],
                    }}
                    for kind in ("quotes", "trades"):
                        payload[kind] = {s: [event for event in rows if event["t"] < limit]
                                         for s, rows in archive[kind].items()}
                    prefix.write_text(json.dumps(payload))
                    snapshot = replay_discovery(prefix, delay_seconds=900, input_basis=basis, capture_clock=observed,
                                                volume_history=volume if seconds == 1200 else None)
                    self.assertEqual(item["counts"], Counter(r["state"] for r in snapshot["rows"]))
                    self.assertEqual(item["available_at_utc"], snapshot["available_at_utc"])
                rise = [(r["state"], r["cutoff_utc"]) for r in actual["first_by_state"] if r["symbol"] == "RISE"]
                self.assertEqual(rise, [("research_lead", stamp(900)), ("confirmed", stamp(1200))])
                transitions = actual["lifecycle"]["transitions"]
                self.assertEqual([x["change"] for x in transitions if x["symbol"] == "RISE"],
                                 ["first_seen", "confirmed", "withdrawn"])
                self.assertFalse(actual["lifecycle"]["tracked"]["RISE"]["active"])
                self.assertEqual(actual["lifecycle"]["tracked"]["LATE"]["last"]["change"], "evidence_lost")
                self.assertFalse(actual["phase_completed"])

    def test_sparse_fixed_cutoff_is_not_continuous_coverage(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "archive.json"
            path.write_text(json.dumps({"schema_version": 1, "history": {
                "feed": "sip", "start": "2026-12-07T02:00:00+00:00", "end": "2026-12-07T04:00:00+00:00",
                "sampling_mode": "fixed_clock_anchor_and_tail",
            }}))
            with self.assertRaisesRegex(ValueError, "continuous phase coverage"):
                replay_first_triggers(path, path)
