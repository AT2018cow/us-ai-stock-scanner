"""Official publication readback, using only temporary snapshots."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import pandas as pd
from bs4 import BeautifulSoup

from ai_value_scanner.decision import build_stock_decisions
from ai_value_scanner.market_data import official_eod_window, sip_publication_window
from ai_value_scanner.reporting.publication import latest_list_status, write_publication_attempt
from ai_value_scanner.reporting.reader import _body, export_reading_reports
from ai_value_scanner.reporting.snapshot import load_snapshot_decisions, write_decision_snapshot
from ai_value_scanner.scanner import write_latest_decision_pointer
from ai_value_scanner.validation.decision_snapshot import validate_snapshot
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

    def _snapshot(self, day, *, mode="sip_eod", feed="sip", validate=False, metrics=None, previous=None):
        provenance = {"market_data_mode": mode, "market_data_feed": feed}
        decisions = build_stock_decisions(
            pd.DataFrame([{**(metrics or {}), "symbol": "AAA", "market_asof": day}]),
            decision_date=day, generated_at_utc=f"{day}T23:00:00+00:00",
            run_provenance=provenance, policy_version="v2", previous_by_symbol=previous,
        )
        return write_decision_snapshot(
            output_root=self.root, strategy_style="production", decisions=decisions,
            daily_attention=decisions, weekly_attention=decisions, decision_date=day,
            generated_at_utc=f"{day}T23:00:00+00:00", config_fingerprint="test",
            code_sha="fixture", input_provenance=provenance, policy_version="v2",
            layout_version="v2", validate_attention_cap=15 if validate else None,
        )

    def _publish(self, day):
        return write_latest_decision_pointer(self.root, decision_date=day, strategy_style="production")

    def _status(self, when):
        return latest_list_status(self.root, "production", clock(when))

    def test_calendar_window_uses_previous_session_during_market_and_holiday(self):
        self._snapshot("2026-11-25")
        self.scanner_clock.now.return_value = clock("2026-11-25T23:05:00")
        self._publish("2026-11-25")
        for when in ("2026-11-26T21:30:00", "2026-11-27T17:00:00"):
            with self.subTest(when=when):
                self.assertEqual(self._status(when)["status"], "current")
        self.assertEqual(self._status("2026-11-27T18:19:59")["status"], "awaiting_sip")
        self.assertEqual(self._status("2026-11-27T18:20:00")["status"], "overdue")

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
            if page in {"daily.html", "weekly.html"}:
                inline = report.select_one("details.inline-report")
                self.assertEqual(inline.summary.get_text(), "Full Report · AAA")
                self.assertIn("Detailed Report", inline.h1.get_text())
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
