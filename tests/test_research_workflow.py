import json
import math
import shutil
import subprocess
import unittest
from dataclasses import replace
from pathlib import Path

from ai_value_scanner.decision.attention import DAILY_ATTENTION_STABILITY_POLICY_VERSION
from ai_value_scanner.decision.entry import build_entry_quality_v2, defensive_confirmation_gates
from ai_value_scanner.decision.integrated import select_daily_attention
from ai_value_scanner.decision.model import ActionState, EntryState, QualityGrade, stock_decision_from_dict, stock_decision_to_dict
from ai_value_scanner.decision.research_workflow import ResearchArchive, build_research_day, comparable_archives, entry_explanation
from ai_value_scanner.decision.review_context import build_review_context
from ai_value_scanner.reporting.review_brief import judgment
from test_m1_share_scope_and_entry_silent_gates import _ready_entry_metrics
from test_top15_stability_and_turnover import _decision

DAY = "2026-11-30"
NEXT = "2026-12-01"
PR = ActionState.PRIORITY_REVIEW
HOLD = ActionState.HOLD_MONITOR


def stock(symbol, rank, action, day, *, old_action=None):
    d = _decision(symbol=symbol, priority=rank, action=action, previous=old_action)
    return replace(d, decision_date=day, entry=replace(d.entry, market_asof=day),
                   provenance={"cik": str(ord(symbol[0])), "fundamental_latest_periodic_accession": "filing-A",
                               "fundamental_effective_sha256": "hash-A"})


def archive(day, stocks, daily):
    manifest = {"decision_date": day, "strategy_style": "production", "quality_policy_version": "quality",
                "entry_policy_version": "entry", "decision_policy_version": "v2",
                "stability_policy_version": DAILY_ATTENTION_STABILITY_POLICY_VERSION,
                "input_provenance": {"market_data_feed": "sip", "market_data_mode": "sip_eod"},
                "generated_at_utc": day+"T22:00:00+00:00", "daily_symbols": daily, "weekly_symbols": daily}
    return ResearchArchive(manifest, tuple(stocks), day)


class ResearchWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.a = archive(DAY, [stock("A", 1, PR, DAY), stock("B", 2, PR, DAY), stock("C", 3, HOLD, DAY)], ["A","B"])
        self.b = archive(NEXT, [stock("C", 1, PR, NEXT, old_action=HOLD), stock("A", 2, PR, NEXT, old_action=PR),
                                stock("B", 3, PR, NEXT, old_action=PR)], ["A","B"])

    def test_capacity_and_canonical_selection_explanations(self):
        day = build_research_day(self.b, self.a, [])
        self.assertEqual((day["daily"], day["discovery"], day["upgrades"], day["moved"]),
                         (["A","B"], ["C","A"], ["C"], ["B"]))
        self.assertEqual({r["symbol"]:r["reason"] for r in day["records"]},
                         {"A":"retained_priority","B":"retained_priority","C":"outside_capacity"})
        reasons = {}
        self.assertEqual(select_daily_attention(self.b.decisions, cap=2, previous_daily_symbols=iter(["A","B"]), reasons=reasons),
                         select_daily_attention(self.b.decisions, cap=2, previous_daily_symbols=["A","B"]))

    def test_identity_boundary_new_evidence_and_unknown_previous(self):
        changed = replace(self.b.decisions[0], provenance={**self.b.decisions[0].provenance, "cik": "999"})
        day = build_research_day(replace(self.b, decisions=(changed,*self.b.decisions[1:])), self.a, [])
        self.assertEqual(day["upgrades"], [])
        self.assertFalse(day["records"][0]["change"]["comparable"])
        for field, value in [("decision_date","2026-11-27"),("entry_policy_version","other"),
                             ("generated_at_utc","2030-12-01T23:00:00+00:00"),("generated_at_utc","2026-11-30")]:
            prior = replace(self.a, manifest={**self.a.manifest, field:value})
            self.assertFalse(comparable_archives(self.b, prior))
            day = build_research_day(self.b, prior, [])
            self.assertEqual(day["discovery"], day["daily"])
            self.assertIsNone(day["previousDigest"])
            self.assertFalse(day["scenarios"])

    def test_multiple_causes_and_incomplete_universe(self):
        old = self.b.decisions[1]
        revised = replace(old, quality=replace(old.quality, grade=QualityGrade.B,
                         component_scores={"profitability_cash":.6,"valuation_context":.8}),
                         provenance={**old.provenance,"fundamental_latest_periodic_accession":"filing-B",
                                     "fundamental_effective_sha256":"hash-B"})
        b = replace(self.b, decisions=(self.b.decisions[0], revised, self.b.decisions[2]))
        day=build_research_day(b, self.a, [])
        change=next(r["change"] for r in day["records"] if r["symbol"]=="A")
        self.assertEqual(set(change["parts"]), {"valuation_context","profitability_cash"})
        self.assertTrue(change["newFiling"] and change["financialEvidence"])
        self.assertNotIn("A", day["moved"])
        self.assertFalse(day["completeUniverse"])

    def test_defensive_and_gate_precision_and_historical_rounding(self):
        base = stock("A", 1, PR, NEXT)
        args = {"regime":"down","benchmark_trend_ok":False,"relative_strength_60d_qqq":.05,
                "return_20d":-0.0000001,"market_asof":NEXT}
        entry = build_entry_quality_v2(_ready_entry_metrics(**args), decision_date=NEXT)
        d=replace(base,entry=entry)
        self.assertNotEqual(entry.state, EntryState.ENTRY_READY)
        self.assertEqual(d, stock_decision_from_dict(stock_decision_to_dict(d)))
        gate = next(g for g in entry.gate_results if g.gate_key=="market_regime")
        self.assertEqual([(g.status,g.observed) for g in gate.components], [("PASS",.05),("BLOCK",-0.0000001)])
        legacy=replace(d,entry=replace(entry,gate_results=tuple(replace(g,components=()) for g in entry.gate_results)))
        self.assertEqual([g["status"] for g in entry_explanation(legacy)[1]], ["UNKNOWN","UNKNOWN"])
        self.assertEqual([g.status for g in defensive_confirmation_gates(.05,0)], ["PASS","PASS"])
        self.assertIsNone(defensive_confirmation_gates(math.nan,0)[0].observed)
        he = build_entry_quality_v2(_ready_entry_metrics(price_to_sma50=1.080919,market_asof=NEXT),decision_date=NEXT)
        self.assertIn("+8.092%", judgment(replace(d,entry=he)))

    def test_missing_growth_direction_is_json_safe(self):
        context=build_review_context({"operating_cash_flow_growth_direction":float("nan")})
        self.assertIsNone(context["review_ocf_direction"])
        json.dumps(context,allow_nan=False)

    @unittest.skipUnless(shutil.which("node"), "Node is needed to exercise browser research rules")
    def test_local_workflow(self):
        subprocess.run(["node",str(Path(__file__).with_name("review_workflow_cases.js"))],check=True)
