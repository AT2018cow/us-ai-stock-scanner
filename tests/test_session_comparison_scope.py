import json
import hashlib
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.freeze_session_comparison_scope import plan_scope
from scripts.capture_session_scope_volume import build_volume, comparable_windows
from ai_value_scanner.research.session_baseline import RECONSTRUCTED_SCOPE, read_reconstructed_sip_baseline
from ai_value_scanner.research.session_economics import SCOPE_PLAN_VERSION


class SessionComparisonScopeTests(unittest.TestCase):
    def test_reconstructed_archive_requires_exact_past_sip_identity_and_binds_constituents(self):
        cutoff = datetime(2026, 11, 6, 4, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "2026-11-05" / "production"
            archive.mkdir(parents=True)
            manifest = archive / "run_manifest.json"
            record = {"decision_date": "2026-11-05", "strategy_style": "production",
                      "generated_at_utc": "2026-11-06T03:53:37+00:00", "daily_symbols": ["AAA"],
                      "input_provenance": {"market_data_mode": "sip_eod", "market_data_feed": "sip"}}
            (archive / "decisions.jsonl").write_text("bound decisions")
            (archive / "ticker_map_rows.json").write_text("bound identities")
            manifest.write_text(json.dumps(record))
            with patch("ai_value_scanner.research.session_baseline.validate_publication_reports") as verify:
                with self.assertRaisesRegex(ValueError, "generation is in the future"):
                    read_reconstructed_sip_baseline(root, "2026-11-05", asof=cutoff.replace(hour=3))
                verify.assert_not_called()
                with patch("scripts.freeze_session_comparison_scope.load_snapshot_decisions", return_value=[
                    SimpleNamespace(symbol="AAA", priority=1, provenance={"cik": "1"}),
                ]), patch("scripts.freeze_session_comparison_scope.read_publication_asof") as published:
                    result = plan_scope(root, cutoff=cutoff, feed="boats", delay_seconds=900, outside=[], pool_count=0,
                                        reconstructed_sip_session="2026-11-05")
                verify.assert_called_once_with(archive, record, require_sip=True)
                published.assert_not_called()
            self.assertEqual(result["scope"], RECONSTRUCTED_SCOPE)
            self.assertIsNone(result["baseline_evidence"]["first_readable_at_utc"])
            self.assertEqual(result["baseline_evidence"]["decisions_sha256"],
                             hashlib.sha256(b"bound decisions").hexdigest())
            self.assertEqual(result["baseline_evidence"]["ticker_map_sha256"],
                             hashlib.sha256(b"bound identities").hexdigest())
            record["input_provenance"]["market_data_feed"] = "iex"
            manifest.write_text(json.dumps(record))
            with self.assertRaisesRegex(ValueError, "lacks SIP end-of-day"):
                read_reconstructed_sip_baseline(root, "2026-11-05", asof=cutoff)

    def test_volume_shards_retain_verified_zero_but_not_an_empty_benchmark(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report = root / "2026-12-02" / "production"
            report.mkdir(parents=True)
            manifest = report / "run_manifest.json"
            manifest.write_text("{}")
            plan = {
                "contract": SCOPE_PLAN_VERSION, "cutoff_utc": "2026-12-03T04:00:00+00:00",
                "trade_date": "2026-12-03", "phase": "overnight", "feed": "boats",
                "symbols": ["AAA", "BBB"], "official_session": "2026-12-02", "delay_seconds": 900,
                "official_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
            }
            windows = comparable_windows(plan, 2)
            self.assertEqual([day.isoformat() for day, _ in windows], ["2026-12-02", "2026-12-01"])
            self.assertTrue(all(end.hour == 4 for _, end in windows))
            plan_bytes = json.dumps(plan).encode()
            output = root / "output"
            output.mkdir()
            with patch("scripts.capture_session_scope_volume._ticker_basis", side_effect=[
                ({"AAA": "0000000001", "BBB": "0000000002"}, "official"),
                ({"AAA": "0000000001", "BBB": "0000000003"}, "prior-old"),
                ({"AAA": "0000000001", "BBB": "0000000002"}, "prior-older"),
            ]), patch("scripts.capture_session_scope_volume.historical_events", side_effect=[
                {"QQQ": [{"t": "2026-12-02T03:58:00Z"}], "AAA": []}, {"QQQ": [], "AAA": [], "BBB": []},
            ]):
                result = build_volume(plan_bytes, root, output, None, days=2)
            self.assertEqual(result["symbols"], {"AAA": {"2026-12-02": 0}})
            self.assertEqual(result["coverage"]["2026-12-01"]["benchmark_trades"], 0)
            self.assertEqual(result["security_ids"]["AAA"]["2026-12-02"], "sec-ticker:0000000001:AAA")

    def test_scope_uses_only_pre_cutoff_snapshot_and_its_rank_for_pool_extensions(self):
        cutoff = datetime(2026, 12, 3, 13, 30, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "2026-12-02" / "production"
            archive.mkdir(parents=True)
            (archive / "run_manifest.json").write_text(json.dumps({"daily_symbols": ["AAAA", "BBBB"]}))
            rows = [SimpleNamespace(symbol=symbol, priority=priority, provenance={"cik": cik}) for symbol, priority, cik in (
                ("AAAA", 4, "1"), ("BBBB", 7, "2"), ("CCCC", 5, "3"),
                ("DDDD", 2, "4"), ("EEEE", 1, None),
            )]
            with patch("scripts.freeze_session_comparison_scope.read_publication_asof", return_value={
                "snapshot_dir": "2026-12-02/production", "decision_date": "2026-12-02", "manifest_sha256": "a" * 64,
            }) as reader, patch("scripts.freeze_session_comparison_scope.load_snapshot_decisions", return_value=rows):
                result = plan_scope(root, cutoff=cutoff, feed="sip", delay_seconds=900, outside=["ZZZZ"], pool_count=1)
                self.assertEqual(result["official_members"], ["AAAA", "BBBB"])
                self.assertEqual(result["additional_pool"], ["DDDD"])
                self.assertEqual(result["symbols"], ["AAAA", "BBBB", "DDDD", "ZZZZ"])
                self.assertEqual(reader.call_args.kwargs["asof"].isoformat(), "2026-12-03T13:45:00+00:00")
                with self.assertRaisesRegex(ValueError, "belongs to the archived pool"):
                    plan_scope(root, cutoff=cutoff, feed="sip", delay_seconds=900, outside=["EEEE"], pool_count=1)
