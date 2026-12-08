import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from ai_value_scanner.config import load_config
from ai_value_scanner.decision.model import stock_decisions_from_jsonl
from ai_value_scanner.reporting.revisions import MEDIUM_FINANCIAL_RENDERER_REVISION
from ai_value_scanner.reporting.session import read_session_report, write_session_report
from ai_value_scanner.reporting.session_review import load_session_review
from ai_value_scanner.session_medium import SESSION_MEDIUM_REFERENCE
from ai_value_scanner.session_replay import _time
from ai_value_scanner.session_selection import build_session_selection
from test_session_downside import _frozen_downside
from test_session_selection import CONFIG


class SessionMediumReviewTests(unittest.TestCase):
    def test_frozen_peer_denominator_is_independent_from_the_narrow_quote_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            market, source = _frozen_downside(folder, drop_capture=("MISSING",))
            dataset = json.loads(source.read_bytes())
            securities = dataset["universe"]["symbols"]
            baseline = dataset["official_baseline"]
            baseline["manifest_sha256"] = "9" * 64
            baseline["universe"] = {s: i["cik"] for s, i in securities.items()}
            # The ticker now points at a different company. The original remains
            # in the denominator but the new ticker's bars are not its returns.
            baseline["universe"]["PEERC"] = "4321"
            dataset["medium_peer_reference"] = {"contract": SESSION_MEDIUM_REFERENCE,
                **{k: baseline[k] for k in ("trade_date", "available_at_utc", "manifest_sha256")},
                "records": {s: {"cik": cik, "sic": "1234"} for s, cik in baseline["universe"].items()}}
            dataset["medium_peer_daily_history"] = {"MISSING": {**dataset["daily_history"]["WEAK"],
                "security_id": securities["MISSING"]["security_id"]}}
            source.write_text(json.dumps(dataset))
            cfg = replace(load_config(str(CONFIG)), enable_medium_review=True)
            result = build_session_selection(market, source, cfg, delay_seconds=0, capture_clock=True)
            target, = [d for d in result.decisions if d.symbol == "WEAK"]
            row = target.medium_review["horizons"]["20"]
            self.assertEqual((row["eligible_peers"], row["effective_peers"], row["coverage"]), (7, 6, 6/7))
            self.assertEqual(result.review_status["medium_peers"], "ready")
            self.assertEqual(result.coverage["MISSING"], "not_in_session_scope")
            self.assertAlmostEqual(row["peer_minus_qqq"], 0)
            with patch("ai_value_scanner.reporting.session.datetime", wraps=datetime) as clock:
                clock.now.return_value = _time("2027-02-02T15:00:05Z")
                report = write_session_report(folder / "session-reports", result, config_sha256="a" * 64)
            self.assertIn("20–60 session context", read_session_report(report).decode())
            self.assertIn("6 / 7", (report / "detailed/WEAK.html").read_text())
            manifest = json.loads((report / "run_manifest.json").read_bytes())
            self.assertEqual(manifest["report_renderer_revision"], MEDIUM_FINANCIAL_RENDERER_REVISION)
            decisions_text = (report / "decisions.jsonl").read_text()
            with self.assertRaisesRegex(ValueError, "medium-term evidence identity"):
                stock_decisions_from_jsonl(decisions_text)
            with self.assertRaisesRegex(ValueError, "completed regular-session anchor"):
                stock_decisions_from_jsonl(decisions_text, session_completed_day="2027-02-02")
            parsed = stock_decisions_from_jsonl(decisions_text, session_completed_day="2027-02-01")
            self.assertEqual(next(d for d in parsed if d.symbol == "WEAK").medium_review["horizons"]["20"], row)
            review, details = load_session_review(folder / "session-reports", report, manifest)
            self.assertEqual(review["daily"], manifest["shortlist"])
            self.assertIn("6 / 7", details["detailed/WEAK.html"].decode())
            original = build_session_selection(market, source, replace(cfg, enable_medium_review=False),
                                               delay_seconds=0, capture_clock=True)
            self.assertEqual([d.symbol for d in result.shortlist], [d.symbol for d in original.shortlist])

            dataset["medium_peer_daily_history"]["MISSING"]["available_at_utc"] = "2027-02-02T19:00:00+00:00"
            source.write_text(json.dumps(dataset))
            result = build_session_selection(market, source, cfg, delay_seconds=0, capture_clock=True)
            row = next(d for d in result.decisions if d.symbol == "WEAK").medium_review["horizons"]["20"]
            self.assertEqual((row["eligible_peers"], row["effective_peers"]), (7, 5))

            dataset["medium_peer_reference"]["manifest_sha256"] = "8" * 64
            source.write_text(json.dumps(dataset))
            result = build_session_selection(market, source, cfg, delay_seconds=0, capture_clock=True)
            row = next(d for d in result.decisions if d.symbol == "WEAK").medium_review["horizons"]["20"]
            self.assertIsNone(row["peer_return"])
            self.assertEqual(result.review_status["medium_peers"], "unavailable")
