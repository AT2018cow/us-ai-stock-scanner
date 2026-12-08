from dataclasses import replace
from datetime import datetime
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai_value_scanner.config import load_config
from ai_value_scanner.reporting.session import read_session_report, write_session_report
from ai_value_scanner.session_replay import _time
from ai_value_scanner.session_selection import build_session_selection
from ai_value_scanner.session_topics import SESSION_TOPIC_BENCHMARKS
from ai_value_scanner.strategy.topics import TOPIC_ORDER
from test_session_downside import _frozen_downside
from test_session_selection import CONFIG


def topic_inputs(folder, *, paused, **options):
    archive, inputs = _frozen_downside(folder, topic_watchlist=True, **options)
    data = json.loads(inputs.read_bytes())
    baseline = data["official_baseline"]
    policy = json.dumps({"decision_date": baseline["trade_date"], "strategy_style": "production",
                         "input_provenance": {"legacy_lists_paused": paused}})
    baseline.update(source="validated production publication", topics_paused=paused,
                    manifest_sha256=hashlib.sha256(policy.encode()).hexdigest(), topics={"research_pool": ["ARCHIVED"]})
    data["topic_policy_manifest"] = policy
    for item in data["filings"].values():
        item["metrics"].update(shares_outstanding=100e6, adjusted_ebit_yoy=0.15, ebit_yoy=0.14, net_income_yoy=0.15,
                               operating_cash_flow=1.2e9, fundamental_quality_score=0.9,
                               ai_disclosure_score=.9, ai_backlog_signal=.8)
    day = "2027-02-01"
    data["topic_benchmarks"] = {"contract": SESSION_TOPIC_BENCHMARKS, "feed": "sip", "adjustment": "raw",
                               "completed_through": day, "available_at_utc": day + "T22:00:00+00:00",
                               "daily_history": {"SMH": data["daily_history"]["QQQ"]}}
    inputs.write_text(json.dumps(data))
    return archive, inputs


class SessionTopicsTests(unittest.TestCase):
    def setUp(self):
        self.config = replace(load_config(str(CONFIG)), enable_short_research=False, ai_link_benchmark_etfs=["SMH"],
                              research_pool_min_score=0, channel_profiles={"core_ai": {}}, min_price=5)

    def selection(self, archive, inputs):
        return build_session_selection(archive, inputs, self.config, delay_seconds=0, capture_clock=True)

    def test_paused_themes_do_not_pause_the_pool_or_change_long_selection(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            archive, inputs = topic_inputs(folder, paused=True)
            result = self.selection(archive, inputs)
            topics = result.session_topics
            self.assertTrue(topics["scope"]["complete_capture"])
            self.assertEqual((topics["scope"]["theme_names"], topics["scope"]["quoted_theme_names"]), (8, 7))
            for group in TOPIC_ORDER:
                self.assertEqual(topics["lists"][group], {"status": "paused", "symbols": []})
            self.assertEqual(topics["lists"]["research_pool"]["status"], "recomputed")
            self.assertTrue(topics["lists"]["research_pool"]["symbols"])
            data = json.loads(inputs.read_bytes())
            data.pop("topic_benchmarks")
            inputs.write_text(json.dumps(data))
            control = self.selection(archive, inputs)
            self.assertEqual((result.decisions, result.shortlist), (control.decisions, control.shortlist))
            self.assertEqual(control.session_topics["lists"]["research_pool"]["status"], "unavailable")
            with patch("ai_value_scanner.reporting.session.datetime", wraps=datetime) as clock:
                clock.now.return_value = _time("2027-02-02T15:00:05Z")
                snapshot = write_session_report(folder / "reports", result, config_sha256="a" * 64)
            report = read_session_report(snapshot).decode()
            self.assertIn("正式专题当时暂停，研究池独立", report)
            self.assertIn("研究池 · 已按时段证据重算", report)
            self.assertIn("ARCHIVED", report)
            evidence = (snapshot / "session_topics.json").read_bytes()
            manifest = json.loads((snapshot / "run_manifest.json").read_bytes())
            self.assertEqual(manifest["files_sha256"]["session_topics.json"], hashlib.sha256(evidence).hexdigest())

    def test_active_gate_computes_topics_but_unverified_switch_never_opens_it(self):
        with TemporaryDirectory() as tmp:
            archive, inputs = topic_inputs(Path(tmp), paused=False)
            initial = self.selection(archive, inputs)
            topics = initial.session_topics
            self.assertEqual(topics["reason_codes"], [])
            self.assertTrue(all(topics["lists"][group]["status"] == "recomputed" for group in TOPIC_ORDER))
            self.assertEqual(topics["lists"]["low_value"]["symbols"], ["TREND", "PEERA", "PEERB"])
            self.assertEqual(topics["lists"]["research_pool"]["status"], "recomputed")
            with patch("ai_value_scanner.session_topics._topic_frames", side_effect=ValueError("test topic failure")):
                isolated = self.selection(archive, inputs)
            self.assertEqual(isolated.shortlist, initial.shortlist)
            self.assertIn("SESSION_TOPIC_RANKING_FAILED", isolated.session_topics["reason_codes"])
            self.assertEqual(isolated.session_topics["lists"]["research_pool"], topics["lists"]["research_pool"])
            data = json.loads(inputs.read_bytes())
            data["topic_policy_manifest"] += " "
            inputs.write_text(json.dumps(data))
            unknown = self.selection(archive, inputs).session_topics
            self.assertIn("SESSION_TOPIC_OFFICIAL_TREND_UNKNOWN", unknown["reason_codes"])
            self.assertTrue(all(unknown["lists"][group]["status"] == "unavailable" for group in TOPIC_ORDER))
            self.assertEqual(unknown["lists"]["research_pool"]["status"], "recomputed")

    def test_unqueried_quote_or_filing_is_not_an_empty_eligible_screen(self):
        for options in ({"drop_capture": ("NOQ",)}, {"all_below_price": True}, {}):
            with self.subTest(options=options), TemporaryDirectory() as tmp:
                archive, inputs = topic_inputs(Path(tmp), paused=False, **options)
                data = json.loads(inputs.read_bytes())
                if not options:
                    data["filings"].pop("TREND")
                    inputs.write_text(json.dumps(data))
                result = self.selection(archive, inputs).session_topics
                if options.get("all_below_price"):
                    self.assertTrue(all(r["status"] == "no_candidates" for r in result["lists"].values()))
                else:
                    reason = "SESSION_TOPIC_SCOPE_INCOMPLETE" if options else "SESSION_TOPIC_COMPARABLE_ROWS_INCOMPLETE"
                    self.assertIn(reason, result["reason_codes"])
                    self.assertTrue(all(r["status"] == "unavailable" for r in result["lists"].values()))

    def test_changing_theme_membership_after_market_freeze_invalidates_the_scope(self):
        with TemporaryDirectory() as tmp:
            archive, inputs = topic_inputs(Path(tmp), paused=False)
            data = json.loads(inputs.read_bytes())
            data["universe"]["symbols"]["NOQ"]["theme_memberships"] = []
            inputs.write_text(json.dumps(data))
            topics = self.selection(archive, inputs).session_topics
            self.assertIn("SESSION_TOPIC_SCOPE_INCOMPLETE", topics["reason_codes"])
            self.assertFalse(topics["scope"]["complete_capture"])
