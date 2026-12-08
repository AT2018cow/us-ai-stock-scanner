import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ai_value_scanner.config import load_config
from ai_value_scanner.market_calendar import is_session_day
from ai_value_scanner.reporting.session import read_session_report, write_session_report
from ai_value_scanner.reporting.session_review import load_session_review
from ai_value_scanner.reporting.review_brief import judgment
from ai_value_scanner.research.session_baseline import (
    DATASET_CLOCK, FROZEN_DATASET_SCOPES, RECONSTRUCTED_CLOCK, RECONSTRUCTED_SCOPE, session_config_sha256,
)
from ai_value_scanner.research.session_economics import freeze_session_portfolios, settle_session_portfolios
from ai_value_scanner.session_selection import build_session_selection

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "configs/config.production.json"


def write_inputs(folder: Path) -> tuple[Path, Path]:
    start = datetime(2027, 2, 2, 2, tzinfo=timezone.utc)
    session_day = "2027-02-02"
    before = "2027-02-01T22:00:00+00:00"

    def stamp(seconds):
        return (start + timedelta(seconds=seconds)).isoformat()

    market = {
        "schema_version": 1, "checked_at_utc": stamp(1800),
        "history": {"feed": "sip", "start": stamp(0), "end": stamp(600)},
        "quotes": {}, "trades": {},
    }
    dates = [date(2027, 2, 1) - timedelta(days=i) for i in reversed(range(420))]
    days = [day for day in dates if is_session_day(day)]
    history = {"source": "fixture SIP RTH", "available_at_utc": before, "feed": "sip",
               "splits": [], "bars": []}
    for index, day in enumerate(days):
        price = 85 + 15 * index / (len(days) - 1)
        history["bars"].append({"t": day.isoformat(), "o": price, "c": price,
                                "h": price + 1, "l": price - 1, "v": 1_000_000})
    data = {
        "schema_version": 1, "universe": {"source": "fixture security master", "available_at_utc": before,
                                        "symbols": {}},
        "price_basis": {"trade_date": session_day, "symbols": {}},
        "daily_history": {}, "filings": {},
        "volume_history": {
            "source": "fixture SIP phase volume", "available_at_utc": before, "feed": "sip",
            "phase": "overnight", "clock_et": "21:10:00", "symbols": {},
        },
        "official_baseline": {"source": "fixture official manifest", "available_at_utc": before,
                              "trade_date": "2027-02-01", "daily_symbols": [], "universe": {"OLD": "345"}},
    }
    financial = {
        "revenue": 4e9, "net_income": 1e9, "adjusted_net_income": 1e9,
        "ebit": 1.2e9, "adjusted_ebit": 1.2e9, "free_cash_flow": 1e9,
        "shares_outstanding": 100e6, "shares_asof_end": "2026-12-31",
        "total_debt": 0, "cash_and_equivalents": 1e9, "ocf_to_net_income": 1.2,
        "accrual_ratio": -0.01, "revenue_yoy": 0.20, "adjusted_net_income_yoy": 0.2,
        "operating_cash_flow_yoy": 0.20, "net_debt_to_ebitda": 0, "interest_coverage": 10,
        "current_ratio": 2, "shares_yoy": 0, "receivables_growth_gap": 0, "inventory_growth_gap": 0,
        "shares_stale": False, "fundamental_facts_cover_latest_periodic": True,
        "fundamental_operating_entity_verified": True, "fundamental_currency_supported": True,
        "sic": "1234",
    }
    for symbol, cik, rise in (("QQQ", None, 0.1), ("LEAD", "123", 2.3), ("LATE", "234", 2.4), ("OLD", "345", 0.1)):
        market["quotes"][symbol] = [
            {"t": stamp(t), "bp": price - 0.01, "ap": price + 0.01, "bs": 100, "as": 100}
            for t, price in ((2, 100), (291, 100 + rise), (591, 100 + rise))
        ]
        market["trades"][symbol] = [
            {"t": stamp(t), "x": "X", "z": "C", "i": t, "p": 100, "s": 500} for t in (120, 420)
        ]
        data["price_basis"]["symbols"][symbol] = {
            "source": "fixture verified split basis", "verified_at_utc": before, "reference_close": 100,
        }
        data["daily_history"][symbol] = history
        data["volume_history"]["symbols"][symbol] = {day.isoformat(): 25000 for day in days[-20:]}
        if cik:
            data["universe"]["symbols"][symbol] = {
                "security_type": "common_stock", "security_id": f"issuer-share-class:{symbol}", "cik": cik,
            }
            data["filings"][symbol] = {
                "source": "fixture SEC", "cik": cik, "accession": f"fixture-{symbol}",
                "filing_date": "2027-01-20", "available_at_utc": stamp(1501) if symbol == "LATE" else before,
                "metrics": financial,
            }
    files = folder / "market.json", folder / "cross_section.json"
    for file, payload in zip(files, (market, data)):
        file.write_text(json.dumps(payload), encoding="utf-8")
    return files


class SessionSelectionTests(unittest.TestCase):
    def test_daily_dataset_report_preserves_scope_regime_and_does_not_estimate_discovery(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            market, inputs = write_inputs(folder)
            header, dataset = [json.loads(path.read_bytes()) for path in (market, inputs)]
            header["history"]["scope_plan_sha256"] = "1" * 64
            market.write_text(json.dumps(header))
            evidence = {
                "clock": DATASET_CLOCK, "first_readable_at_utc": None, "signal_date": "2027-02-01",
                "modeled_available_at_utc": "2027-02-01T21:20:00+00:00",
                "manifest_sha256": "2" * 64, "dataset_sha256": "3" * 64, "metadata_sha256": "4" * 64,
                "config_sha256": "5" * 64, "watchlist_kind": "pit_watchlist", "baseline_regime": "up",
            }
            scope = FROZEN_DATASET_SCOPES["pit_watchlist"]
            dataset.update(mode=scope, scope_plan_sha256="1" * 64)
            baseline = dataset["official_baseline"]
            config = load_config(str(CONFIG))
            effective = session_config_sha256(config)
            baseline.update(available_at_utc=evidence["modeled_available_at_utc"], daily_symbols=["OLD"],
                            manifest_sha256=evidence["manifest_sha256"], baseline_evidence=evidence,
                            effective_config_sha256=effective)
            inputs.write_text(json.dumps(dataset))
            with self.assertRaisesRegex(ValueError, "cannot contain outside-pool"):
                build_session_selection(market, inputs, config, delay_seconds=900)
            baseline["universe"] = {s: rec["cik"] for s, rec in dataset["universe"]["symbols"].items()}
            inputs.write_text(json.dumps(dataset))
            selection = build_session_selection(market, inputs, config, delay_seconds=900)
            with self.assertRaisesRegex(ValueError, "config differs"):
                write_session_report(folder / "reports", selection, config_sha256="6" * 64)
            path = write_session_report(folder / "reports", selection, config_sha256=effective)
            self.assertIn("只比较原池重排，不评估池外增量", read_session_report(path).decode())
            manifest = json.loads((path / "run_manifest.json").read_bytes())
            projected, _ = load_session_review(folder / "reports", path, manifest)
            self.assertEqual(projected["baselineKind"], "frozen_daily")
            self.assertEqual(set(projected["comparisons"]), {"A", "B"})
            with self.assertRaisesRegex(ValueError, "do not measure outside-pool"):
                freeze_session_portfolios([path], smoke=True, discovery_scope="official_pool")
            cohort_raw = freeze_session_portfolios([path], smoke=True)
            cohort = json.loads(cohort_raw)
            case, = cohort["cases"]
            self.assertEqual(set(case["groups"]), {"A", "B"})
            self.assertEqual(case["baseline_regime"], "up")
            execution = json.dumps({"protocol": cohort["protocol"], "cases": {},
                                    "cohort_sha256": hashlib.sha256(cohort_raw).hexdigest()}).encode()
            pairs = settle_session_portfolios(cohort_raw, execution)["pairs"]
            self.assertEqual({row["pair"] for row in pairs}, {"B-A", "B-QQQ"})
            self.assertEqual({row["baseline_regime"] for row in pairs}, {"up"})

    def test_reconstructed_baseline_remains_separate_through_report_and_frozen_cohort(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            market, inputs = write_inputs(folder)
            header, dataset = [json.loads(path.read_bytes()) for path in (market, inputs)]
            scope = "1" * 64
            header["history"]["scope_plan_sha256"] = scope
            market.write_text(json.dumps(header))
            evidence = {
                "clock": RECONSTRUCTED_CLOCK, "first_readable_at_utc": None,
                "generated_at_utc": dataset["official_baseline"]["available_at_utc"],
                "manifest_sha256": "2" * 64, "decisions_sha256": "3" * 64, "ticker_map_sha256": "4" * 64,
            }
            dataset.update(mode=RECONSTRUCTED_SCOPE, scope_plan_sha256=scope)
            dataset["official_baseline"].update(daily_symbols=["OLD"], manifest_sha256="2" * 64,
                                                baseline_evidence=evidence)
            inputs.write_text(json.dumps(dataset))
            config = load_config(str(CONFIG))
            selection = build_session_selection(market, inputs, config, delay_seconds=900)
            path = write_session_report(folder / "reports", selection, config_sha256="5" * 64)
            self.assertIn("没有可核验的正式首次可读回执", read_session_report(path).decode())
            self.assertEqual(json.loads((path / "run_manifest.json").read_bytes())["baseline_evidence"], evidence)
            case, = json.loads(freeze_session_portfolios([path], smoke=True))["cases"]
            self.assertEqual(case["universe_mode"], RECONSTRUCTED_SCOPE)
            self.assertEqual(case["groups"]["A"], ["OLD"])
            self.assertEqual(case["baseline_evidence"], evidence)
            dataset["mode"] = "retrospective_curated_universe"
            inputs.write_text(json.dumps(dataset))
            with self.assertRaisesRegex(ValueError, "cannot be used in an ordinary snapshot"):
                build_session_selection(market, inputs, config, delay_seconds=900)
            dataset["mode"] = RECONSTRUCTED_SCOPE
            evidence["first_readable_at_utc"] = evidence["generated_at_utc"]
            inputs.write_text(json.dumps(dataset))
            with self.assertRaisesRegex(ValueError, "invalid reconstructed SIP"):
                build_session_selection(market, inputs, config, delay_seconds=900)

    def test_pool_external_name_is_scored_and_published_with_its_canonical_detail(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            market, data = write_inputs(folder)
            selected = build_session_selection(market, data, load_config(str(CONFIG)), delay_seconds=900)
            self.assertEqual(selected.origins["LEAD"], "outside_official_pool")
            self.assertEqual(selected.origins["OLD"], "official_pool")
            self.assertEqual(selected.coverage["LATE"], "financial_evidence_pending")
            self.assertIn("LEAD", [d.symbol for d in selected.shortlist])
            lead = next(d for d in selected.shortlist if d.symbol == "LEAD")
            self.assertEqual(lead.provenance["regular_history_through"], "2027-02-01")
            with patch("ai_value_scanner.reporting.review_brief.entry_explanation",
                       return_value=([{"key": "sma50_band", "observed": 1.09, "target": "0.98x-1.12x"}], [])):
                self.assertIn("时段中间价偏离", judgment(lead))
                official = replace(lead, provenance={"market_data_mode": "sip_eod"})
                self.assertIn("收盘价偏离", judgment(official))

            command = [sys.executable, "run_scan.py", "--config", str(CONFIG), "--market-session", "auto",
                       "--session-market-evidence", str(market), "--session-cross-section", str(data),
                       "--session-output-root", str(folder / "sessions")]
            path = Path(subprocess.check_output(command, cwd=ROOT, text=True).strip())
            html = (path / "daily.html").read_text(encoding="utf-8")
            self.assertIn('data-theme="dark"', html)
            self.assertIn("LEAD — Detailed Report", html)
            self.assertIn("financial_evidence_pending", html)
            self.assertIn("首见截止", html)
            lifecycle = json.loads((path / "trigger_history.json").read_bytes())
            self.assertEqual(lifecycle["tracked"]["LEAD"]["first"]["change"], "first_seen")
            controls = json.loads((path / "discovery_comparison.json").read_bytes())["outside_official_pool"]
            self.assertEqual(controls["groups"]["F"], ["LEAD"])
            self.assertIn("LATE", controls["groups"]["D"])
            self.assertEqual(controls["groups"]["E"], [])
            manifest = json.loads((path / "run_manifest.json").read_text())
            self.assertEqual(manifest["shortlist"], [d.symbol for d in selected.shortlist])
            self.assertEqual(Path(subprocess.check_output(command, cwd=ROOT, text=True).strip()), path)
            pointer = path.parents[2] / "latest_sip_overnight_900.json"
            self.assertEqual(json.loads(pointer.read_text())["snapshot"], str(path.relative_to(path.parents[2])))
            self.assertIn("LEAD — Detailed Report", (path / "detailed" / "LEAD.html").read_text())
            path.joinpath("daily.html").write_text("changed")
            with self.assertRaisesRegex(ValueError, "checksum"):
                read_session_report(path)
            self.assertFalse((folder / "decisions").exists())

    def test_unconfirmed_pool_external_lead_remains_a_separate_research_item(self):
        with tempfile.TemporaryDirectory() as temp:
            market, data = write_inputs(Path(temp))
            dataset = json.loads(data.read_text())
            dataset.pop("volume_history")
            data.write_text(json.dumps(dataset))
            selected = build_session_selection(market, data, load_config(str(CONFIG)), delay_seconds=900)
            self.assertIn("LEAD", [d.symbol for d in selected.decisions])
            self.assertNotIn("LEAD", [d.symbol for d in selected.shortlist])

    def test_partial_scope_is_not_reported_as_provider_missing_quotes(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            market, data = write_inputs(folder)
            frozen = json.loads(market.read_bytes())
            for field in ("trades", "quotes"):
                del frozen[field]["LATE"]
                frozen[field]["LEAD"] = []
            market.write_text(json.dumps(frozen))
            selected = build_session_selection(market, data, load_config(str(CONFIG)), delay_seconds=900)
            self.assertEqual(selected.coverage["LATE"], "not_in_session_scope")
            self.assertEqual(selected.coverage["LEAD"], "session_quote_unavailable")
            target = write_session_report(folder / "reports", selected, config_sha256="0" * 64)
            page = read_session_report(target).decode()
            self.assertIn("底单 3 只 · 本轮采集 2 只（不含 QQQ） · 同步可用报价 1 只", page)
            self.assertIn("本窗口已采集范围内无合格异动线索", page)

    def test_prior_close_requires_latest_completed_session_even_when_older_bars_exist(self):
        with tempfile.TemporaryDirectory() as temp:
            quotes, data = write_inputs(Path(temp))
            dataset = json.loads(data.read_text())
            assert dataset["daily_history"]["LEAD"]["bars"][-1]["t"] == "2027-02-01"
            dataset["daily_history"]["LEAD"]["bars"].pop()
            data.write_text(json.dumps(dataset))
            selected = build_session_selection(quotes, data, load_config(str(CONFIG)), delay_seconds=900)
            self.assertEqual(selected.coverage["LEAD"], "daily_history_unavailable")
            self.assertNotIn("LEAD", [item.symbol for item in selected.shortlist])
