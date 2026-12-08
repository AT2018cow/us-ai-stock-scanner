import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from ai_value_scanner.config import load_config
from ai_value_scanner.reporting.session import read_session_report, write_session_report
from ai_value_scanner.research.session_downside import (
    SESSION_DOWNSIDE_STUDY, freeze_session_downside_study, settle_session_downside_study,
)
from ai_value_scanner.research.session_economics import SCENARIOS, capture_requirements
from ai_value_scanner.session_capture import SLICE_VERSION, assemble_market_slices
from ai_value_scanner.session_replay import _time
from ai_value_scanner.session_selection import build_session_selection
from ai_value_scanner.session_universe import UNIVERSE_VERSION, frozen_universe_bytes
from scripts.evaluate_session_research import _capture
from test_session_selection import CONFIG, write_inputs


def _write(path, value):
    raw = json.dumps(value).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _frozen_downside(folder, *, drop_capture=(), wrong_identity=False, no_peers=False, lose_benchmark_history=False,
                     all_below_price=False, topic_watchlist=False):
    _, inputs = write_inputs(folder)
    data = json.loads(inputs.read_bytes())
    data.pop("volume_history")
    names = {"WEAK": 94, "BADFUND": 95, "TREND": 96, "PEERA": 106, "PEERB": 107, "PEERC": 108,
             "NOSHARES": 110, "MISSING": None}
    rename = {"BADFUND": "BAD", "NOSHARES": "NOSH", "MISSING": "NOQ"} if topic_watchlist else {}
    names = {rename.get(symbol, symbol): price for symbol, price in names.items()}
    missing, bad, no_shares = (rename.get(symbol, symbol) for symbol in ("MISSING", "BADFUND", "NOSHARES"))
    prototype_history = data["daily_history"]["OLD"]
    prototype_filing = data["filings"]["OLD"]
    basis = data["price_basis"]["symbols"]["OLD"]
    data["universe"].update(contract=UNIVERSE_VERSION, symbols={})
    if topic_watchlist:
        data["universe"]["source_sha256"] = {"watchlist.csv": "7" * 64}
    data["mode"] = "frozen_listed_universe"
    data["daily_history"] = {} if lose_benchmark_history else {"QQQ": prototype_history}
    data["price_basis"]["symbols"] = {"QQQ": basis}
    data["filings"] = {}
    for index, symbol in enumerate(names, 10):
        cik = str(index)
        data["universe"]["symbols"][symbol] = {"security_id": f"issuer-share:{index}", "cik": cik,
                                               "security_type": "common_stock", "overnight_tradable": True}
        if topic_watchlist:
            data["universe"]["symbols"][symbol]["theme_memberships"] = [["core_ai", "AIQ,SMH,SOXX,XLK,SRC:MANUAL"]]
        if symbol == missing:
            continue
        data["daily_history"][symbol] = prototype_history
        data["price_basis"]["symbols"][symbol] = basis
        data["filings"][symbol] = {**prototype_filing, "cik": cik, "metrics": {
            **prototype_filing["metrics"],
            "sic": "1234" if not no_peers else str(index + 1100),
            "revenue_yoy": -0.05 if symbol in {"WEAK", bad} else 0.2,
            "operating_cash_flow_growth": -0.20 if symbol in {"WEAK", bad} else 0.2,
            "operating_cash_flow_growth_direction": "positive_base",
            "adjusted_net_income": 360e6 if symbol == "WEAK" else 1e9,
            "shares_outstanding": None if symbol == no_shares else 100e6,
        }}
    if all_below_price:
        names = dict.fromkeys(names, 3)
        data["price_basis"]["symbols"][missing] = basis
    universe_raw = frozen_universe_bytes(data["universe"])
    (folder / "universe.json").write_bytes(universe_raw)
    frozen_universe_sha = hashlib.sha256(universe_raw).hexdigest()
    ids = {s: item["security_id"] for s, item in data["universe"]["symbols"].items() if s not in drop_capture}
    if wrong_identity:
        ids["WEAK"] = "issuer-share:reused"
    start = _time("2027-02-02T14:30:00Z")
    parts = []
    for i in range(2):
        a = start + timedelta(minutes=5 * i)
        end = a + timedelta(minutes=5)
        stamp = end + timedelta(minutes=20)
        part = {"version": SLICE_VERSION, "feed": "sip", "phase": "regular", "trade_date": "2027-02-02",
                "start": a.isoformat(), "end": end.isoformat(), "universe_sha256": frozen_universe_sha,
                "requested_at_utc": stamp.isoformat(), "received_at_utc": stamp.isoformat(),
                "security_ids": ids, "quotes": {}, "trades": {}}
        for name in (*sorted(ids), "QQQ"):
            price = 100 if name == "QQQ" else names[name]
            part["quotes"][name] = ([{"t": (a + timedelta(seconds=offset)).isoformat(), "bp": price - .01,
                                      "ap": price + .01, "bs": 100, "as": 100} for offset in (1, 290)]
                                    if price else [])
            part["trades"][name] = ([{"t": (a + timedelta(seconds=10)).isoformat(), "i": i, "x": "Q", "z": "C",
                                      "p": price, "s": 1000}] if price else [])
        file = folder / f"market-part-{i}.json"
        _write(file, part)
        parts.append(file)
    archive = folder / "market.json"
    data["market_archive_sha256"] = _write(archive, assemble_market_slices(parts, indexed=True))
    data["universe_source_sha256"] = frozen_universe_sha
    _write(inputs, data)
    return archive, inputs


class SessionDownsideTests(unittest.TestCase):
    def evaluate(self, folder, **kwargs):
        inputs = _frozen_downside(folder, **kwargs)
        config = replace(load_config(str(CONFIG)), enable_short_research=True, use_adjusted_quality_metrics=True)
        selected = build_session_selection(*inputs, config, delay_seconds=0, capture_clock=True)
        return selected, inputs, config

    @staticmethod
    def report(folder, selection):
        with patch("ai_value_scanner.reporting.session.datetime", wraps=datetime) as clock:
            clock.now.return_value = _time("2027-02-02T15:00:05Z")
            return write_session_report(folder, selection, config_sha256="a" * 64)

    def test_complete_capture_keeps_missing_rows_and_uses_independent_short_groups(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            selection, inputs, config = self.evaluate(folder)
            short = selection.short_research
            self.assertEqual(short.status, "ready")
            self.assertTrue(selection.downside_scope["complete"])
            self.assertEqual((short.funnel["input_rows"], short.funnel["u0_rows"], short.funnel["u_rows"]), (8, 7, 6))
            weak, = short.selected
            self.assertEqual((weak.symbol, weak.industry_peer_count, weak.pe_peer_count), ("WEAK", 6, 6))
            self.assertEqual(weak.borrow.status, "UNKNOWN")
            missing = {r.symbol: r for r in short.records}["MISSING"]
            self.assertIn("PRICE_MISSING", missing.reason_codes)
            self.assertEqual(selection.coverage["NOSHARES"], "shares_unverified")
            without = build_session_selection(*inputs, replace(config, enable_short_research=False),
                                              delay_seconds=0, capture_clock=True)
            self.assertEqual((selection.decisions, selection.shortlist, selection.admission),
                             (without.decisions, without.shortlist, without.admission))
            report = self.report(folder / "published", selection)
            cohort_raw = (report / "session_downside_cohort.json").read_bytes()
            cohort = json.loads(cohort_raw)
            self.assertEqual(cohort["ranked"], {"S0": ["WEAK", "BADFUND", "TREND"], "S1": ["WEAK", "BADFUND"],
                                               "S2": ["WEAK"]})
            self.assertEqual(cohort["views"]["same_slot"]["slot_count"], 1)
            self.assertEqual(cohort["views"]["financial_matched"]["slot_count"], 2)
            self.assertEqual(cohort["views"]["fixed_5"]["slot_weight"], 0.2)
            manifest = json.loads((report / "run_manifest.json").read_bytes())
            self.assertEqual(manifest["files_sha256"]["session_downside_cohort.json"], hashlib.sha256(cohort_raw).hexdigest())
            self.assertIn("身份核验 8 只，同步可用报价 7 只", read_session_report(report).decode())

    def test_partial_coverage_wrong_identity_or_missing_comparables_are_unavailable(self):
        with TemporaryDirectory() as temp, self.assertRaisesRegex(ValueError, "captured market identity differs"):
            self.evaluate(Path(temp), wrong_identity=True)
        for options, reason in (({"drop_capture": ("MISSING",)}, "SESSION_PEER_CROSS_SECTION_INCOMPLETE"),
                                ({"no_peers": True}, "SESSION_SHORT_COMPARABLE_EVIDENCE_MISSING")):
            with self.subTest(options=options), TemporaryDirectory() as temp:
                selection, _paths, _config = self.evaluate(Path(temp), **options)
                self.assertEqual(selection.short_research.status, "unavailable")
                self.assertIn(reason, selection.short_research.reason_codes)
                if options.get("no_peers"):
                    self.assertTrue(selection.downside_scope["complete"])
                    self.assertEqual(selection.short_research.funnel["input_rows"], 8)

    def test_short_result_does_not_require_qqq_return_features(self):
        with TemporaryDirectory() as temp:
            selection, _, _ = self.evaluate(Path(temp), lose_benchmark_history=True)
            self.assertFalse(selection.decisions)
            self.assertEqual([row.symbol for row in selection.short_research.selected], ["WEAK"])

    def test_observed_empty_screen_freezes_cash_and_optional_freeze_failure_keeps_report(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            selection, _, _ = self.evaluate(folder, all_below_price=True)
            self.assertEqual(selection.short_research.status, "no_candidates")
            report = self.report(folder / "reports", selection)
            cohort = json.loads((report / "session_downside_cohort.json").read_bytes())
            self.assertEqual(cohort["views"]["fixed_5"]["members"], {"S0": [], "S1": [], "S2": []})
            self.assertEqual(cohort["views"]["fixed_5"]["slot_count"], 5)
            with patch("ai_value_scanner.reporting.session.freeze_session_downside_cohort", side_effect=ValueError):
                report = self.report(folder / "failure", selection)
            self.assertIn("SESSION_DOWNSIDE_RENDER_FAILED", (report / "short_research.json").read_text())
            self.assertFalse((report / "session_downside_cohort.json").exists())
            read_session_report(report)

    def test_price_scenario_uses_sell_bid_buy_ask_preserves_unknown_and_has_no_borrow_claim(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            selection, *_ = self.evaluate(folder)
            reports = folder / "reports"
            report = self.report(reports, selection)
            with self.assertRaisesRegex(ValueError, "requires its verified readback"):
                freeze_session_downside_study([report], smoke=True)
            raw = freeze_session_downside_study([report], smoke=True, recorded_report_root=reports)
            case, = json.loads(raw)["cases"]
            self.assertEqual(case["report_clock_mode"], "observed_readback")
            self.assertEqual(case["report_available_at"], "2027-02-02T15:00:05+00:00")
            terms = {}
            for scenario, model in SCENARIOS.items():
                entry, exit = capture_requirements(case, model)
                terms[scenario] = {
                    "WEAK": {"entry": {**entry.to_dict(), "complete": True, "quotes": [
                        {"t": entry.start.isoformat(), "bp": 100, "ap": 100.2, "bs": 4, "as": 9, "bx": "N", "ax": "Q"}]},
                             "exit": {**exit.to_dict(), "complete": True, "quotes": [
                                 {"t": exit.start.isoformat(), "bp": 94, "ap": 95, "bs": 7, "as": 8, "bx": "P", "ax": "Q"}]},
                             "corporate_action_status": "none_in_holding_window"},
                    "BADFUND": {"entry": {**entry.to_dict(), "complete": True, "quotes": []}},
                }
            evidence = {"protocol": SESSION_DOWNSIDE_STUDY, "cohort_sha256": hashlib.sha256(raw).hexdigest(),
                        "processed_at_utc": "2027-02-02T22:00:00Z", "cases": {case["case_id"]: terms}}
            output = settle_session_downside_study(raw, json.dumps(evidence).encode())
            self.assertIsNone(output["borrow_verified_returns"])
            candidate, = [r for r in output["ledger"] if r["scenario"] == "primary" and r["view"] == "fixed_5"
                          and r["group"] == "S2"]
            self.assertEqual((candidate["entry_venue"], candidate["exit_venue"], candidate["shares"]), ("N", "Q", 4))
            expected = 4 * (100 * .9998 - 95 * 1.0002)
            self.assertAlmostEqual(candidate["pnl"], expected)
            groups = {r["group"]: r for r in output["daily"] if r["scenario"] == "primary" and r["view"] == "fixed_5"}
            self.assertEqual(groups["S2"]["cash_slots"], 4)
            self.assertAlmostEqual(groups["S2"]["returns"]["trade_cost_only"], expected / 10000)
            self.assertAlmostEqual(groups["S2"]["returns"]["base_carry"], (expected - 4 * 100 * .9998 * .07 / 365) / 10000)
            self.assertIsNone(groups["S0"]["returns"]["trade_cost_only"])
            self.assertEqual(groups["S0"]["unknown"], 1)
            pairs = [p for p in output["pairs"] if p["pair"] == "S2-S0" and p["carry"] == "trade_cost_only"
                     and p["scenario"] == "primary"]
            self.assertEqual({p["view"]: p["paired_dates"] for p in pairs}, {"fixed_5": [], "same_slot": ["2027-02-02"]})
            with self.assertRaisesRegex(ValueError, "not bound"):
                settle_session_downside_study(raw + b" ", json.dumps(evidence).encode())
            sidecar = report / "session_downside_cohort.json"
            sidecar.write_bytes(sidecar.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "differs from its manifest"):
                freeze_session_downside_study([report], smoke=True, recorded_report_root=reports)

    def test_mature_all_cash_is_zero_but_unavailable_and_unmature_never_become_zero(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            empty = folder / "empty"
            empty.mkdir()
            selection, *_ = self.evaluate(empty, all_below_price=True)
            reports = folder / "reports"
            report = self.report(reports, selection)
            raw = freeze_session_downside_study([report], smoke=True, recorded_report_root=reports)
            client = Mock()
            with patch("scripts.evaluate_session_research.historical_events") as history:
                self.assertEqual(_capture(raw, client)["protocol"], SESSION_DOWNSIDE_STUDY)
            self.assertFalse(history.called)
            self.assertFalse(client._get.called)
            evidence = {"protocol": SESSION_DOWNSIDE_STUDY, "cohort_sha256": hashlib.sha256(raw).hexdigest(),
                        "processed_at_utc": "2027-02-02T16:30:00Z", "cases": {}}
            self.assertTrue(all(row["returns"]["base_carry"] is None for row in
                                settle_session_downside_study(raw, json.dumps(evidence).encode())["daily"]))
            evidence["processed_at_utc"] = "2027-02-02T22:00:00Z"
            views = {row["view"]: row for row in settle_session_downside_study(raw, json.dumps(evidence).encode())["daily"]}
            self.assertEqual(views["fixed_5"]["returns"]["base_carry"], 0)
            self.assertIsNone(views["same_slot"]["returns"]["base_carry"])
            partial = folder / "partial"
            partial.mkdir()
            selection, *_ = self.evaluate(partial, drop_capture=("MISSING",))
            failed_reports = folder / "failed_reports"
            report = self.report(failed_reports, selection)
            raw = freeze_session_downside_study([report], smoke=True, recorded_report_root=failed_reports)
            evidence["cohort_sha256"] = hashlib.sha256(raw).hexdigest()
            result = settle_session_downside_study(raw, json.dumps(evidence).encode())
            self.assertEqual(result["daily"], [])
            self.assertEqual(result["unavailable"][0]["reason_codes"], ["SESSION_PEER_CROSS_SECTION_INCOMPLETE"])
