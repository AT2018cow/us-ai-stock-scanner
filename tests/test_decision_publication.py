"""Official publication readback, using only temporary snapshots."""
from __future__ import annotations

import json
import io
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

import pandas as pd
from bs4 import BeautifulSoup

from ai_value_scanner.decision import build_stock_decisions
from ai_value_scanner.market_data import official_eod_window, sip_publication_window
from ai_value_scanner.reporting.publication import latest_list_status, read_publication_asof, write_publication_attempt
from ai_value_scanner.reporting.reader import _body, export_reading_reports
from ai_value_scanner.reporting.snapshot import load_snapshot_decisions, write_decision_snapshot
from ai_value_scanner.scanner import write_latest_decision_pointer
from ai_value_scanner.validation.decision_snapshot import validate_snapshot
from scripts import decision_status, run_daily_cron
from test_code_review_repair_r07_alerts import BASE as READY_METRICS


def clock(token: str) -> datetime:
    return datetime.fromisoformat(token).replace(tzinfo=timezone.utc)


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        scanner_clock = patch("ai_value_scanner.scanner.datetime")
        self.scanner_clock = scanner_clock.start()
        self.addCleanup(scanner_clock.stop)
        self.scanner_clock.now.return_value = clock("2026-11-23T23:05:00")

    def _snapshot(self, day, *, mode="sip_eod", feed="sip", validate=False, metrics=None, previous=None,
                  generated=None):
        provenance = {"market_data_mode": mode, "market_data_feed": feed}
        generated = generated or f"{day}T23:00:00+00:00"
        decisions = build_stock_decisions(
            pd.DataFrame([{**(metrics or {}), "symbol": "AAA", "market_asof": day}]),
            decision_date=day, generated_at_utc=generated,
            run_provenance=provenance, policy_version="v2", previous_by_symbol=previous,
        )
        return write_decision_snapshot(
            output_root=self.root, strategy_style="production", decisions=decisions,
            daily_attention=decisions, weekly_attention=decisions, decision_date=day,
            generated_at_utc=generated, config_fingerprint="test",
            code_sha="fixture", input_provenance=provenance, policy_version="v2",
            layout_version="v2", validate_attention_cap=15 if validate else None,
        )

    def _publish(self, day):
        return write_latest_decision_pointer(self.root, decision_date=day, strategy_style="production")

    def _status(self, when):
        return latest_list_status(self.root, "production", clock(when))

    def _pin_manifest(self, published, manifest, *, legacy=False):
        pointer = json.loads(published.read_bytes())
        if legacy:
            pointer.pop("manifest_sha256", None)
            pointer.pop("first_readable_at_utc", None)
        else:
            pointer["manifest_sha256"] = sha256(manifest.read_bytes()).hexdigest()
        published.write_text(json.dumps(pointer))

    def test_calendar_window_uses_previous_session_during_market_and_holiday(self):
        self._snapshot("2026-11-25")
        self.scanner_clock.now.return_value = clock("2026-11-25T23:05:00")
        self._publish("2026-11-25")
        for when in ("2026-11-26T21:30:00", "2026-11-27T17:00:00"):
            with self.subTest(when=when):
                self.assertEqual(self._status(when)["status"], "current")
        self.assertEqual(self._status("2026-11-27T18:19:59")["status"], "awaiting_sip")
        self.assertEqual(self._status("2026-11-27T18:20:00")["status"], "overdue")

    def test_historical_lookup_uses_only_valid_formal_receipts_visible_by_cutoff(self):
        directory = self.root / "publication_attempts" / "production" / "formal"
        directory.mkdir(parents=True)
        for day in ("2026-11-23", "2026-11-24", "2026-11-25"):
            self._snapshot(day)
            self.scanner_clock.now.return_value = clock(f"{day}T23:05:00")
            pointer = json.loads(self._publish(day).read_bytes())
            if day == "2026-11-24":
                pointer["manifest_sha256"] = "invalid"
            (directory / f"{day}.json").write_text(json.dumps({
                "mode": "formal", "status": "published", "strategy_style": "production", "published_session": day,
                "publication": pointer, "exit_code": 1,
            }))
        (directory / "malformed.json").write_text("[]")
        self.assertEqual(read_publication_asof(
            self.root, "production", asof=clock("2026-11-25T12:00:00"),
        )["decision_date"], "2026-11-23")
        self.assertEqual(read_publication_asof(
            self.root, "production", asof=clock("2026-11-25T23:05:00"),
        )["decision_date"], "2026-11-25")
        with self.assertRaisesRegex(FileNotFoundError, "no verified publication"):
            read_publication_asof(self.root, "production", asof=clock("2026-11-23T23:04:59"))

    def test_duplicate_receipt_cannot_hide_a_valid_formal_pointer_or_vice_versa(self):
        day = "2026-11-23"
        self._snapshot(day)
        latest = self._publish(day)
        valid = json.loads(latest.read_bytes())
        broken = {**valid, "action_list_md": "wrong/action_list.md"}
        directory = self.root / "publication_attempts" / "production" / "formal"
        directory.mkdir(parents=True)
        receipt = directory / "duplicate.json"
        asof = clock(f"{day}T23:05:00")
        for live, archived in ((valid, broken), (broken, valid)):
            with self.subTest(live_valid=live is valid):
                latest.write_text(json.dumps(live))
                receipt.write_text(json.dumps({"mode": "formal", "status": "published", "strategy_style": "production",
                                               "published_session": day, "publication": archived}))
                actual = read_publication_asof(self.root, "production", asof=asof)
                self.assertEqual(actual["action_list_md"], valid["action_list_md"])
                self.assertEqual(actual["manifest_sha256"], valid["manifest_sha256"])

    def test_calendar_dst_and_utc_rollover(self):
        for when, expected, phase in (
            ("2026-11-02T20:00:00", "2026-10-30", "market_open"),
            ("2026-11-02T21:19:59", "2026-11-02", "awaiting_sip"),
            ("2026-11-03T01:00:00", "2026-11-02", "available"),
            ("2026-10-30T20:20:00", "2026-10-30", "available"),
        ):
            with self.subTest(when=when):
                now = clock(when)
                day, window = sip_publication_window(now)
                self.assertEqual((str(day), window), (expected, phase))
                if phase == "available":
                    self.assertEqual(official_eod_window(now)[0], day)
                else:
                    with self.assertRaises(ValueError):
                        official_eod_window(now)

    def test_concurrent_publication_preserves_first_timestamp(self):
        self._snapshot("2026-11-23")
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(self._publish, "2026-11-23")
            b = pool.submit(self._publish, "2026-11-23")
            path = a.result()
            self.assertEqual(path, b.result())
        before = json.loads(path.read_bytes())
        self.assertIsNotNone(before["first_readable_at_utc"])
        self._publish("2026-11-23")
        self.assertEqual(json.loads(path.read_bytes()), before)

    def test_sip_pointer_respects_normal_and_early_close_delay(self):
        for day, close_hour in (("2026-11-23", 21), ("2026-11-27", 18)):
            with self.subTest(day=day):
                exact = f"{day}T{close_hour:02d}:20:00"
                early = f"{day}T{close_hour:02d}:19:59"
                self._snapshot(day, generated=clock(exact).isoformat())
                self.scanner_clock.now.return_value = clock(early)
                old = self.root / "latest_production.json"
                previous_bytes = old.read_bytes() if old.exists() else None
                with self.assertRaisesRegex(ValueError, "completed-session delay"):
                    self._publish(day)
                self.assertEqual(old.read_bytes() if old.exists() else None, previous_bytes)
                self.scanner_clock.now.return_value = clock(exact)
                pointer_path = self._publish(day)
                self.assertEqual(self._status(exact)["status"], "current")

                pointer = json.loads(pointer_path.read_bytes())
                # A restored pointer must not be trusted even after the delay.
                pointer_path.write_text(json.dumps({**pointer, "first_readable_at_utc": clock(early).isoformat()}))
                self.assertEqual(self._status(early)["status"], "invalid")
                self.assertEqual(self._status(exact)["status"], "invalid")
                with self.assertRaisesRegex(ValueError, "precedes snapshot generation"):
                    self._publish(day)
                pointer_path.write_text(json.dumps(pointer))

    def test_sip_rejects_early_generated_and_non_session_archives(self):
        for day, generated, error in (
            ("2026-11-23", "2026-11-23T21:01:00", "generated before the completed-session delay"),
            ("2026-11-21", "2026-11-21T23:00:00", "not a trading session"),
        ):
            with self.subTest(day=day):
                self._snapshot(day, generated=clock(generated).isoformat())
                with self.assertRaisesRegex(ValueError, error):
                    self._publish(day)
                self.assertFalse((self.root / "latest_production.json").exists())

    def test_legacy_first_publication_time_stays_unknown(self):
        self._snapshot("2026-11-23")
        path = self._publish("2026-11-23")
        legacy = json.loads(path.read_bytes())
        legacy.pop("first_readable_at_utc")
        legacy.pop("manifest_sha256")
        path.write_text(json.dumps(legacy))
        self._publish("2026-11-23")
        result = self._status("2026-11-24T03:00:00")
        self.assertEqual(result["status"], "current")
        self.assertIsNone(result["first_readable_at_utc"])

    def test_pointer_time_must_follow_generation_and_be_visible_at_readback(self):
        self._snapshot("2026-11-23")
        path = self._publish("2026-11-23")
        read_at = "2026-11-24T00:00:00"
        pointer = json.loads(path.read_bytes())
        for first, status, detail in (
            ("2026-11-23T23:00:00Z", "current", None),
            ("2026-11-23T17:59:59-05:00", "invalid", "precedes snapshot generation"),
            ("2026-11-24T00:00:01Z", "invalid", "is in the future"),
            ("2026-11-23T23:05:00", "invalid", "include their timezone"),
        ):
            with self.subTest(first=first):
                path.write_text(json.dumps({**pointer, "first_readable_at_utc": first}))
                result = self._status(read_at)
                self.assertEqual(result["status"], status)
                if detail is not None:
                    self.assertIn(detail, result["error"])

    def test_bad_manifest_cannot_be_treated_as_current_or_republished(self):
        snapshot = self._snapshot("2026-11-23")
        self._publish("2026-11-23")
        manifest = snapshot.run_manifest_json
        manifest.write_text(manifest.read_text() + "\n")
        self.assertEqual(self._status("2026-11-24T03:00:00")["status"], "invalid")
        with self.assertRaisesRegex(ValueError, "manifest SHA256 changed"):
            self._publish("2026-11-23")

    def test_invalid_manifest_counts_are_reported_by_the_status_cli(self):
        snapshot = self._snapshot("2026-11-23")
        manifest = snapshot.run_manifest_json
        original = json.loads(manifest.read_bytes())
        published = self._publish("2026-11-23")
        for counts, detail in (
            (["legacy-counts"], "counts must be an object"),
            ([], "counts must be an object"),
            (None, "counts must be an object"),
            ({"decisions": True}, "counts.decisions must be a nonnegative integer"),
            ({"decisions": 1.5}, "counts.decisions must be a nonnegative integer"),
            ({"decisions": -1}, "counts.decisions must be a nonnegative integer"),
        ):
            manifest.write_text(json.dumps({**original, "counts": counts}))
            direct = validate_snapshot(snapshot.root)
            self.assertFalse(direct["ok"])
            self.assertTrue(any(detail in error for error in direct["errors"]))
            for legacy in (False, True):
                with self.subTest(counts=counts, legacy=legacy):
                    self._pin_manifest(published, manifest, legacy=legacy)
                    output = io.StringIO()
                    argv = ["decision_status", "--snapshot-root", str(self.root), "--json"]
                    with patch.object(sys, "argv", argv), redirect_stdout(output):
                        self.assertEqual(decision_status.main(), 1)
                    status = json.loads(output.getvalue())
                    self.assertEqual(status["status"], "invalid")
                    self.assertIn(detail, status["error"])

    def test_cron_finishes_receipt_when_reused_snapshot_fails_readback(self):
        self.root = self.root / "decisions"
        snapshot = self._snapshot("2026-11-23")
        published = self._publish("2026-11-23")
        manifest = snapshot.run_manifest_json
        manifest.write_text(json.dumps({**json.loads(manifest.read_bytes()), "counts": ["broken"]}))
        self._pin_manifest(published, manifest)
        cfg = SimpleNamespace(strategy_style="production", official_market_mode="sip_eod",
                              sec_cache_ttl_submissions_sec=60, max_symbols=None, output_dir=self.root.parent)

        def reuse(_args, _cfg, _repo, receipt):
            receipt.update(status="reused", reason_code=None, prewarm_status="succeeded")
            return 0

        with (
            patch.object(sys, "argv", ["run_daily_cron"]),
            patch.object(run_daily_cron, "datetime") as cron_clock,
            patch.object(run_daily_cron, "load_dotenv"),
            patch.object(run_daily_cron, "load_config", return_value=cfg),
            patch.object(run_daily_cron, "_run_attempt", side_effect=reuse),
        ):
            cron_clock.now.return_value = clock("2026-11-23T23:30:00")
            with self.assertRaises(SystemExit) as exc:
                run_daily_cron.main()
        self.assertEqual(exc.exception.code, 1)
        receipt_path, = (self.root / "publication_attempts/production/formal").glob("*.json")
        receipt = json.loads(receipt_path.read_bytes())
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["reason_code"], "latest_pointer_verification_failed")
        self.assertEqual(receipt["exit_code"], 1)
        self.assertIn("finished_at_utc", receipt)

    def test_stale_readback_reports_current_session_failure(self):
        self._snapshot("2026-11-23")
        self._publish("2026-11-23")
        path = self.root / "publication_attempts" / "production" / "formal" / "1.json"
        write_publication_attempt(path, {"expected_session": "2026-11-24", "status": "running"})
        now = "2026-11-24T21:30:00"
        self.assertEqual(self._status(now)["reason_code"], "unfinished_publication_attempt")
        write_publication_attempt(path, {
            "expected_session": "2026-11-24", "status": "failed",
            "reason_code": "missing_alpaca_credentials",
        })
        result = self._status(now)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason_code"], "missing_alpaca_credentials")
        self.assertEqual(result["published_session"], "2026-11-23")

    def test_render_validation_failure_allows_same_session_retry(self):
        with patch("ai_value_scanner.reporting.snapshot.render_detailed_report", return_value="broken"):
            with self.assertRaisesRegex(ValueError, "official snapshot failed validation"):
                self._snapshot("2026-11-23", validate=True)
        for path in self.root.glob("2026-11-23/*"):
            self.fail(f"Rejected staging left {path}")
        self._snapshot("2026-11-23", validate=True)
        self._publish("2026-11-23")
        self.assertEqual(self._status("2026-11-24T03:00:00")["status"], "current")

    def test_frozen_streaks_survive_archive_backfill(self):
        self._snapshot("2026-11-19")
        current = self._snapshot("2026-11-23", validate=True)
        self._publish("2026-11-23")
        self._snapshot("2026-11-20")
        manifest = json.loads(current.run_manifest_json.read_text())
        self.assertEqual(manifest["in_list_streaks"], {"AAA": 2})
        self.assertEqual(self._status("2026-11-24T03:00:00")["status"], "current")
        manifest.pop("in_list_streaks")
        current.run_manifest_json.write_text(json.dumps(manifest))
        legacy_result = validate_snapshot(current.root)
        self.assertTrue(legacy_result["ok"], legacy_result["errors"])

    def test_saved_homepage_recommends_only_same_feed_with_verified_publication(self):
        from ai_value_scanner.reporting.session import _advance_research_pointer, read_session_publication_receipt
        from ai_value_scanner.session_selection import SESSION_SELECTION_VERSION

        self._snapshot("2026-11-20")
        self._publish("2026-11-20")
        (self.root / "session-settings.json").write_text(json.dumps({"universe": "frozen.json", "symbols": ["AAA"]}))
        reports = self.root / "session_operations" / "reports"
        day = "2026-12-08"

        def make_report(phase, feed, clock_mode, cutoff, now):
            snapshot = reports / day / phase / f"{feed}-{clock_mode}"
            snapshot.mkdir(parents=True)
            identity = {"contract": SESSION_SELECTION_VERSION, "feed": feed, "phase": phase,
                        "trade_date": day, "cutoff_utc": cutoff, "clock_mode": clock_mode,
                        "clock_delay_seconds": 1200, "observed_delay_seconds": 1200, "shortlist": ["AAA"]}
            (snapshot / "daily.html").write_text(f"<p>{phase} {feed} {clock_mode}</p>")
            (snapshot / "run_manifest.json").write_text(json.dumps({**identity, "files_sha256": {
                "daily.html": sha256((snapshot / "daily.html").read_bytes()).hexdigest()}}))
            with patch("ai_value_scanner.reporting.session.datetime", wraps=datetime) as publishing:
                publishing.now.return_value = clock(now)
                _advance_research_pointer(reports, snapshot, identity)
            return snapshot

        sip = make_report("overnight", "sip", "recorded_capture", f"{day}T02:10:00+00:00", f"{day}T02:31:00")
        make_report("overnight", "sip", "historical_research", f"{day}T02:15:00+00:00", f"{day}T02:36:00")
        make_report("overnight", "boats", "recorded_capture", f"{day}T02:20:00+00:00", f"{day}T02:41:00")
        published = read_session_publication_receipt(reports, sip)
        with patch("ai_value_scanner.reporting.reader.datetime", wraps=datetime) as export_time, self.assertLogs(
            "ai_value_scanner.reporting.reader", level="WARNING",
        ):
            export_time.now.return_value = clock(f"{day}T02:42:00")
            index = export_reading_reports(self.root)
            homepage = BeautifulSoup(index.read_text(), "html.parser")
            self.assertIn("最近可读", homepage.select_one("#session-home").get_text())
            self.assertEqual((index.parent / homepage.select_one("#session-home a")["href"]).read_bytes(),
                             (sip / "daily.html").read_bytes())
            self.assertTrue(homepage.find("a", string="阅读日报"))
            (reports / "publication_history" / f"{published['pointer']['manifest_sha256']}.json").unlink()
            index = export_reading_reports(self.root)
            homepage = BeautifulSoup(index.read_text(), "html.parser")
            self.assertIn("暂无经过发布核验", homepage.select_one("#session-home").get_text())
            self.assertIsNone(homepage.select_one("#session-home a"))

    def test_missing_detail_fails_readback_with_unchanged_manifest(self):
        snapshot = self._snapshot("2026-11-23")
        self._publish("2026-11-23")
        (snapshot.detailed_dir / "AAA.md").unlink()
        result = self._status("2026-11-24T03:00:00")
        self.assertEqual(result["status"], "invalid")
        self.assertIn("missing detailed report", result["error"])

    def test_portable_reading_reports_follow_latest_and_valid_history_only(self):
        self._snapshot("2026-11-17", mode="snapshot", feed="iex")
        self._snapshot("2026-11-18")
        self._publish("2026-11-18")
        index = export_reading_reports(self.root)
        self.assertIn("最近发布 · 2026-11-18", index.read_text())
        self._snapshot("2026-11-19")
        current = self._snapshot("2026-11-20")
        digest = current.decisions_jsonl.read_bytes()
        markdown = {path: path.read_bytes() for path in current.root.rglob("*.md")}
        self._publish("2026-11-20")
        export_reading_reports(self.root)
        self.assertNotIn("history/2026-11-19/daily.html", index.read_text())
        export_reading_reports(self.root, include_history=True)
        home = index.read_text()
        self.assertIn("最近发布 · 2026-11-20", home)
        self.assertIn("history/2026-11-19/daily.html", home)
        self.assertNotIn("2026-11-17", home)
        self.assertEqual(current.decisions_jsonl.read_bytes(), digest)
        self.assertTrue(markdown)
        for path, source in markdown.items():
            self.assertEqual(path.read_bytes(), source)
        folder = index.parent / "history" / "2026-11-20"
        for page in ("daily.html", "weekly.html", "detailed/AAA.html"):
            report = BeautifulSoup((folder / page).read_text(), "html.parser")
            self.assertIsNotNone(report.select_one("main#report-scroll"))
            self.assertFalse(report.select('a[href^="#"], script[src], link[href]'))
            self.assertTrue(all(urlsplit(a["href"]).scheme in {"http", "https"} for a in report.select("a[href]")))
            style = report.style.string
            self.assertIn("overflow:auto", style)
            self.assertIn("@media (prefers-color-scheme: dark)", style)
            self.assertIn('html[data-theme="dark"]', style)
            ids = [tag["id"] for tag in report.select("[id]")]
            self.assertEqual(len(ids), len(set(ids)))
            controls = report.select('button[type="button"][data-jump][hidden]')
            self.assertTrue(controls)
            self.assertTrue(all(control["data-jump"] in ids for control in controls))
            self.assertEqual(report.html["lang"], "en")
            self.assertNotRegex(str(report), r"Ready age|Previous action:|State change:|[一-龥]")
            if page == "daily.html":
                self.assertEqual(report.h1.get_text(), "Daily Snapshot")
                self.assertIn("target.tagName === 'A'", report.script.string)
                self.assertIn("rest.querySelector('[data-shape]:not([hidden])')", report.script.string)
                self.assertEqual(report.select_one("#card-1 summary b").text, "AAA")
                self.assertIn("Downside Research", report.get_text())
                self.assertNotIn("Quick Jump", report.get_text())
                self.assertFalse(report.select("header button, button[data-jump^='card-']"))
                panels = report.select(".report-content > details.report-panel")
                self.assertEqual([node["id"] for node in panels[:3]], ["momentum-watch", "actions", "off-list"])
                self.assertTrue(all(not node.has_attr("open") and node.summary.h2 for node in panels))
                self.assertIn("Not an entry signal", panels[0].summary.text)
                self.assertIsNotNone(report.select_one("#actions > .action-group[open] > #card-1 .inline-report"))
            if page == "weekly.html":
                self.assertEqual(report.h1.text, "Trend Review")
                self.assertTrue(report.select_one("#period-5[checked]"))
                self.assertEqual(len(report.select(".period")), 4)
                for period in report.select(".period"):
                    self.assertIsNotNone(period.select_one(".highlights"))
                    self.assertIsNotNone(period.select_one("details.report-panel:not([open]) > summary > h3"))
                self.assertIsNotNone(report.select_one(".range-60 details.report-panel > .company-history"))
                self.assertFalse(report.select(".periods > button[data-jump]"))
                self.assertIn("20 sessions", report.select_one(".range-20").text)
                self.assertEqual(report.select_one("#weekly .weekly-stock summary b").text, "AAA")
            if page in {"daily.html", "weekly.html"}:
                inline = report.select_one("details.inline-report")
                self.assertEqual(inline.summary.get_text(), "Full Report · AAA")
                self.assertIn("Company Report", inline.h1.get_text())
                self.assertIsNotNone(inline.select_one("table"))
                self.assertFalse(inline.has_attr("open"))
        self.assertIn("review.html?day=2026-11-20", home)
        self.assertIn('"detailSymbols":["AAA"]', (folder / "review-data.js").read_text())
        for path in index.parent.rglob("*.html"):
            doc = BeautifulSoup(path.read_text(), "html.parser")
            with self.subTest(page=path):
                self.assertEqual(doc.html.get("data-theme"), "dark")
                self.assertIn('html[data-theme="dark"]', doc.style.string)
                self.assertIn('html[data-theme="light"]', doc.style.string)
                self.assertNotRegex(doc.style.string, r":root\s*\{\s*color-scheme\s*:\s*light")
            for a in doc.select("a[href]"):
                ref = urlsplit(a["href"])
                if ref.scheme:
                    continue
                with self.subTest(path=path, href=a["href"]):
                    self.assertTrue((path.parent / ref.path).is_file() if ref.path else ref.fragment)
                    if ref.fragment:
                        self.assertIsNotNone(doc.find(id=ref.fragment))
        export_reading_reports(self.root)
        self.assertEqual(index.read_text(), home)

    def test_session_workbench_exports_exact_source_and_keeps_older_notes_addressable(self):
        from ai_value_scanner.config import load_config
        from ai_value_scanner.reporting.session import write_session_report
        from ai_value_scanner.reporting.session_review import load_session_review
        from ai_value_scanner.session_selection import build_session_selection
        from test_session_selection import CONFIG, write_inputs

        self._snapshot("2026-11-20")
        self._publish("2026-11-20")
        market, dataset = write_inputs(self.root)
        selection = build_session_selection(market, dataset, load_config(str(CONFIG)), delay_seconds=900)
        root = self.root / "research"
        first = write_session_report(root, selection, config_sha256="a" * 64)
        digest = sha256((first / "run_manifest.json").read_bytes()).hexdigest()
        index = export_reading_reports(self.root, session_root=root)
        self.assertIn(f"review.html?snapshot={digest}", index.read_text())
        archive = index.parent / "sessions" / "archive" / digest

        def payload(folder):
            source = (folder / "review-data.js").read_text()
            return json.loads(source.removeprefix("window.receiveResearchDay(").removesuffix(");\n"))

        r = payload(archive)
        self.assertEqual(r["digest"], digest)
        self.assertEqual(r["session"]["phase"], "overnight")
        self.assertEqual(r["session"]["clockMode"], "historical_research")
        self.assertIsNone(r["readable"])
        self.assertEqual(r["universe"]["LATE"]["coverage"], "financial_evidence_pending")
        self.assertIn("LATE", {d["symbol"] for d in r["leads"]})
        self.assertEqual(r["comparisons"]["C"], r["daily"])
        lead = next(d for d in r["records"] if d["symbol"] == "LEAD")
        self.assertEqual(lead["securityId"], "issuer-share-class:LEAD")
        self.assertIsNotNone(lead["quote"])
        self.assertEqual((archive / "detailed" / "LEAD.html").read_bytes(),
                         (first / "detailed" / "LEAD.html").read_bytes())

        # Older frozen replays did not export lifecycle or cover rows that
        # had historical quotes but did not reach enrichment.
        legacy = self.root / "legacy-session"
        legacy.mkdir()
        mf = json.loads((first / "run_manifest.json").read_bytes())
        mf["files_sha256"].pop("trigger_history.json")
        mf.pop("official_comparison_members")
        mf.pop("repriced_comparison_members")
        for name in ("market.json", "coverage.json"):
            doc = json.loads((first / name).read_bytes())
            if name == "market.json":
                doc.pop("available_at_utc")
            else:
                doc["coverage"].pop("LATE")
                doc["coverage"]["ZZZ"] = doc["admission"]["ZZZ"] = "session_quote_unavailable"
            raw = json.dumps(doc).encode()
            (legacy / name).write_bytes(raw)
            mf["files_sha256"][name] = sha256(raw).hexdigest()
        (legacy / "decisions.jsonl").write_bytes((first / "decisions.jsonl").read_bytes())
        (legacy / "run_manifest.json").write_text(json.dumps(mf))
        old, _ = load_session_review(root, legacy, mf)
        self.assertEqual(old["universe"]["LATE"]["coverage"], "market_only")
        self.assertEqual(old["universe"]["ZZZ"], {
            "coverage": "not_in_session_scope", "archivedCoverage": "session_quote_unavailable",
            "admission": "not_in_session_scope", "origin": None,
        })
        self.assertIsNone(old["comparisons"]["A"])
        self.assertIsNone(old["comparisons"]["B"])
        self.assertIsNone(next(row for row in old["leads"] if row["symbol"] == "LATE")["firstCutoff"])

        second = write_session_report(root, selection, config_sha256="b" * 64, revision_reason="new archive")
        second_digest = sha256((second / "run_manifest.json").read_bytes()).hexdigest()
        self.assertNotEqual(second_digest, digest)
        export_reading_reports(self.root, session_root=root)
        self.assertIn(f"review.html?snapshot={second_digest}", index.read_text())
        self.assertEqual(payload(archive)["digest"], digest)
        options = BeautifulSoup(index.with_name("review.html").read_text(), "html.parser").select("#day option")
        self.assertEqual({o["value"] for o in options}, {"2026-11-20", digest, second_digest})

        (second / "coverage.json").write_text("{}")
        with self.assertLogs("ai_value_scanner.reporting.reader", level="WARNING") as log:
            export_reading_reports(self.root, session_root=root)
        self.assertIn("session review checksum mismatch", "\n".join(log.output))
        home = index.read_text()
        self.assertIn("最近发布 · 2026-11-20", home)
        self.assertIn("sessions/overnight.html", home)
        self.assertNotIn(f"review.html?snapshot={second_digest}", home)
        export_reading_reports(self.root)
        self.assertNotIn("分时段研究", index.read_text())
        self.assertNotIn('data-phase="overnight"', index.with_name("review.html").read_text())
        self.assertEqual(payload(archive)["digest"], digest)

    def test_inline_details_keep_jump_targets_local_and_sanitize_source_markup(self):
        report = _body(
            '[One](./detailed/AAA.md)\n\n- [Two](detailed/AAA.md)\n\n'
            '<a href="../index.html">Old nav</a> · <a href="javascript:alert(1)">Unsafe</a>',
            load_detail=lambda path: (
                '<a id="top" onclick="alert(1)"></a>\n\n[Back to top](#top)\n\n'
                '<script>alert(1)</script>\n\n[SEC](https://www.sec.gov/)'
            ) if path == "detailed/AAA.md" else None,
        )
        self.assertFalse(report.select("p details, script, [onclick]"))
        inline = report.select("details.inline-report")
        self.assertEqual(len(inline), 2)
        for i, detail in enumerate(inline, 1):
            self.assertEqual(detail.button["data-jump"], f"full-{i}-top")
            self.assertIsNotNone(detail.find(id=f"full-{i}-top"))
        self.assertEqual([a["href"] for a in report.select("a[href]")], ["https://www.sec.gov/"] * 2)

    def test_standalone_report_keeps_followed_stock_labels_and_csv_context(self):
        report = _body(
            '- [AAA](./detailed/AAA.md) · HOLD_MONITOR\n'
            '- **BBB** · [Excluded](./universe_exclusions.jsonl) · `below_price`\n\n'
            'Evidence note. [CSV](./short_candidates.csv) · Keep this context.',
            load_detail=lambda path: '# Detailed Report — AAA' if path == 'detailed/AAA.md' else None,
            short_csv='symbol\nAAA\n',
        )
        followed, excluded = report.select("li")
        self.assertTrue(followed.get_text(" ", strip=True).startswith("AAA · HOLD_MONITOR"))
        self.assertIn("Excluded", excluded.get_text(" "))
        self.assertEqual(report.select_one("details.inline-report summary").get_text(), "Full Report · AAA")
        self.assertIn("Evidence note.", report.p.get_text())
        self.assertIn("Keep this context.", report.p.get_text())
        self.assertFalse(report.select("a[href]"))

    def test_failed_reading_export_keeps_last_complete_homepage(self):
        self._snapshot("2026-11-19")
        self._publish("2026-11-19")
        index = export_reading_reports(self.root)
        old_home = index.read_bytes()
        snapshot = self._snapshot("2026-11-20")
        self._publish("2026-11-20")
        source = snapshot.detailed_dir / "AAA.md"
        original = source.read_bytes()
        source.unlink()
        with self.assertRaisesRegex(ValueError, "missing detailed report"):
            export_reading_reports(self.root)
        self.assertEqual(index.read_bytes(), old_home)
        self.assertFalse((index.parent / "history" / "2026-11-20").exists())
        source.write_bytes(original)
        export_reading_reports(self.root)
        self.assertIn("最近发布 · 2026-11-20", index.read_text())

    def test_failed_export_preserves_same_session_site_and_leaves_no_new_history(self):
        self._snapshot("2026-11-20")
        self._publish("2026-11-20")
        index = export_reading_reports(self.root)
        reports = index.parent

        def files_by_path():
            return {p.relative_to(reports): p.read_bytes() for p in reports.rglob("*") if p.is_file()}

        original = files_by_path()
        self._snapshot("2026-11-19")
        with patch("ai_value_scanner.reporting.reader._stage_index", side_effect=OSError("render failed")):
            with self.assertRaisesRegex(OSError, "render failed"):
                export_reading_reports(self.root, include_history=True)
        self.assertEqual(files_by_path(), original)

        replace = os.replace

        def fail_home_install(source, target):
            if target == index:
                self.assertIn('"previousDay":"2026-11-19"', self._research_data(index))
                raise OSError("index install failed")
            replace(source, target)

        with patch("ai_value_scanner.reporting.reader.os.replace", side_effect=fail_home_install):
            with self.assertRaisesRegex(OSError, "index install failed"):
                export_reading_reports(self.root, include_history=True)
        self.assertEqual(files_by_path(), original)
        self.assertFalse((reports / "history" / "2026-11-19").exists())
        self.assertFalse(list(reports.glob(".reading-backup-*")))

        export_reading_reports(self.root, include_history=True)
        self.assertIn('"previousDay":"2026-11-19"', self._research_data(index))
        self.assertIn("上期 2026-11-19", index.read_text())

    def test_malformed_prior_keeps_current_report_available(self):
        prior = self._snapshot("2026-11-19")
        manifest = json.loads(prior.run_manifest_json.read_text())
        self._snapshot("2026-11-20")
        self._publish("2026-11-20")
        for include_history, malformed in (
            (False, []),
            (True, {"input_provenance": ["sip_eod"]}),
            (True, {**manifest, "candidate_universe": {"exclusion_reason_counts": ["bad"]}}),
        ):
            with self.subTest(include_history=include_history, malformed=malformed):
                prior.run_manifest_json.write_text(json.dumps(malformed))
                with self.assertLogs("ai_value_scanner.reporting.reader", level="WARNING"):
                    index = export_reading_reports(self.root, include_history=include_history)
                self.assertIn("最近发布 · 2026-11-20", index.read_text())
                self.assertNotIn("history/2026-11-19/daily.html", index.read_text())
                self.assertIn('"previousDigest":null', self._research_data(index))

    def test_null_candidate_universe_exports_latest_and_history(self):
        prior = self._snapshot("2026-11-19")
        latest = self._snapshot("2026-11-20")
        published = self._publish("2026-11-20")
        for snapshot in (prior, latest):
            manifest = snapshot.run_manifest_json
            manifest.write_text(json.dumps({**json.loads(manifest.read_bytes()), "candidate_universe": None}))
            self.assertTrue(validate_snapshot(snapshot.root)["ok"])
        self._pin_manifest(published, latest.run_manifest_json)
        for include_history in (False, True):
            with self.subTest(include_history=include_history):
                index = export_reading_reports(self.root, include_history=include_history)
                self.assertIn("最近发布 · 2026-11-20", index.read_text())
                script = self._research_data(index)
                self.assertIn('"completeUniverse":false', script)
                self.assertIn('"prefilter":{"min_price":null,"min_dollar_volume":null}', script)
                if include_history:
                    self.assertIn("history/2026-11-19/daily.html", index.read_text())
                    historical = index.parent / "history/2026-11-19/review-data.js"
                    self.assertIn('"completeUniverse":false', historical.read_text())

    def _research_data(self, index):
        return (index.parent / "history/2026-11-20/review-data.js").read_text(encoding="utf-8")

    def test_issuer_change_does_not_display_the_previous_action(self):
        for cik, comparable in (("1", True), ("2", False), (None, False)):
            with self.subTest(cik=cik), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                prior = self._snapshot("2026-11-19", metrics={"cik": "0000000001"})
                previous = load_snapshot_decisions(prior.root)[0]
                current = self._snapshot(
                    "2026-11-20", metrics={**READY_METRICS, "cik": cik}, previous={"AAA": previous},
                    validate=True,
                )
                (decision,) = load_snapshot_decisions(current.root)
                self.assertNotEqual(previous.action_state, decision.action_state)
                self.assertEqual(decision.previous_action_state, previous.action_state)
                transitions = "降低关注 →"
                self.assertEqual(transitions in current.action_list_md.read_text(), comparable)
                self.assertEqual("Changed State" in current.action_list_md.read_text(), comparable)
                self._publish("2026-11-20")
                script = self._research_data(export_reading_reports(self.root)).strip()
                record = json.loads(script.removeprefix("window.receiveResearchDay(").removesuffix(");"))["records"][0]
                self.assertEqual(record["change"]["comparable"], comparable)
                self.assertEqual(transitions in record["judgment"], comparable)

    def test_same_date_non_sip_snapshot_is_not_current(self):
        self._snapshot("2026-11-23", mode="snapshot", feed="iex")
        self._publish("2026-11-23")
        result = self._status("2026-11-24T03:00:00")
        self.assertEqual(result["status"], "invalid")
        self.assertIn("SIP end-of-day provenance", result["error"])
        with self.assertRaisesRegex(ValueError, "SIP end-of-day provenance"):
            export_reading_reports(self.root)
        self.assertFalse((self.root / "reports" / "index.html").exists())


if __name__ == "__main__":
    unittest.main()
