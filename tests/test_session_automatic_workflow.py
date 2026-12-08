import hashlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from bs4 import BeautifulSoup

from ai_value_scanner.config import load_config
from ai_value_scanner.reporting.session_home import SessionHomeReport, render_session_home
from ai_value_scanner.session_selection import build_session_selection
from ai_value_scanner.session_settings import load_session_settings, saved_replay_version
from ai_value_scanner.session_trigger_history import replay_first_triggers
from scripts import run_session_operation
from test_session_selection import CONFIG, write_inputs


class SessionAutomaticWorkflowTests(unittest.TestCase):
    def test_homepage_advances_the_calendar_and_identifies_an_older_report(self):
        start = datetime(2026, 12, 8, 2, tzinfo=timezone.utc)
        prior_close = start - timedelta(hours=1)
        prior = SessionHomeReport("post_market", prior_close.date() - timedelta(days=1), prior_close,
                                  prior_close + timedelta(minutes=21), "sessions/verified/prior.html", None)
        options = dict(feed="sip", delay_minutes=20, refresh_minutes=5)
        page = render_session_home([prior], exported_at=start + timedelta(minutes=15), **options)
        doc = BeautifulSoup(page, "html.parser")
        current = doc.select_one("#session-home")
        self.assertIn("夜盘", current.get_text())
        self.assertIn("等待首个五分钟窗", current.get_text())
        self.assertIn("盘后", current.get_text())
        self.assertEqual(current.a["href"], "sessions/verified/prior.html")
        states = {t["data-session-at"]: t.decode_contents() for t in doc.select("template[data-session-at]")}
        self.assertIn("等待第二个五分钟窗", states[(start + timedelta(minutes=25)).isoformat()])
        self.assertIn("等待可核验的时段报告", states[(start + timedelta(minutes=30)).isoformat()])
        self.assertIn("此副本的交易时段日历已过期", list(states.values())[-1])

        published = SessionHomeReport("overnight", start.date(), start + timedelta(minutes=10),
                                      start + timedelta(minutes=31), "sessions/archive/new/daily.html", "a" * 64)
        page = render_session_home([prior, published], exported_at=start + timedelta(minutes=32), **options)
        self.assertIn("已更新。", BeautifulSoup(page, "html.parser").select_one("#session-home").get_text())
        self.assertIn("sessions/archive/new/daily.html", page)
        page = render_session_home([published], exported_at=datetime(2026, 12, 25, 16, tzinfo=timezone.utc), **options)
        self.assertIn("当前无该行情源的交易窗口", BeautifulSoup(page, "html.parser").select_one("#session-home").get_text())

    def test_saved_capture_settings_and_cli_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            settings = folder / "session-settings.json"
            data = {"universe": "frozen.json", "symbols": ["aaa"], "root": "session-lab",
                    "refresh_minutes": 15, "replay_discovery_version": "v2"}
            settings.write_text(json.dumps(data))
            (folder / "frozen.json").write_text("{}")
            self.assertEqual(saved_replay_version(folder), "v2")
            self.assertEqual(saved_replay_version(folder / "other"), "v1")
            self.assertEqual(load_session_settings(settings).report_root, folder / "session-lab" / "reports")
            cli = ["run_session_operation.py", "--enable", "--baseline-root", str(folder / "decisions"),
                   "--symbols", "BBB"]
            credentials = {"ALPACA_API_KEY": "fixture", "ALPACA_API_SECRET": "fixture"}
            context = MagicMock()
            captured = Mock(return_value={"status": "collecting"})
            with patch.object(sys, "argv", cli), patch.object(run_session_operation, "dotenv_values", return_value=credentials), \
                 patch.object(run_session_operation, "open_capture_history", return_value=context), \
                 patch.object(run_session_operation, "run_capture_cycle", captured), patch("builtins.print"):
                self.assertEqual(run_session_operation.main(), 0)
            call = captured.call_args.kwargs
            self.assertEqual((call["feed"], call["symbols"], call["max_windows"], call["refresh_minutes"]),
                             ("sip", ("BBB",), 3, 15))
            self.assertEqual(call["root"], folder / "session-lab" / "capture")

            temporary_settings = folder / "temporary.json"
            temporary_settings.write_text(json.dumps({**data, "root": "temporary-lab", "feed": "boats"}))
            receipt = {"status": "published", "reused_publication": False}
            with patch.object(run_session_operation, "dotenv_values", return_value=credentials), \
                 patch.object(run_session_operation, "run_session_operation", return_value=receipt), \
                 patch.object(run_session_operation, "export_reading_reports") as export, patch("builtins.print"):
                with patch.object(sys, "argv", cli + ["--settings", str(temporary_settings)]):
                    self.assertEqual(run_session_operation.main(), 0)
                export.assert_not_called()
                with patch.object(sys, "argv", cli):
                    self.assertEqual(run_session_operation.main(), 0)
                export.assert_called_once_with(folder / "decisions")
            settings.write_text(json.dumps({**data, "all_symbols": True}))
            with self.assertRaisesRegex(ValueError, "require symbols or all_symbols"):
                load_session_settings(settings)

    def test_v2_uses_only_the_sealed_adjacent_cutoff_and_preserves_segment_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            market, inputs = write_inputs(root)
            archive = json.loads(market.read_bytes())
            dataset = json.loads(inputs.read_bytes())
            identities = {name: row["security_id"] for name, row in dataset["universe"]["symbols"].items()}
            archive["history"]["security_ids"] = identities
            current = root / "sip/2027-02-02/overnight/archive_20270202T021000Z.json"
            current.parent.mkdir(parents=True)
            current.write_text(json.dumps(archive))
            dataset["market_archive_sha256"] = hashlib.sha256(current.read_bytes()).hexdigest()
            inputs.write_text(json.dumps(dataset))
            tail = root / "sip/2027-02-01/post_market/archive_20270202T010000Z.json"
            tail.parent.mkdir(parents=True)
            quote = {"t": "2027-02-02T00:59:58+00:00", "bp": 97.99, "ap": 98.01, "bs": 100, "as": 100}
            tail.write_text(json.dumps({"schema_version": 1, "checked_at_utc": "2027-02-02T01:20:00+00:00",
                                       "history": {"feed": "sip", "start": "2027-02-02T00:55:00+00:00",
                                                   "end": "2027-02-02T01:00:00+00:00", "security_ids": identities},
                                       "quotes": {name: [quote if name != "QQQ" else {**quote, "bp": 99.99, "ap": 100.01}]
                                                  for name in archive["quotes"]},
                                       "trades": {name: [] for name in archive["quotes"]}}))
            seal = tail.with_suffix(".sha256.json")
            digest = hashlib.sha256(tail.read_bytes()).hexdigest()
            seal.write_text(json.dumps({"sha256": digest}))
            config = load_config(str(CONFIG))
            options = dict(delay_seconds=900, discovery_version="v2")
            auto = build_session_selection(current, inputs, config, auto_prior_market=True, **options)
            explicit = build_session_selection(current, inputs, config, prior_market_path=tail, **options)
            self.assertEqual(auto.market, explicit.market)
            self.assertEqual(auto.market["prior_market_sha256"], digest)
            self.assertTrue(any(row["opening_gap"] for row in auto.market["rows"]))
            trace = replay_first_triggers(current, cross_section_path=inputs, auto_prior_market=True,
                                          include_lifecycle=True, **options)
            self.assertEqual(trace["prior_market_sha256"], digest)
            self.assertEqual(trace["lifecycle"], auto.trigger_history)
            tail.write_bytes(tail.read_bytes() + b"\n")
            with self.assertLogs("ai_value_scanner.session_replay", level="WARNING") as log:
                corrupted = build_session_selection(current, inputs, config, auto_prior_market=True, **options)
            self.assertIn("checksum mismatch", "\n".join(log.output))
            self.assertEqual(corrupted.market, build_session_selection(current, inputs, config, **options).market)
