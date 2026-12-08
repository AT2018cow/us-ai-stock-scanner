"""Short Research v1 scan-entry integration tests (mocked SIP/SEC, no network).

These tests exercise the real ``run_scan_with_status`` path with a frozen
complete cross-section standing in for the Alpaca/SEC adapter.  The mock only
replaces external data acquisition and deterministic ranking internals; the
short-research adapter, snapshot writer, report renderer, manifest, validator
and latest-pointer code are the production implementations.
"""

from __future__ import annotations

import csv
import hashlib
import json
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import date, datetime, timezone
from functools import lru_cache, partial
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from bs4 import BeautifulSoup

from ai_value_scanner import scanner as sc
from ai_value_scanner.decision.model import stock_decisions_from_jsonl
from ai_value_scanner.scanner import ScanConfig, run_scan_with_status
from ai_value_scanner.research.short_research_v1 import build_short_cross_section
from ai_value_scanner.reporting import short_research as archive, snapshot

DATE = "2025-01-31"
FIXED_NOW = datetime(2025, 2, 1, 2, 0, 0, tzinfo=timezone.utc)
DATASET = (
    Path("outputs/review_followup_20261106/datasets")
    / "sip_2021_2026_v1"
    / "dataset.csv"
)


class _FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return FIXED_NOW if tz is not None else FIXED_NOW.replace(tzinfo=None)


class _FakeAlpaca:
    feed = "sip"
    eod_session = date(2025, 1, 31)

    def get_daily_bars(self, symbols, start, chunk):
        return {
            symbol: [
                {
                    "t": DATE,
                    "o": 100.0,
                    "h": 100.0,
                    "l": 100.0,
                    "c": 100.0,
                    "v": 1.0,
                    "symbol": symbol,
                }
            ]
            for symbol in symbols
        }

    def get_corporate_action_splits(self, symbols, start, end, *, invalid_events=None):
        return {}

    def get_assets(self, status="active"):
        return []

    def get_snapshots(self, symbols, chunk):
        return {}


class _FakeSec:
    def ticker_map_snapshot(self):
        return {}


class _FakeMonitor:
    def to_dict(self):
        return {
            "services": {},
            "data_provenance": {},
            "had_rate_limit_or_network_issue": False,
            "stale_market_data_fallback_used": False,
        }


@lru_cache(maxsize=1)
def _load_frame() -> tuple[pd.DataFrame, dict[str, dict]]:
    frame = pd.read_csv(
        DATASET,
        dtype={"symbol": str, "cik": str, "sic": str},
        low_memory=False,
    )
    frame = frame.loc[frame["signal_date"] == DATE].copy().reset_index(drop=True)
    for column in ("ai_disclosure_group_hits", "ai_disclosure_keyword_hits"):
        frame[column] = 0.0
    features = {
        row["symbol"]: {
            "return_20d": row["return_20d"],
            "return_60d": row["return_60d"],
            "price_to_sma50": row["price_to_sma50"],
            "price_to_sma200": row["price_to_sma200"],
            "days_below_sma200": row["days_below_sma200"],
            "drawdown_from_52w_high": row["drawdown_from_52w_high"],
            "range_position_52w": row["range_position_52w"],
            "volatility_60d": row["volatility_60d"],
            "avg_dollar_volume_20d": row["avg_dollar_volume_20d"],
        }
        for _, row in frame.iterrows()
    }
    # The mocked price stage recreates these columns; drop them before merge.
    frame = frame.drop(
        columns=[
            "return_20d",
            "return_60d",
            "price_to_sma50",
            "price_to_sma200",
            "days_below_sma200",
            "drawdown_from_52w_high",
            "range_position_52w",
            "volatility_60d",
            "avg_dollar_volume_20d",
            "market_asof",
            "qqq_trailing_return_60d",
            "relative_strength_60d_qqq",
            "regime",
        ],
        errors="ignore",
    )
    return frame, features


def _fake_price_dimension(bars, features):
    symbol = bars[0].get("symbol") if bars else None
    return features.get(symbol, {})


def _fake_score_rank(frame, *args, **kwargs):
    out = frame.copy()
    out["composite_score"] = 0.5
    out["triage_label"] = "keep"
    out["research_priority"] = "research_now"
    out["research_score"] = 1.0
    out["research_tags"] = ""
    out["research_risks"] = ""
    out["research_summary"] = ""
    return out


def _fake_research_assessment(frame, *args, **kwargs):
    out = frame.copy()
    for column, value in (
        ("research_priority", "research_now"),
        ("research_score", 1.0),
        ("research_tags", ""),
        ("research_risks", ""),
        ("research_summary", ""),
    ):
        if column not in out.columns:
            out[column] = value
    return out


def _fake_filters(frame, steps, channel, config):
    return frame.copy(), [
        {
            "step": "base_hard",
            "before": len(frame),
            "remaining": len(frame),
            "removed": 0,
            "layer": "base_hard",
            "pass_rate": 1.0,
        }
    ]


def _fake_diag(diagnostics):
    count = diagnostics[0]["before"]
    return {
        "base_hard": {
            "before": count,
            "remaining": count,
            "removed": 0,
            "pass_rate": 1.0,
        }
    }


def _fake_first_fail(frame, steps):
    return pd.DataFrame(columns=["reason", "count", "pct"])


def _fake_concentration(frame):
    return {"top_reason": "none", "top_count": 0, "top_pct": 0.0}


def _fake_triage(frame, rules):
    out = frame.copy()
    if "triage_label" not in out.columns:
        out["triage_label"] = "keep"
    return out


def _run_scan(
    root: Path,
    *,
    enable_short: bool,
    max_symbols: int | None = None,
    short_failure: bool = False,
    snapshot_failure: bool = False,
    eod_available: bool = True,
    real_legacy_filters: bool = False,
    allow_existing: bool = False,
    review_watchlist: Path | None = None,
    enable_swing: bool = False,
    enable_medium: bool = False,
    policy_version: str = "v2",
    enable_v2_shadow: bool = False,
    frame_loader=_load_frame,
):
    frame, features = frame_loader()
    config = ScanConfig(
        output_dir=str(root / "outputs"),
        strategy_style="production",
        decision_policy_version=policy_version,
        report_layout_version="v2",
        enable_v2_shadow=enable_v2_shadow,
        enable_short_research=enable_short,
        official_market_mode="sip_eod",
        use_adjusted_quality_metrics=True,
        min_price=5.0,
        min_dollar_volume=2_000_000.0,
        watchlist_csv_path="unused.csv",
        review_watchlist_csv=str(review_watchlist) if review_watchlist is not None else None,
        enable_swing_review=enable_swing,
        enable_medium_review=enable_medium,
        alpaca_cache_enabled=False,
        max_symbols=max_symbols,
        benchmark_trend_filter_symbol="QQQ",
    )
    with ExitStack() as stack:
        def patch_scanner(name, value):
            stack.enter_context(patch.object(sc, name, value))

        patch_scanner(
            "load_runtime_settings",
            lambda cfg: (_FakeAlpaca(), _FakeSec(), _FakeMonitor()),
        )
        patch_scanner(
            "load_watchlist_scores",
            lambda cfg: pd.DataFrame({"symbol": frame["symbol"].tolist()}),
        )
        patch_scanner(
            "collect_candidates_with_universe_audit",
            lambda *args, **kwargs: (
                frame.copy(),
                [],
                {
                    "tradable_mapped_symbols": len(frame),
                    "post_sample_symbols": len(frame),
                },
            ),
        )
        patch_scanner(
            "collect_fundamentals",
            lambda frame, sec, cfg: pd.DataFrame(
                {"symbol": frame["symbol"].tolist()}
            ),
        )
        patch_scanner("price_dimension_from_bars", lambda price, bars: _fake_price_dimension(bars, features))
        patch_scanner("bars_market_asof", lambda bars: DATE)
        patch_scanner("bars_return_from_lookback", lambda bars, days: 0.05)
        patch_scanner("bars_close_from_lookback", lambda bars, days: 90.0)
        patch_scanner("bars_sma_from_lookback", lambda bars, days: 100.0)
        patch_scanner("apply_split_adjustment", lambda bars, events: bars)
        patch_scanner(
            "compute_cross_section_derived_features", lambda frame, **kwargs: {}
        )
        patch_scanner(
            "compute_peer_relative_valuation", lambda frame, **kwargs: {}
        )
        if not real_legacy_filters:
            patch_scanner("build_filter_steps", lambda *args, **kwargs: [])
            patch_scanner("apply_scored_or_hard_filters", _fake_filters)
        patch_scanner("summarize_first_fail_reasons", _fake_first_fail)
        patch_scanner("summarize_diagnostics_by_layer", _fake_diag)
        patch_scanner("first_fail_concentration", _fake_concentration)
        patch_scanner("score_and_rank", _fake_score_rank)
        patch_scanner("apply_research_assessment", _fake_research_assessment)
        patch_scanner("apply_low_value_research_gate", lambda frame, cfg: frame)
        patch_scanner("apply_group_caps", lambda frame, *args, **kwargs: frame)
        from ai_value_scanner.strategy import topics as topic_policy
        stack.enter_context(patch.object(topic_policy, "score_and_rank", _fake_score_rank))
        stack.enter_context(patch.object(topic_policy, "apply_research_assessment", _fake_research_assessment))
        stack.enter_context(patch.object(topic_policy, "apply_low_value_research_gate", lambda frame, cfg: frame))
        stack.enter_context(patch.object(topic_policy, "apply_group_caps", lambda frame, *args, **kwargs: frame))
        patch_scanner("apply_triage_labels", _fake_triage)
        patch_scanner("datetime", _FixedDateTime)
        if short_failure:
            patch_scanner(
                "build_short_cross_section",
                lambda *args, **kwargs: (_ for _ in ()).throw(
                    RuntimeError("simulated short module failure")
                ),
            )
        if snapshot_failure:
            patch_scanner(
                "write_decision_snapshot",
                lambda *args, **kwargs: (_ for _ in ()).throw(
                    OSError("disk full")
                ),
            )
        stack.enter_context(
            patch(
                "ai_value_scanner.market_data.official_eod_window",
                lambda now: (
                    (date(2025, 1, 31), "2025-01-31T21:00:00Z")
                    if eod_available
                    else (None, None)
                ),
            )
        )
        with redirect_stdout(StringIO()):
            return run_scan_with_status(
                config,
                decision_output_root=str(root / "decisions"),
                scan_config_path="mock.json",
                freshness_now_utc=FIXED_NOW,
                allow_existing_decision_snapshot=allow_existing,
            )


def _decision_core(path: Path):
    decisions = stock_decisions_from_jsonl(path.read_text(encoding="utf-8"))
    return [
        (
            decision.symbol,
            decision.quality.grade.value,
            decision.quality.score,
            decision.quality.confidence,
            decision.entry.state.value,
            decision.entry.score,
            decision.action_state.value,
            decision.priority,
            tuple(item.code for item in decision.rationale),
            tuple(decision.source_lists),
            decision.review_trigger,
        )
        for decision in decisions
    ]


def _long_body(report: str) -> str:
    start = report.index("## Priority Review")
    end = report.find('<a id="short-research"></a>')
    body = report[start:] if end < 0 else report[start:end]
    return body.rstrip()


def _legacy_files(root: Path) -> dict[str, Path]:
    outputs = root / "outputs"
    return {
        "ranked": next(outputs.glob("*_full_ranked.csv")),
        "industry_trend": next(outputs.glob("*_industry_trend.csv")),
        "momentum": next(outputs.glob("*_momentum.csv")),
        "research_pool": next(outputs.glob("*_research_pool.csv")),
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest(root: Path) -> dict:
    return json.loads((root / "run_manifest.json").read_text(encoding="utf-8"))


def _git_sha() -> str | None:
    import subprocess

    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return None


def build_scan_entry_evidence() -> dict:
    """Build compact V1-08/V1-09 evidence from the mocked scan entry."""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        off = _run_scan(base / "off", enable_short=False, real_legacy_filters=True)
        on = _run_scan(base / "on", enable_short=True, real_legacy_filters=True)
        truncation = _run_scan(
            base / "truncation", enable_short=True, max_symbols=100
        )
        short_failure = _run_scan(
            base / "short_failure", enable_short=True, short_failure=True
        )
        core_failure = _run_scan(
            base / "core_failure",
            enable_short=True,
            snapshot_failure=True,
            eod_available=False,
        )

        off_root = Path(off.decision_snapshot_root)
        on_root = Path(on.decision_snapshot_root)
        off_manifest = _manifest(off_root)
        on_manifest = _manifest(on_root)
        off_legacy = _legacy_files(base / "off")
        on_legacy = _legacy_files(base / "on")
        long_decisions_identical = (
            _decision_core(off_root / "decisions.jsonl")
            == _decision_core(on_root / "decisions.jsonl")
        )
        long_legacy_csv_identical = all(
            off_legacy[name].read_bytes() == on_legacy[name].read_bytes()
            for name in off_legacy
        )
        on_report = (on_root / "action_list.md").read_text(encoding="utf-8")
        trunc_root = Path(truncation.decision_snapshot_root)
        trunc_manifest = _manifest(trunc_root)
        short_failure_root = Path(short_failure.decision_snapshot_root)
        short_failure_manifest = _manifest(short_failure_root)
        core_failure_pointer = (
            base / "core_failure" / "decisions" / "latest_production.json"
        )
        legacy_rows = {}
        for name, path in on_legacy.items():
            with path.open(encoding="utf-8") as handle:
                legacy_rows[name] = sum(1 for _ in csv.DictReader(handle))
        return {
            "evidence_type": "mocked_scan_entry_frozen_input",
            "code_sha": _git_sha(),
            "dataset": "sip_2021_2026_v1",
            "signal_date": DATE,
            "market_data_feed": "sip",
            "qqq_below_sma200": "<strong>Topic Screens</strong> · Paused" in on_report,
            "legacy_csv_rows": legacy_rows,
            "off": {
                "decision_output_status": off.decision_output_status,
                "latest_pointer_status": off.latest_pointer_status,
                "short_status": off_manifest["short_research"]["status"],
                "short_files_present": (
                    (off_root / "short_research.json").exists()
                    or (off_root / "short_candidates.csv").exists()
                ),
                "daily_symbols": off_manifest["daily_symbols"],
                "weekly_symbols": off_manifest["weekly_symbols"],
                "legacy_csv_sha256": {
                    name: _sha256(path) for name, path in off_legacy.items()
                },
            },
            "on": {
                "decision_output_status": on.decision_output_status,
                "latest_pointer_status": on.latest_pointer_status,
                "short_status": on_manifest["short_research"]["status"],
                "short_selected_count": on_manifest["short_research"][
                    "selected_count"
                ],
                "short_files_present": (
                    (on_root / "short_research.json").is_file()
                    and (on_root / "short_candidates.csv").is_file()
                ),
                "short_report_section": "<strong>Downside Research</strong>" in on_report,
                "daily_symbols": on_manifest["daily_symbols"],
                "weekly_symbols": on_manifest["weekly_symbols"],
                "legacy_csv_sha256": {
                    name: _sha256(path) for name, path in on_legacy.items()
                },
            },
            "long_decisions_identical": long_decisions_identical,
            "long_daily_symbols_identical": (
                off_manifest["daily_symbols"] == on_manifest["daily_symbols"]
            ),
            "long_weekly_symbols_identical": (
                off_manifest["weekly_symbols"] == on_manifest["weekly_symbols"]
            ),
            "long_legacy_csv_identical": long_legacy_csv_identical,
            "truncation": {
                "decision_output_status": truncation.decision_output_status,
                "latest_pointer_status": truncation.latest_pointer_status,
                "short_status": trunc_manifest["short_research"]["status"],
                "reason_codes": trunc_manifest["short_research"]["reason_codes"],
                "csv_lines": (
                    (trunc_root / "short_candidates.csv")
                    .read_text(encoding="utf-8")
                    .count("\n")
                ),
                "long_snapshot_published": (
                    trunc_root / "decisions.jsonl"
                ).is_file(),
            },
            "short_failure": {
                "decision_output_status": short_failure.decision_output_status,
                "latest_pointer_status": short_failure.latest_pointer_status,
                "short_status": short_failure_manifest["short_research"][
                    "status"
                ],
                "reason_codes": short_failure_manifest["short_research"][
                    "reason_codes"
                ],
                "long_snapshot_published": (
                    short_failure_root / "decisions.jsonl"
                ).is_file(),
            },
            "core_failure": {
                "decision_output_status": core_failure.decision_output_status,
                "latest_pointer_status": core_failure.latest_pointer_status,
                "latest_pointer_exists": core_failure_pointer.exists(),
            },
            "test_command": (
                ".venv/bin/python -m unittest discover -s tests "
                "-p test_short_research_v1_scan.py"
            ),
        }


def _swing_integration_frame():
    features = dict(return_20d=.04, return_60d=.15, price_to_sma50=1.02, price_to_sma200=1.1,
                    days_below_sma200=0, drawdown_from_52w_high=.08, range_position_52w=.8,
                    volatility_60d=.23, avg_dollar_volume_20d=20_000_000)
    companies = [
        dict(symbol="TESTA", cik="101", sic="3571", name="Synthetic Research Candidate",
             price=106., dollar_volume=20_000_000., revenue=5e8, net_income=1e8, adjusted_net_income=1e8,
             free_cash_flow=8e7, operating_cash_flow=1.2e8, ebit=1.1e8, adjusted_ebit=1.1e8,
             adjusted_ebitda=1.3e8, cash_and_equivalents=1e8, total_debt=1e8, net_debt=0.,
             interest_expense=5e6, depreciation_and_amortization=2e7, current_assets=2e8,
             current_liabilities=1e8, receivables_current=4e7, inventory_current=1e7,
             revenue_yoy=.15, net_income_yoy=.15, adjusted_net_income_yoy=.15,
             ebit_yoy=.15, adjusted_ebit_yoy=.15, da_yoy=.1, operating_cash_flow_yoy=.15,
             shares_yoy=0., receivables_yoy=.1, inventory_yoy=.1, receivables_growth_gap=-.05,
             inventory_growth_gap=-.05, inventory_growth_gap_reported=-.05, inventory_growth_gap_inferred=None,
             nonrecurring_expense_addback=0., nonrecurring_gain_subtraction=0.,
             current_debt_ratio=.2, current_debt_ratio_reported=.2, current_debt_ratio_inferred=None,
             ai_disclosure_score=0., ai_disclosure_group_hits=0, ai_disclosure_keyword_hits=0,
             ai_backlog_signal=0.,
             interest_coverage=20., net_debt_to_ebitda=0.,
             current_ratio=2., ocf_to_net_income=1.2, accrual_ratio=-.04,
             fundamental_quality_score=.9, fundamental_data_asof="2025-01-15",
             fundamental_operating_entity_verified=True, shares_outstanding=10_000_000.,
             shares_asof_end="2024-12-31", shares_stale=False),
        dict(symbol="TESTB", cik="102", sic="3571", name="Synthetic Off-List Candidate",
             price=106., dollar_volume=20_000_000.),
    ]
    return pd.DataFrame(companies), {item["symbol"]: features for item in companies}


_run_swing_scan = partial(_run_scan, enable_short=False, frame_loader=_swing_integration_frame)


class ScanEntrySwingIntegrationTests(unittest.TestCase):
    def test_reader_failure_can_retry_with_the_same_published_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("ai_value_scanner.reporting.reader._body", side_effect=OSError("disk full")):
                with self.assertRaises(sc.OfficialPublicationError) as failed:
                    _run_swing_scan(root)
            self.assertEqual(failed.exception.reason_code, "reading_report_export_failed")
            pointer = root / "decisions" / "latest_production.json"
            before = pointer.read_bytes()
            self.assertFalse((root / "reports" / "index.html").exists())
            result = _run_swing_scan(root, allow_existing=True)
            self.assertEqual(result.decision_output_status, "reused")
            self.assertEqual(pointer.read_bytes(), before)
            self.assertTrue((root / "reports" / "index.html").is_file())

    def test_sip_scan_freezes_same_shape_as_offline_replay(self):
        from ai_value_scanner.decision.medium_term import build_medium_reviews, classifications_asof, market_profile
        from ai_value_scanner.reporting.publication import latest_list_status
        from ai_value_scanner.swing.events import timestamp
        from ai_value_scanner.swing.setups import evaluate_close, previous_session
        from ai_value_scanner.validation.decision_snapshot import validate_snapshot

        current = date.fromisoformat(DATE)
        days = [current]
        for _ in range(70):
            days.append(previous_session(days[-1]))
        bars = [
            {"t": day.isoformat(), "o": 103, "h": 105, "l": 100, "c": 103, "v": 100}
            for day in reversed(days[1:])
        ]
        bars.append({"t": DATE, "o": 106, "h": 108, "l": 104, "c": 106, "v": 150})
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            _FakeAlpaca, "get_daily_bars",
            lambda self, symbols, start, chunk: {symbol: [{**bar, "symbol": symbol} for bar in bars] for symbol in symbols},
        ):
            baseline = _run_swing_scan(Path(tmp) / "baseline")
            result = _run_swing_scan(Path(tmp) / "swing", enable_swing=True, enable_medium=True)
            root = Path(result.decision_snapshot_root)
            self.assertEqual(result.decision_output_status, "written")
            reader = Path(tmp) / "swing" / "reports"
            self.assertIn(DATE, (reader / "index.html").read_text())
            html = (reader / "history" / DATE / "daily.html").read_text()
            self.assertIn("20–60 session context", html)
            reading_page = BeautifulSoup(html, "html.parser")
            detail = reading_page.select_one("details.inline-report")
            self.assertEqual(detail.summary.get_text(), "Full Report · TESTA")
            self.assertIn("20–60 session context", detail.get_text(" "))
            self.assertTrue((reader / "history" / DATE / "detailed" / "TESTA.html").is_file())
            report = (root / "action_list.md").read_text(encoding="utf-8")
            self.assertIn("Breakout** · Confirmed", report)
            self.assertIn("20–60 session context", report)
            publication = latest_list_status(root.parents[1], "production", FIXED_NOW)
            self.assertEqual(publication["status"], "current", publication)
            self.assertEqual(publication["published_session"], DATE)
            self.assertEqual(publication["publication"]["decisions_sha256"], _sha256(root / "decisions.jsonl"))
            from ai_value_scanner.reporting.revisions import MEDIUM_FINANCIAL_RENDERER_REVISION, REPORT_RENDERER_REVISION
            from ai_value_scanner.reporting.decision import render_detailed_report
            self.assertEqual(_manifest(root)["report_renderer_revision"], MEDIUM_FINANCIAL_RENDERER_REVISION)
            self.assertEqual(_manifest(Path(baseline.decision_snapshot_root))["report_renderer_revision"], REPORT_RENDERER_REVISION)
            for key in ("daily_symbols", "weekly_symbols", "counts"):
                self.assertEqual(_manifest(root)[key], _manifest(Path(baseline.decision_snapshot_root))[key])
            self.assertEqual(_manifest(root)["daily_symbols"], ["TESTA"])
            for archive, enabled in ((root, False), (Path(baseline.decision_snapshot_root), True)):
                self.assertEqual(sc._evaluate_existing_snapshot_reuse(
                    archive, decision_date=DATE, strategy_style="production", policy_version="v2",
                    layout_version="v2", market_mode="sip_eod", swing_review_enabled=enabled,
                )[0], "reused_version_mismatch")
            decisions = snapshot.load_snapshot_decisions(root)
            cutoff = timestamp(_manifest(root)["generated_at_utc"])
            frozen_classifications = [
                {"cik": item.provenance.get("cik"), "sic": item.provenance.get("sic"),
                 "known_at_utc": cutoff.isoformat()} for item in decisions
            ]
            profile = market_profile(bars, current)
            expected = build_medium_reviews(
                decisions, {item.symbol:profile for item in decisions}, profile,
                classifications_asof(frozen_classifications, cutoff),
                session=DATE, classification_asof=cutoff.isoformat(),
                classification_source="sec_sic_as_observed_in_scan",
            )
            for decision in decisions:
                inline = decision.swing_review
                self.assertEqual(inline["patterns"], evaluate_close(bars, current)["patterns"])
                self.assertEqual(inline["calendar"]["status"], "unknown")
                self.assertEqual(decision.medium_review, expected[decision.symbol])
                self.assertIn("20–60 session context", render_detailed_report(
                    decision, layout_version="v2", renderer_revision=MEDIUM_FINANCIAL_RENDERER_REVISION))
                self.assertNotIn("20–60 session context", render_detailed_report(
                    decision, layout_version="v2", renderer_revision=REPORT_RENDERER_REVISION))
            self.assertTrue(validate_snapshot(root)["ok"])

    def test_watchlist_errors_do_not_block_sip_publication(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "missing.csv"
            invalid = root / "invalid.csv"
            invalid.write_text("symbol,cik,added_at_utc,reason\nAAPL,320193,2025-01-01T20:00:00,review\n")
            for path, reason in ((missing, "watchlist_unreadable"), (invalid, "watchlist_invalid")):
                with self.subTest(reason=reason):
                    result = _run_swing_scan(root / reason, review_watchlist=path)
                    self.assertEqual(result.decision_output_status, "written")
                    archive_root = Path(result.decision_snapshot_root)
                    self.assertEqual(_manifest(archive_root)["input_provenance"]["review_watchlist_error"], reason)
                    self.assertIn(f"Unavailable · `{reason}`", (archive_root / "action_list.md").read_text())

    def test_scan_freezes_followed_off_list_report_and_reuses_it_without_csv(self) -> None:
        from ai_value_scanner.validation.decision_snapshot import validate_snapshot

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            baseline = _run_swing_scan(root / "baseline")
            baseline_root = Path(baseline.decision_snapshot_root)
            off_list = next(
                decision for decision in snapshot.load_snapshot_decisions(baseline_root)
                if decision.provenance.get("cik") and not (baseline_root / "detailed" / f"{decision.symbol}.md").is_file()
            )
            csv_path = root / "review.csv"
            csv_path.write_text(
                "symbol,cik,added_at_utc,reason\n"
                f"{off_list.symbol},{off_list.provenance['cik']},2025-01-01T20:00:00Z,Follow cash flow\n"
                "ZZZNOASSET,123,2025-01-01T20:00:00Z,Keep an eye on listing\n",
                encoding="utf-8",
            )
            status = _run_swing_scan(root / "followed", review_watchlist=csv_path)
            archive_root = Path(status.decision_snapshot_root)
            frozen = _manifest(archive_root)
            for key in ("daily_symbols", "weekly_symbols", "counts"):
                self.assertEqual(frozen[key], _manifest(baseline_root)[key])
            self.assertEqual(frozen["input_provenance"]["review_watchlist_sha256"], _sha256(csv_path))
            rows = {row["symbol"]: row for row in frozen["followed_stocks"]}
            self.assertTrue(rows[off_list.symbol]["detail"])
            self.assertFalse(rows[off_list.symbol]["in_daily"])
            self.assertEqual(rows["ZZZNOASSET"]["status"], "missing_from_scan")
            for name in ("action_list.md", "weekly_review.md"):
                contents = (archive_root / name).read_text(encoding="utf-8")
                self.assertIn(f"[{off_list.symbol}](./detailed/{off_list.symbol}.md)", contents)
                self.assertIn("Follow cash flow", contents)
            detail = archive_root / "detailed" / f"{off_list.symbol}.md"
            self.assertIn("Ready age", detail.read_text(encoding="utf-8"))
            initial = {path: _sha256(path) for path in archive_root.rglob("*") if path.is_file()}
            csv_path.unlink()
            retry = _run_swing_scan(root / "followed", review_watchlist=csv_path, allow_existing=True)
            self.assertEqual(retry.decision_output_status, "reused")
            self.assertEqual({path: _sha256(path) for path in initial}, initial)
            manifest_path = archive_root / "run_manifest.json"
            manifest_bytes = manifest_path.read_bytes()
            rows[off_list.symbol]["changes"] = ["left_daily_hard_damage", "grace_retained"]
            manifest_path.write_text(json.dumps(frozen))
            invalid = validate_snapshot(archive_root)
            self.assertTrue(any("followed-stock outcome conflicts" in error for error in invalid["errors"]))
            manifest_path.write_bytes(manifest_bytes)
            detail.unlink()
            validation = validate_snapshot(archive_root)
            self.assertFalse(validation["ok"])
            self.assertTrue(any(f"missing detailed report for {off_list.symbol}" in error for error in validation["errors"]))

class ScanEntryShortResearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not DATASET.is_file():
            raise unittest.SkipTest("frozen scan-entry dataset is not available")

    def test_off_on_same_frozen_input_preserves_long_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            off = _run_scan(root / "off", enable_short=False)
            on = _run_scan(root / "on", enable_short=True)

            self.assertEqual(off.decision_output_status, "written")
            self.assertEqual(on.decision_output_status, "written")
            off_root = Path(off.decision_snapshot_root)
            on_root = Path(on.decision_snapshot_root)

            self.assertEqual(
                _decision_core(off_root / "decisions.jsonl"),
                _decision_core(on_root / "decisions.jsonl"),
            )
            off_manifest = json.loads(
                (off_root / "run_manifest.json").read_text(encoding="utf-8")
            )
            on_manifest = json.loads(
                (on_root / "run_manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                off_manifest["daily_symbols"], on_manifest["daily_symbols"]
            )
            self.assertEqual(
                off_manifest["weekly_symbols"], on_manifest["weekly_symbols"]
            )
            self.assertEqual(
                _long_body((off_root / "action_list.md").read_text(encoding="utf-8")),
                _long_body((on_root / "action_list.md").read_text(encoding="utf-8")),
            )
            self.assertEqual(
                _long_body((off_root / "weekly_review.md").read_text(encoding="utf-8")),
                _long_body((on_root / "weekly_review.md").read_text(encoding="utf-8")),
            )

            off_legacy = _legacy_files(root / "off")
            on_legacy = _legacy_files(root / "on")
            for name in off_legacy:
                self.assertEqual(
                    off_legacy[name].read_bytes(),
                    on_legacy[name].read_bytes(),
                    name,
                )

            self.assertFalse((off_root / "short_research.json").exists())
            self.assertFalse((off_root / "short_candidates.csv").exists())
            self.assertEqual(
                off_manifest["short_research"]["status"], "disabled"
            )
            self.assertTrue((on_root / "short_research.json").is_file())
            self.assertTrue((on_root / "short_candidates.csv").is_file())
            self.assertEqual(on_manifest["short_research"]["status"], "ready")
            self.assertGreater(on_manifest["short_research"]["selected_count"], 0)
            on_report = (on_root / "action_list.md").read_text(encoding="utf-8")
            self.assertIn("<strong>Downside Research</strong> · 1 candidate", on_report)
            self.assertIn("<strong>Topic Screens</strong> · Paused", on_report)
            self.assertIn("short_candidates.csv", on_report)
            reading_day = root / "on" / "reports" / "history" / DATE
            reading_page = BeautifulSoup((reading_day / "daily.html").read_text(), "html.parser")
            self.assertFalse(reading_page.select('a[href$="short_candidates.csv"]'))
            attachment = reading_page.select_one("details.inline-csv pre")
            self.assertEqual(attachment.get_text(), (on_root / "short_candidates.csv").read_bytes().decode("utf-8"))
            self.assertEqual((reading_day / "short_candidates.csv").read_bytes(),
                             (on_root / "short_candidates.csv").read_bytes())

            off_pointer = json.loads(
                (root / "off" / "decisions" / "latest_production.json").read_text(
                    encoding="utf-8"
                )
            )
            on_pointer = json.loads(
                (root / "on" / "decisions" / "latest_production.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertNotEqual(off_pointer.pop("manifest_sha256"), on_pointer.pop("manifest_sha256"))
            self.assertEqual(off_pointer.pop("decisions_sha256"), _sha256(off_root / "decisions.jsonl"))
            self.assertEqual(on_pointer.pop("decisions_sha256"), _sha256(on_root / "decisions.jsonl"))
            self.assertIsNotNone(off_pointer.pop("first_readable_at_utc"))
            self.assertIsNotNone(on_pointer.pop("first_readable_at_utc"))
            self.assertEqual(off_pointer, on_pointer)

    def test_report_revision_preserves_frozen_decisions_and_exports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(snapshot, "REPORT_RENDERER_REVISION", "mvp_report_renderer_2026-11-22b"):
                old = _run_scan(root / "old", enable_short=True, real_legacy_filters=True)
            new = _run_scan(root / "new", enable_short=True, real_legacy_filters=True)
            old_root = Path(old.decision_snapshot_root)
            new_root = Path(new.decision_snapshot_root)
            self.assertEqual(
                _decision_core(old_root / "decisions.jsonl"), _decision_core(new_root / "decisions.jsonl")
            )
            for key in ("daily_symbols", "weekly_symbols", "counts"):
                self.assertEqual(_manifest(old_root)[key], _manifest(new_root)[key])
            for name in ("short_research.json", "short_candidates.csv"):
                self.assertEqual((old_root / name).read_bytes(), (new_root / name).read_bytes())
            for name, path in _legacy_files(root / "old").items():
                self.assertEqual(path.read_bytes(), _legacy_files(root / "new")[name].read_bytes())

    def test_sample_truncation_marks_short_unavailable_but_publishes_long(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            status = _run_scan(
                Path(td),
                enable_short=True,
                max_symbols=100,
            )
            self.assertEqual(status.decision_output_status, "written")
            self.assertFalse((Path(td) / "reports").exists())
            root = Path(status.decision_snapshot_root)
            manifest = json.loads(
                (root / "run_manifest.json").read_text(encoding="utf-8")
            )
            short = manifest["short_research"]
            self.assertEqual(short["status"], "unavailable")
            self.assertIn(
                "UNIVERSE_TRUNCATED_MAX_SYMBOLS", short["reason_codes"]
            )
            self.assertTrue((root / "short_candidates.csv").is_file())
            self.assertEqual(
                (root / "short_candidates.csv").read_text(encoding="utf-8").count("\n"),
                1,
            )
            self.assertIn(
                "Unavailable reasons", (root / "action_list.md").read_text(encoding="utf-8")
            )
            self.assertTrue((root / "decisions.jsonl").is_file())

    def test_short_module_failure_is_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            status = _run_scan(
                Path(td),
                enable_short=True,
                short_failure=True,
            )
            self.assertEqual(status.decision_output_status, "written")
            self.assertEqual(status.latest_pointer_status, "written")
            root = Path(status.decision_snapshot_root)
            manifest = json.loads(
                (root / "run_manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                manifest["short_research"]["status"], "unavailable"
            )
            self.assertIn(
                "SHORT_RESEARCH_CALCULATION_FAILED",
                manifest["short_research"]["reason_codes"],
            )
            self.assertTrue((root / "decisions.jsonl").is_file())

    def test_core_snapshot_failure_does_not_advance_latest_pointer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            status = _run_scan(
                root,
                enable_short=True,
                snapshot_failure=True,
                eod_available=False,
            )
            self.assertEqual(status.decision_output_status, "failed")
            self.assertEqual(status.latest_pointer_status, "not_attempted")
            self.assertFalse(
                (root / "decisions" / "latest_production.json").exists()
            )
            self.assertIn(
                "decision output failed",
                (root / "outputs").glob("*_report.md").__next__().read_text(
                    encoding="utf-8"
                ),
            )


    def test_benchmark_gate_with_real_filters_and_offline_short_parity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            status = _run_scan(root, enable_short=True, real_legacy_filters=True)
            for name, path in _legacy_files(root).items():
                if name != "research_pool":
                    with path.open(encoding="utf-8") as handle:
                        self.assertEqual(list(csv.DictReader(handle)), [], name)
            manifest = _manifest(Path(status.decision_snapshot_root))
            self.assertTrue(manifest["daily_symbols"])
            link = manifest["input_provenance"]["offline_review_link"]
            archive_root = Path(status.decision_snapshot_root)
            self.assertIn(link + "&mode=discovery", (archive_root / "action_list.md").read_text())
            self.assertTrue((archive_root / link.split("?")[0]).is_file())
            self.assertEqual(manifest["input_provenance"]["decision_attention_cap"], 15)
            archive = json.loads(
                (Path(status.decision_snapshot_root) / "short_research.json").read_text()
            )
            frozen = pd.read_csv(DATASET, dtype={"cik": str, "sic": str}, low_memory=False)
            offline = build_short_cross_section(frozen.loc[frozen["signal_date"].eq(DATE)])
            self.assertGreater(offline.selected_count, 0)
            self.assertEqual(
                [row["symbol"] for row in archive["selected"]],
                [row.symbol for row in offline.selected],
            )

    def test_shadow_does_not_link_to_the_production_review_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            status = _run_scan(Path(tmp), enable_short=False, policy_version="v1", enable_v2_shadow=True)
            self.assertEqual(status.shadow_status, "written")
            official = Path(status.decision_snapshot_root)
            shadow = official.with_name("production_shadow_v2")
            self.assertEqual(_manifest(official)["decision_policy_version"], "v1")
            self.assertEqual(_manifest(shadow)["decision_policy_version"], "v2")
            self.assertIn("offline_review_link", _manifest(official)["input_provenance"])
            self.assertNotIn("offline_review_link", _manifest(shadow)["input_provenance"])
            for name in ("action_list.md", "weekly_review.md"):
                self.assertIn("review.html?day=", (official / name).read_text(encoding="utf-8"))
                self.assertNotIn("review.html?day=", (shadow / name).read_text(encoding="utf-8"))

    def test_same_day_compatibility_report_uses_the_archive(self) -> None:
        for initially_unavailable in (True, False):
            with self.subTest(initially_unavailable=initially_unavailable), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                first = _run_scan(root, enable_short=True, short_failure=initially_unavailable)
                archived = Path(first.decision_snapshot_root) / "short_research.json"
                before = archived.read_bytes()
                rerun = _run_scan(
                    root, enable_short=True, short_failure=not initially_unavailable, allow_existing=True
                )
                status = "unavailable" if initially_unavailable else "ready"
                self.assertEqual(rerun.decision_output_status, "reused")
                self.assertEqual(archived.read_bytes(), before)
                self.assertIn(f"- short research status: {status}", rerun.report_path.read_text())

    def test_invalid_archived_report_fails_before_advancing_pointer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            first = _run_scan(root, enable_short=True)
            pointer = root / "decisions" / "latest_production.json"
            before = pointer.read_bytes()
            archive_root = Path(first.decision_snapshot_root)
            symbol = _manifest(archive_root)["daily_symbols"][0]
            report = archive_root / "detailed" / f"{symbol}.md"
            report.write_text("# Damaged report\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "official snapshot failed validation"):
                _run_scan(root, enable_short=True, allow_existing=True)
            self.assertEqual(pointer.read_bytes(), before)

    def test_short_csv_serialization_failure_preserves_formal_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td, patch.object(
            snapshot, "short_candidates_csv", side_effect=ValueError("synthetic serialization failure")
        ):
            status = _run_scan(Path(td), enable_short=True)
            self.assertEqual(status.decision_output_status, "written")
            self.assertEqual(status.latest_pointer_status, "written")
            root = Path(status.decision_snapshot_root)
            self.assertEqual(_manifest(root)["short_research"]["status"], "unavailable")
            self.assertIn("SHORT_RESEARCH_PRESENTATION_FAILED", (root / "action_list.md").read_text())
            self.assertEqual(len((root / "short_candidates.csv").read_text().splitlines()), 1)
            self.assertIn("- short research status: unavailable", status.report_path.read_text())

    def test_persistent_short_renderer_failure_preserves_formal_snapshot(self) -> None:
        for formatter in ("render_short_research_section", "render_short_snapshot_section"):
            with (
                self.subTest(formatter=formatter),
                tempfile.TemporaryDirectory() as td,
                patch.object(snapshot, formatter, side_effect=ValueError("short renderer failure")) as writer,
                patch.object(archive, formatter, side_effect=ValueError("still broken on reload")) as loader,
            ):
                status = _run_scan(Path(td), enable_short=True)
                self.assertEqual(status.decision_output_status, "written")
                self.assertEqual(status.latest_pointer_status, "written")
                root = Path(status.decision_snapshot_root)
                result = archive.load_short_snapshot(root, _manifest(root))
                self.assertEqual(result.status, "unavailable")
                self.assertEqual(result.selected_count, 0)
                self.assertIn("SHORT_RESEARCH_PRESENTATION_FAILED", result.reason_codes)
                self.assertIn("- short research status: unavailable", status.report_path.read_text())
                writer.assert_called_once()
                loader.assert_not_called()

    def test_scan_entry_evidence_mapping(self) -> None:
        evidence = build_scan_entry_evidence()
        self.assertTrue(evidence["long_decisions_identical"])
        self.assertTrue(evidence["long_daily_symbols_identical"])
        self.assertTrue(evidence["long_weekly_symbols_identical"])
        self.assertTrue(evidence["long_legacy_csv_identical"])
        self.assertTrue(evidence["qqq_below_sma200"])
        self.assertEqual(evidence["off"]["short_status"], "disabled")
        self.assertEqual(evidence["on"]["short_status"], "ready")
        self.assertGreater(evidence["on"]["short_selected_count"], 0)
        self.assertEqual(evidence["truncation"]["short_status"], "unavailable")
        self.assertIn(
            "UNIVERSE_TRUNCATED_MAX_SYMBOLS",
            evidence["truncation"]["reason_codes"],
        )
        self.assertEqual(evidence["short_failure"]["short_status"], "unavailable")
        self.assertIn(
            "SHORT_RESEARCH_CALCULATION_FAILED",
            evidence["short_failure"]["reason_codes"],
        )
        self.assertEqual(evidence["core_failure"]["decision_output_status"], "failed")
        self.assertEqual(
            evidence["core_failure"]["latest_pointer_status"], "not_attempted"
        )
        self.assertFalse(evidence["core_failure"]["latest_pointer_exists"])


if __name__ == "__main__":
    unittest.main()
