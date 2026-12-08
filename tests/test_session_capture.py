import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ai_value_scanner.session_capture import (
    INDEX_VERSION, assemble_market_slices, build_comparable_volume_history, build_market_slice,
    capture_shard_symbols, load_market_archive, market_batch_size, read_market_slice,
)
from ai_value_scanner.session_universe import UNIVERSE_VERSION


class SessionCaptureTests(unittest.TestCase):
    def test_market_batch_sizes_are_feed_specific_and_bounded(self):
        self.assertEqual(market_batch_size("sip"), 100)
        self.assertEqual(market_batch_size("boats"), 25)
        self.assertEqual(market_batch_size("sip", 25), 25)
        for invalid in (0, 101, -1, True, 25.0):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "between 1 and 100"):
                market_batch_size("sip", invalid)

    def test_assemble_disjoint_shards_with_all_required_intervals(self):
        first = datetime(2026, 12, 7, 2, tzinfo=timezone.utc)
        universe = json.dumps({"contract": UNIVERSE_VERSION, "available_at_utc": first.isoformat(),
                               "symbols": {"AAA": {"security_id": "alpaca:issuer-class-a"}}}).encode()

        def capture(_, symbols, *, kind, feed, start, end, chunk_size):
            self.assertEqual(chunk_size, 100)
            return {s: [{"t": start.isoformat()}] if s == "QQQ" else [] for s in symbols}

        with tempfile.TemporaryDirectory() as temp, patch(
            "ai_value_scanner.session_capture.historical_events", side_effect=capture,
        ) as provider, patch("ai_value_scanner.session_capture.datetime", wraps=datetime) as clock:
            clock.now.return_value = first + timedelta(minutes=30)
            files = []
            for minute in (5, 10):
                for symbol in ("AAA", "QQQ"):
                    end = first + timedelta(minutes=minute)
                    data = build_market_slice(None, universe, end=end, feed="sip", symbols=[symbol])
                    self.assertEqual(data["market_batch_size"], 100)
                    path = Path(temp) / f"{minute}_{symbol}.json"
                    path.write_text(json.dumps(data))
                    files.append(path)
            self.assertEqual(provider.call_count, 8)
            summary = read_market_slice(files[1], retain_events=False)
            self.assertEqual(summary.quotes, {"QQQ": []})
            self.assertEqual((summary.quote_rows, summary.trade_rows, summary.quotes_symbols,
                              summary.trades_symbols, summary.both_symbols), (1, 1, 1, 1, 1))
            archive = assemble_market_slices(list(reversed(files)))
            self.assertEqual(archive["history"]["trade_date_at_start"], "2026-12-07")
            self.assertEqual(len(archive["quotes"]["QQQ"]), 2)
            self.assertEqual(archive["trades"]["AAA"], [])
            self.assertEqual(archive["history"]["security_ids"]["AAA"], "alpaca:issuer-class-a")
            archive_path = Path(temp) / "archive.json"
            archive_path.write_text(json.dumps(archive))
            volume = build_comparable_volume_history([archive_path])
            self.assertEqual(volume["symbols"]["AAA"]["2026-12-07"], 0)
            self.assertEqual(volume["security_ids"]["AAA"]["2026-12-07"], "alpaca:issuer-class-a")
            self.assertEqual(volume["available_at_utc"], (first + timedelta(minutes=30)).isoformat())
            index_path = Path(temp) / "archive-index.json"
            serialized_index = json.dumps(assemble_market_slices(files, indexed=True))
            self.assertEqual(serialized_index, json.dumps(assemble_market_slices(list(reversed(files)), indexed=True)))
            index_path.write_text(serialized_index)
            self.assertEqual(json.loads(index_path.read_bytes())["storage_format"], INDEX_VERSION)
            self.assertNotIn("quotes", json.loads(index_path.read_bytes()))
            self.assertEqual(load_market_archive(index_path)[1], archive)
            self.assertEqual(build_comparable_volume_history([index_path])["symbols"], volume["symbols"])
            bad_index = json.loads(index_path.read_bytes())
            bad_index["shards"][0]["file"] = "../wider.json"
            rejected_path = Path(temp) / "archive-escape.json"
            rejected_path.write_text(json.dumps(bad_index))
            with self.assertRaisesRegex(ValueError, "invalid local shard"):
                load_market_archive(rejected_path)
            with self.assertRaisesRegex(ValueError, "missing symbol coverage"):
                assemble_market_slices(files[:-1])
            with self.assertRaisesRegex(ValueError, "duplicate"):
                assemble_market_slices([*files, files[0]])
            with self.assertRaisesRegex(ValueError, "before this capture"):
                build_market_slice(None, universe, end=first, feed="boats", symbols=["QQQ"])
            files[-1].write_bytes(files[-1].read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "shard checksum mismatch"):
                load_market_archive(index_path)

    def test_shifted_window_is_not_a_valid_session_capture(self):
        timestamp = datetime(2026, 12, 7, 2, 6, tzinfo=timezone.utc)
        with self.assertRaisesRegex(ValueError, "aligned"):
            build_market_slice(None, b"{}", end=timestamp, feed="sip", symbols=["QQQ"])

    def test_overnight_shards_keep_benchmark_and_recorded_eligibility(self):
        now = datetime(2026, 12, 7, 2, 5, tzinfo=timezone.utc)
        universe = json.dumps({"symbols": {
            "ALFA": {"overnight_tradable": True},
            "BRAVO": {"overnight_tradable": True, "overnight_halted": True},
            "CHARLIE": {"overnight_tradable": True},
            "DELTA": {},
        }}).encode()
        self.assertEqual(capture_shard_symbols(universe, end=now, feed="sip", number=1, count=2), ["QQQ", "ALFA"])
        self.assertEqual(capture_shard_symbols(universe, end=now, feed="sip", number=2, count=2), ["CHARLIE"])
