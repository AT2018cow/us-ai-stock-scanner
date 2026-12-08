import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ai_value_scanner.config import load_config
from ai_value_scanner.reporting.session import write_session_report
from ai_value_scanner.session_replay import replay_discovery
from ai_value_scanner.session_selection import build_session_selection
from ai_value_scanner.session_volume_catalog import build_volume_catalog, resolve_volume_input
from test_session_selection import CONFIG, write_inputs


class SessionVolumeCatalogTests(unittest.TestCase):
    start = datetime(2027, 2, 2, 2, tzinfo=timezone.utc)

    def setUp(self):
        parent = tempfile.TemporaryDirectory()
        self.addCleanup(parent.cleanup)
        self.root = Path(parent.name)

    def history(self, minute: int, **kwargs) -> Path:
        path = self.root / f"history-{minute}-{len(list(self.root.glob('*.json')))}.json"
        payload = {"source": "frozen volume fixture", "feed": "sip", "phase": "overnight",
                   "clock_et": f"21:{minute:02d}:00", "available_at_utc": self.start.isoformat(),
                   "symbols": {"LEAD": {"2027-01-29": 12.5}}, **kwargs}
        path.write_text(json.dumps(payload))
        return path

    def catalog(self, *entries) -> Path:
        path = self.root / "catalog.json"
        path.write_text(json.dumps(build_volume_catalog(list(entries), parent=self.root)))
        return path

    def market(self, minute: int) -> dict:
        return {"feed": "sip", "start": self.start.isoformat(),
                "end": (self.start + timedelta(minutes=minute)).isoformat()}

    def resolve(self, path, minute: int, *, observed=True):
        return resolve_volume_input(path, self.market(minute), available=self.start + timedelta(minutes=minute + 20),
                                    capture_clock=observed)

    def test_matching_and_earlier_clock_only_missing_current_does_not_block(self):
        first, second = self.history(10), self.history(15)
        future = self.history(20, available_at_utc=(self.start + timedelta(days=1)).isoformat())
        other_feed = self.history(10, feed="boats")
        other_phase = self.history(10, phase="regular")
        simulated = self.history(25, clock_basis="modeled_history")
        path = self.catalog(first, second, future, other_feed, other_phase, simulated)
        first_run = self.resolve(path, 10)
        self.assertEqual(first_run["volume_history"]["clock_et"], "21:10:00")
        self.assertNotIn("volume_history_by_clock", first_run)
        second_run = self.resolve(path, 15)
        self.assertEqual(second_run["volume_history"]["clock_et"], "21:15:00")
        self.assertEqual(list(second_run["volume_history_by_clock"]), ["21:10:00"])
        for minute in (20, 25, 30):
            too_late_or_missing = self.resolve(path, minute)
            self.assertNotIn("volume_history", too_late_or_missing)
            self.assertEqual(set(too_late_or_missing["volume_history_by_clock"]), {"21:10:00", "21:15:00"})
            self.assertIsNone(too_late_or_missing["volume_input"]["current_history_sha256"])
        historical = self.resolve(path, 25, observed=False)
        self.assertEqual(historical["volume_history"]["clock_basis"], "modeled_history")
        standalone = self.resolve(first, 15)
        self.assertNotIn("volume_history", standalone)
        self.assertEqual(list(standalone["volume_history_by_clock"]), ["21:10:00"])

    def test_hash_and_clock_are_checked_before_use(self):
        first, second = self.history(10), self.history(15)
        path = self.catalog(first, second)
        original = second.read_bytes()
        second.write_bytes(original + b"\n")
        self.assertEqual(self.resolve(path, 10)["volume_history"]["clock_et"], "21:10:00")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.resolve(path, 15)
        second.write_bytes(original)
        payload = json.loads(path.read_bytes())
        payload["entries"][1]["available_at_utc"] = (self.start - timedelta(days=1)).isoformat()
        path.write_text(json.dumps(payload))
        with self.assertRaisesRegex(ValueError, "metadata differs"):
            self.resolve(path, 15)
        payload["entries"][1]["file"] = "../external.json"
        path.write_text(json.dumps(payload))
        with self.assertRaisesRegex(ValueError, "local volume history reference"):
            self.resolve(path, 15)
        with self.assertRaisesRegex(ValueError, "duplicate volume history"):
            self.catalog(first, self.history(10))

    def test_two_cutoffs_frozen_for_replay_keep_actual_volume_transitions(self):
        market_file, input_file = write_inputs(self.root)
        market = json.loads(market_file.read_bytes())
        base = json.loads(input_file.read_bytes())
        low = base.pop("volume_history")
        high = {**low, "clock_et": "21:15:00", "symbols": {
            symbol: {day: amount * 10 for day, amount in days.items()} for symbol, days in low["symbols"].items()
        }}
        low_file, high_file = self.root / "low.json", self.root / "high.json"
        low_file.write_text(json.dumps(low))
        high_file.write_text(json.dumps(high))
        path = self.catalog(low_file, high_file)
        config = load_config(str(CONFIG))

        def stamp(seconds):
            return (self.start + timedelta(seconds=seconds)).isoformat()

        def selection(minutes):
            market["history"]["end"] = stamp(minutes * 60)
            market["history"]["capture_slices"] = [
                {"start": stamp(i * 300), "received_by_symbol": dict.fromkeys(market["quotes"], stamp(i * 300 + 1500))}
                for i in range(minutes // 5)
            ]
            received = stamp(minutes * 60 + 1200)
            market["checked_at_utc"] = received
            market_file.write_text(json.dumps(market))
            frozen = {**base, **resolve_volume_input(path, market["history"],
                      available=datetime.fromisoformat(received), capture_clock=True)}
            input_file.write_text(json.dumps(frozen))
            return frozen, build_session_selection(market_file, input_file, config, delay_seconds=900, capture_clock=True)

        _, first = selection(10)
        self.assertEqual({row["symbol"]: row["state"] for row in first.market["rows"]}["LEAD"], "confirmed")
        for tape in market["quotes"].values():
            tape.append({**tape[-1], "t": stamp(891)})
        for tape in market["trades"].values():
            tape.append({**tape[-1], "t": stamp(720), "i": 720})
        frozen, second = selection(15)
        self.assertEqual({row["symbol"]: row["state"] for row in second.market["rows"]}["LEAD"], "no_signal")
        transitions = [r["change"] for r in second.trigger_history["transitions"] if r["symbol"] == "LEAD"]
        self.assertEqual(transitions, ["first_seen", "withdrawn"])
        with patch("ai_value_scanner.reporting.session.datetime", wraps=datetime) as clock:
            clock.now.return_value = self.start + timedelta(minutes=36)
            published = write_session_report(self.root / "reports", second, config_sha256="e" * 64)
        manifest = json.loads((published / "run_manifest.json").read_bytes())
        self.assertEqual(manifest["volume_input"], frozen["volume_input"])

        low_file.write_text(json.dumps({**low, "available_at_utc": stamp(1830)}))
        self.catalog(low_file, high_file)
        _, late_history = selection(15)
        first_seen = late_history.trigger_history["tracked"]["LEAD"]["first"]
        self.assertEqual((first_seen["state"], first_seen["available_at_utc"]), ("research_lead", stamp(1800)))

        low_file.unlink()
        high_file.unlink()
        path.unlink()
        input_file.write_text(json.dumps(frozen))
        offline = build_session_selection(market_file, input_file, config, delay_seconds=900, capture_clock=True)
        self.assertEqual(offline.trigger_history, second.trigger_history)
        frozen["volume_history"]["symbols"]["LEAD"] = {}
        input_file.write_text(json.dumps(frozen))
        with self.assertRaisesRegex(ValueError, "differs from its input receipt"):
            build_session_selection(market_file, input_file, config, delay_seconds=900, capture_clock=True)
        with self.assertRaisesRegex(ValueError, "comparable volume history was unavailable"):
            replay_discovery(market_file, delay_seconds=900, capture_clock=True, input_basis=base["price_basis"],
                             volume_history={**high, "modeled_delay": 900})
