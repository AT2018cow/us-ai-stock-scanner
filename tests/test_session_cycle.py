import json
import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from ai_value_scanner.market_calendar import NYSE_TZ
from ai_value_scanner.session_capture import load_market_archive
from ai_value_scanner.session_cycle import run_capture_cycle
from ai_value_scanner.session_replay import replay_discovery
from ai_value_scanner.session_universe import UNIVERSE_VERSION


class SessionCycleTests(unittest.TestCase):
    start = datetime(2026, 12, 7, 2, tzinfo=timezone.utc)

    def make_universe(self, offset=0):
        return json.dumps({
            "contract": UNIVERSE_VERSION, "symbols": {
                "AAA": {"security_id": "alpaca:stock-a", "overnight_tradable": True},
            }, "available_at_utc": (self.start + timedelta(minutes=offset)).isoformat(),
        }).encode()

    @staticmethod
    def fake_events(_, symbols, *, kind, feed, start, end, chunk_size):
        return {s: [] for s in symbols}

    def test_resume_seal_capture_clock_and_reject_changed_checkpoint(self):
        now = self.start + timedelta(minutes=30)
        with tempfile.TemporaryDirectory() as tmp, patch(
            "ai_value_scanner.session_capture.datetime", wraps=datetime,
        ) as clock, patch(
            "ai_value_scanner.session_capture.historical_events", side_effect=self.fake_events,
        ) as provider:
            clock.now.return_value = now + timedelta(seconds=5)
            args = dict(root=Path(tmp), universe_raw=self.make_universe(), now=now, delay_minutes=20, shard_count=2)
            first = run_capture_cycle(None, **args, batch_size=25)
            self.assertEqual((first["status"], first["pending_windows"], provider.call_count), ("collecting", 1, 4))
            self.assertEqual(first["market_batch_size"], 25)
            observed_reads = []
            read_bytes = Path.read_bytes

            def record_read(path):
                if "_part" in path.name:
                    observed_reads.append(path.name)
                return read_bytes(path)

            with patch.object(Path, "read_bytes", record_read):
                second = run_capture_cycle(None, **args)
            self.assertEqual((second["status"], second["reused_shards"], provider.call_count), ("ready", 2, 8))
            self.assertEqual(second["market_batch_size"], 100)
            self.assertEqual([call.kwargs["chunk_size"] for call in provider.call_args_list], [25] * 4 + [100] * 4)
            self.assertEqual(second["new_shards"], 2)
            self.assertGreater(second["new_shard_bytes"], 0)
            self.assertEqual(second["coverage"]["coverage_slots"], 2)
            self.assertEqual(second["coverage"]["symbols_with_quotes"], 0)
            self.assertEqual(second["coverage"]["window_end_utc"], (now - timedelta(minutes=20)).isoformat())
            self.assertEqual(len(observed_reads), 4)
            self.assertEqual(len(set(observed_reads)), 4)
            archive = Path(second["archive"])
            third = run_capture_cycle(None, **args, batch_size=75)
            self.assertEqual((third["new_windows"], third["reused_shards"], provider.call_count), (0, 4, 8))
            self.assertEqual(third["new_shard_bytes"], 0)
            self.assertEqual(third["coverage"], second["coverage"])
            with self.assertRaisesRegex(ValueError, "cycle identity changed"):
                run_capture_cycle(None, **{**args, "shard_count": 1})
            replay = replay_discovery(archive, delay_seconds=900, capture_clock=True)
            self.assertEqual(replay["mode"], "recorded_capture")
            self.assertIsNone(replay["simulated_available_at_utc"])
            self.assertEqual(replay["available_at_utc"], clock.now.return_value.isoformat())
            self.assertEqual(replay["observed_delay_seconds"], 1205)
            old = run_capture_cycle(None, **{**args, "now": now - timedelta(minutes=5)})
            self.assertEqual(old["status"], "collecting")
            self.assertEqual(
                json.loads((archive.parent / "latest_capture.json").read_text())["target_cutoff_utc"],
                second["target_cutoff_utc"],
            )
            shard = next(archive.parent.glob("*_part*.json"))
            raw = shard.read_bytes()
            shard.write_bytes(raw + b"\n")
            with self.assertRaisesRegex(ValueError, "differs from its source shards"):
                run_capture_cycle(None, **args)
            shard.write_bytes(raw)
            archive.write_text("{}")
            with self.assertRaisesRegex(ValueError, "archive checksum mismatch"):
                run_capture_cycle(None, **args)

    def test_slower_refresh_keeps_opening_windows_and_fills_the_entire_prefix(self):
        with tempfile.TemporaryDirectory() as tmp, patch(
            "ai_value_scanner.session_capture.datetime", wraps=datetime,
        ) as clock, patch("ai_value_scanner.session_capture.historical_events", side_effect=self.fake_events):
            args = dict(root=Path(tmp), universe_raw=self.make_universe(), delay_minutes=20, refresh_minutes=15,
                        max_windows=3)

            def collect(minutes):
                clock.now.return_value = self.start + timedelta(minutes=20 + minutes)
                return run_capture_cycle(None, now=clock.now.return_value, **args)

            first = collect(5)
            self.assertEqual((first["status"], first["new_windows"]), ("collecting", 1))
            self.assertEqual(collect(10)["status"], "ready")
            self.assertEqual(collect(15)["new_windows"], 1)
            waiting = collect(25)
            self.assertEqual(waiting["target_cutoff_utc"], (self.start + timedelta(minutes=15)).isoformat())
            self.assertEqual(waiting["new_windows"], 0)
            updated = collect(30)
            self.assertEqual((updated["completed_windows"], updated["new_windows"]), (6, 3))

    def test_advancing_cutoff_refuses_to_reseal_changed_history(self):
        now = self.start + timedelta(minutes=30)
        with tempfile.TemporaryDirectory() as tmp, patch(
            "ai_value_scanner.session_capture.datetime", wraps=datetime,
        ) as clock, patch("ai_value_scanner.session_capture.historical_events", side_effect=self.fake_events):
            clock.now.return_value = now
            first = run_capture_cycle(None, root=Path(tmp), universe_raw=self.make_universe(), now=now, max_windows=2)
            archive = Path(first["archive"])
            oldest = sorted(archive.parent.glob("*_part*.json"))[0]
            original = oldest.read_bytes()
            oldest.write_bytes(original + b"\n")
            clock.now.return_value = now + timedelta(minutes=5)
            args = dict(root=Path(tmp), universe_raw=self.make_universe(), now=clock.now.return_value)
            with self.assertRaisesRegex(ValueError, "previous sealed capture index differs"):
                run_capture_cycle(None, **args)
            self.assertEqual(list(archive.parent.glob("archive_*.sha256.json")), [archive.with_suffix(".sha256.json")])
            oldest.write_bytes(original)
            next_cycle = run_capture_cycle(None, **args)
            self.assertEqual((next_cycle["status"], next_cycle["new_windows"]), ("ready", 0))
            self.assertNotEqual(Path(next_cycle["archive"]), archive)

    def test_failed_parallel_window_cannot_be_written_or_counted_as_coverage(self):
        now = self.start + timedelta(minutes=25)
        reader = Mock(workers=4)
        reader.read.side_effect = ValueError("incomplete quote page")
        with tempfile.TemporaryDirectory() as tmp, patch(
            "ai_value_scanner.session_capture.datetime", wraps=datetime,
        ) as clock:
            clock.now.return_value = now
            args = dict(root=Path(tmp), universe_raw=self.make_universe(), now=now)
            with self.assertRaisesRegex(ValueError, "incomplete quote page"):
                run_capture_cycle(None, **args, history_reader=reader)
            self.assertFalse(list(Path(tmp).rglob("*_part*.json")))
            self.assertFalse(list(Path(tmp).rglob("latest_capture.json")))
            reader.read.side_effect = None
            reader.read.return_value = {kind: {"AAA": [], "QQQ": []} for kind in ("quotes", "trades")}
            recovered = run_capture_cycle(None, **args, history_reader=reader)
            self.assertEqual((recovered["status"], recovered["capture_workers"], recovered["new_shards"]),
                             ("collecting", 4, 1))

    def test_retry_preserves_successful_shard_and_new_universe_cannot_supply_phase_open(self):
        count = 0

        def intermittent(*args, **kwargs):
            nonlocal count
            count += 1
            if count == 3:
                raise OSError("interrupted second shard")
            return self.fake_events(*args, **kwargs)

        now = self.start + timedelta(minutes=30)
        with tempfile.TemporaryDirectory() as tmp, patch(
            "ai_value_scanner.session_capture.datetime", wraps=datetime,
        ) as clock, patch(
            "ai_value_scanner.session_capture.historical_events", side_effect=intermittent,
        ):
            clock.now.return_value = now
            args = dict(root=Path(tmp), universe_raw=self.make_universe(5), now=now,
                        delay_minutes=20, shard_count=2)
            with self.assertRaisesRegex(OSError, "interrupted"):
                run_capture_cycle(None, **args)
            result = run_capture_cycle(None, **args)
            self.assertEqual((count, result["reused_shards"], result["status"]), (5, 1, "phase_anchor_missing"))
            self.assertIsNone(result["archive"])

    def test_accelerated_exchange_week_captures_every_five_minute_bucket_once(self):
        # Independent New York wall-clock bounds for the first full trading
        # week of the exchange protocol. The provider below is simulated.
        phases = (
            ("overnight", -1, time(21), time(4), 84),
            ("pre_market", 0, time(4), time(9, 30), 66),
            ("regular", 0, time(9, 30), time(16), 78),
            ("post_market", 0, time(16), time(20), 48),
        )
        seen, verified = set(), 0

        def events(_, symbols, *, kind, feed, start, end, chunk_size):
            key = kind, start, end
            self.assertNotIn(key, seen)
            seen.add(key)
            self.assertEqual(feed, "sip")
            return {s: [] for s in symbols}

        with tempfile.TemporaryDirectory() as tmp, patch(
            "ai_value_scanner.session_capture.datetime", wraps=datetime,
        ) as clock, patch("ai_value_scanner.session_capture.historical_events", side_effect=events):
            args = dict(root=Path(tmp), universe_raw=self.make_universe(-5), delay_minutes=20)
            for offset in range(5):
                day = date(2026, 12, 7) + timedelta(days=offset)
                for phase, lead, opens, closes, windows in phases:
                    with self.subTest(day=day, phase=phase):
                        start = datetime.combine(day + timedelta(days=lead), opens, NYSE_TZ)
                        stop = datetime.combine(day, closes, NYSE_TZ)
                        clock.now.return_value = start + timedelta(minutes=25)
                        first = run_capture_cycle(None, **args, now=clock.now.return_value)
                        self.assertEqual((first["phase"], first["status"], first["new_windows"]), (phase, "collecting", 1))
                        clock.now.return_value = stop + timedelta(minutes=20)
                        result = run_capture_cycle(None, **args, now=clock.now.return_value, max_windows=windows)
                        self.assertEqual((result["phase"], result["trade_date"], result["status"]),
                                         (phase, day.isoformat(), "ready"))
                        self.assertEqual((result["new_windows"], result["reused_shards"], result["pending_windows"]),
                                         (windows - 1, 1, 0))
                        _, market = load_market_archive(Path(result["archive"]), tail_windows=1)
                        history = market["history"]
                        self.assertEqual(datetime.fromisoformat(history["start"]), start)
                        self.assertEqual(datetime.fromisoformat(history["end"]), stop)
                        self.assertEqual(len(history["capture_slices"]), windows)
                        verified += windows
                clock.now.return_value = datetime.combine(day, time(20, 45), NYSE_TZ)
                self.assertEqual(run_capture_cycle(None, **args, now=clock.now.return_value)["status"], "closed")
        self.assertEqual((verified, len(seen)), (1380, 2760))
