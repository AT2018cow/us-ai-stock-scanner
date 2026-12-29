import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import summarize_entry_shadows as summary
from dataclasses import replace
import unittest

from ai_value_scanner.decision.entry import build_entry_quality_v2
from ai_value_scanner.decision.model import EntryState
from scripts.evaluate_entry_shadows import affected, fixed_return, shadow
from scripts.replay_priority_reentry import reentry, replay
from test_research_workflow import DAY, HOLD, PR, stock, archive, _ready_entry_metrics


class ShadowTests(unittest.TestCase):
    def change(self, key, **updates):
        row = _ready_entry_metrics(market_asof=DAY, price_to_sma200=1.2)
        row.update(updates)
        d = replace(stock("X", 1, HOLD, DAY),
                    entry=build_entry_quality_v2(row, decision_date=DAY))
        self.assertIn(key, list(affected(row)))
        new, cleared = shadow(d, row, key)
        self.assertEqual(d.entry, build_entry_quality_v2(row, decision_date=DAY))
        return d, new, cleared

    def test_single_factor_edges(self):
        for key, updates in (("sma", dict(price_to_sma50=1.1)),
                             ("ret", dict(return_20d=.15)),
                             ("high", dict(return_20d=.12,range_position_52w=.95))):
            old, new, cleared = self.change(key, **updates)
            self.assertTrue(cleared)
            self.assertNotEqual(old.entry.state, EntryState.ENTRY_READY)
            self.assertEqual(new.entry.state, EntryState.ENTRY_READY)
            self.assertFalse(any(g.blocking for g in new.entry.gate_results))
            self.assertEqual(new.action_state, PR)
        self.assertFalse(list(affected(_ready_entry_metrics(price_to_sma50=1.08,return_20d=.08,
                                                            range_position_52w=.95))))

    def test_recovery_warning_and_other_blocks(self):
        old,new,_ = self.change("recovery",return_20d=.15,price_to_sma50=1.01,return_60d=-.02)
        gates = {g.gate_key:g for g in new.entry.gate_results}
        self.assertEqual(gates["ret60_trend"].status,"WARN")
        self.assertTrue(gates["ret20_band"].blocking)
        self.assertNotEqual(new.entry.state, EntryState.ENTRY_READY)
        self.assertNotIn("recovery",affected(_ready_entry_metrics(return_20d=.15,price_to_sma50=1,return_60d=-.02)))
        _, new, cleared = self.change("high",range_position_52w=.97,return_20d=.11,price_to_sma50=1.2)
        self.assertFalse(cleared)
        self.assertNotEqual(new.entry.state, EntryState.ENTRY_READY)

    def test_cash_and_missing_labels(self):
        self.assertEqual(fixed_return("2022-01-07",20,[],{},"2022-02-07"),0)
        row = dict(label_end_20="2022-02-07",qqq_label_end_20="2022-02-07",
                   fwd_ret_20=.15,qqq_return_20=.1)
        self.assertAlmostEqual(fixed_return("2022-01-07",20,["A"],{"A":row},"2022-02-07"),.01)
        row["fwd_ret_20"] = None
        self.assertIsNone(fixed_return("2022-01-07",20,["A"],{"A":row},"2022-02-07"))

    def test_reentry_replaces_only_one_grace(self):
        stocks = [stock(chr(65+i),i+1,PR,DAY) for i in range(16)]
        yesterday = replace(stocks[-1],entry=replace(stocks[-1].entry,state=EntryState.WATCH_PULLBACK))
        history = [{"P":"0000000080"}]+[{d.symbol:str(ord(d.symbol)).zfill(10) for d in stocks[:15]}]*9
        self.assertIsNone(reentry(stocks,[yesterday],history)[2])
        stocks[14] = stock("O",15,HOLD,DAY,old_action=PR)
        names,eligible,removed = reentry(stocks,[yesterday],history)
        self.assertEqual((len(names),eligible,removed),(15,["P"],"O"))
        self.assertIsNone(reentry(stocks,[replace(yesterday,provenance={"cik":"1"})],history)[2])
        self.assertIsNone(reentry(stocks,[yesterday],history[1:])[2])

    def test_gap_resets_history(self):
        a = archive(DAY, [stock("A",1,PR,DAY)], ["A"])
        b = archive("2026-12-02",a.decisions,["A"])
        self.assertIsNone(list(replay([a,b]))[-1]["baseline_new"])


class FrozenInputTests(unittest.TestCase):
    def test_baseline_drift(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "evaluations/evaluation_sip_monthly_v2"
            folder.mkdir(parents=True)
            slots, cohorts = folder / "slots.csv", folder / "cohorts.csv"
            slots.write_text("symbol\nA\n")
            cohorts.write_text("research_qualified\nTrue\n")
            pins = {str(p.relative_to(root)): summary.sha256_file(p) for p in (slots, cohorts)}
            parity = root / "parity.json"
            parity.write_text(json.dumps({"monthly": {"inputs": pins}}))
            with patch.object(summary, "PARITY", parity), patch.object(
                summary, "PARITY_SHA256", summary.sha256_file(parity)
            ):
                inputs = {}
                summary.verify_baselines(inputs, root, ["monthly"])
                self.assertEqual(inputs[str(slots)], pins[str(slots.relative_to(root))])
                for path, replacement in ((slots, "symbol\nB\n"), (cohorts, "research_qualified\nFalse\n")):
                    original = path.read_bytes()
                    path.write_text(replacement)
                    with self.assertRaisesRegex(ValueError, path.name):
                        summary.verify_baselines({}, root, ["monthly"])
                    path.write_bytes(original)

    def test_settlement_requires_verified_goal1_manifest(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp)
            out = source / "summary"
            (source / "complete.json").write_text("{}")
            sources = source / "sources.json"
            sources.write_text("{}")
            with self.assertRaisesRegex(ValueError, "missing Goal 1"):
                summary.summarize(source, out)
            sources.write_text(json.dumps({str(summary.GOAL1): summary.sha256_file(summary.GOAL1)}))
            real_hash = summary.sha256_file
            with patch.object(summary, "sha256_file", side_effect=lambda p:
                              "changed" if Path(p) == summary.SETTLEMENT else real_hash(p)):
                with self.assertRaisesRegex(ValueError, "evaluate_momentum_watch.py"):
                    summary.summarize(source, out)
            self.assertFalse(out.exists())
