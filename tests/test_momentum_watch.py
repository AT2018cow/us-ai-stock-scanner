from dataclasses import replace
import unittest

from bs4 import BeautifulSoup
from ai_value_scanner.decision.momentum_watch import pattern, screen, industries, persistent
from ai_value_scanner.decision.entry import build_entry_quality_v2
from ai_value_scanner.decision.model import QualityGrade
from ai_value_scanner.reporting.momentum_watch import displayed_symbols, render_watch, render_audit
from test_research_workflow import DAY, HOLD, PR, stock, _ready_entry_metrics


def mover(symbol, cik=1, **kwargs):
    d = stock(symbol, 21, HOLD, DAY)
    metrics = _ready_entry_metrics(return_20d=.20, price_to_sma50=1.12, market_asof=DAY)
    metrics.update(kwargs)
    entry = build_entry_quality_v2(metrics, decision_date=DAY, runtime_reference_date=DAY)
    return replace(d, entry=entry, quality=replace(d.quality, grade=QualityGrade.B, score=.56,
                   component_scores={"valuation_context": .4}), provenance={"cik": str(cik), "sic": "7372"})


class MomentumTests(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual(pattern(.15, 1.01, -.01, .1), "RECOVERY")
        self.assertEqual(pattern(.15, 1.01, 0, .01), "BREAKOUT")
        self.assertEqual(pattern(.08, 1.1, .1, .1), "LEADER")
        for args in [(.149999, 1.01, -.01, .3), (.15, 1, .1, .3), (.15, 1.01, 0, 0)]:
            self.assertFalse(pattern(*args))

    def test_shapes_and_exclusions(self):
        meta = mover("META", return_20d=.288, price_to_sma50=1.11, return_60d=-.039)
        panw = mover("PANW", return_20d=.364, price_to_sma50=1.27)
        stocks = (meta, panw, mover("MAIN"), replace(mover("CAP"), action_state=PR),
                  mover("OLD", market_asof="2026-10-30"), mover("MISSING", return_60d=None))
        d = screen(DAY, stocks, ["MAIN"])
        self.assertEqual(d.watch, ["PANW", "META"])
        self.assertEqual(d.gaps, 2)
        self.assertEqual(d.capacity, {"CAP"})
        self.assertIn("ret60_trend", d.rows["META"].blockers)
        self.assertEqual(d.rows["META"].shape, "RECOVERY")
        self.assertEqual(d.rows["PANW"].action, "HOLD_MONITOR")
        self.assertIn("估值 0.40", render_watch([d]))

    def test_html_overflow_and_empty(self):
        d = screen(DAY, tuple(mover(s) for s in "PONMLKJIHGFEDCBA"), [])
        self.assertEqual(d.watch, list("ABCDEFGHIJKLMNOP"))
        doc = BeautifulSoup(render_watch([d]), "html.parser")
        self.assertEqual(len(doc.select("details[data-shape]")), 15)
        self.assertIn("16 · P", doc.select_one("#watch-rest").text)
        empty = screen(DAY, (), [])
        self.assertIn("本日无", render_watch([empty]))
        self.assertIn("无样本", render_audit([empty]))
        self.assertEqual(displayed_symbols("[Full Report →](./detailed/HEI.A.md)"), {"HEI.A"})

    def test_industry_and_coverage(self):
        stocks = tuple(mover(s, i+1) for i,s in enumerate("ABCDE")) + (mover("A.B"),)
        d = screen(DAY, stocks, [])
        self.assertEqual(d.reference, {"A"})
        self.assertEqual(persistent([d]*5), {"A"})
        self.assertFalse(persistent([d]*5, "watch"))
        self.assertFalse(persistent([d]*4))
        self.assertFalse(persistent([d]*4 + [screen(DAY, (mover("A", 999),), [])]))
        groups, small, _, _ = industries([d])
        self.assertEqual(groups[0][:2], ("73",5))
        self.assertEqual(len(groups[0][2]),5)
        self.assertEqual(industries([screen(DAY,stocks[:4],[])])[1], {"73":4})

    def test_decile_before_quality_and_new_coverage(self):
        a = mover("A", return_20d=.7)
        c = replace(a, quality=replace(a.quality, grade=QualityGrade.C))
        self.assertEqual(screen(DAY, (c,mover("B")), []).reference, set())
        day = screen(DAY, (a,mover("B")), [], ["A"])
        self.assertEqual(day.reference, {"A"})
        self.assertFalse(persistent([day]*5))
        self.assertIn("旧栏目", render_audit([day]))

    def test_label_endpoint_excludes_unpriceable_returns(self):
        from scripts.evaluate_momentum_watch import settle
        row = dict(label_end_20="2022-02-07", qqq_label_end_20="2022-02-07",
                   fwd_ret_20=.25, qqq_return_20=.125)
        self.assertEqual(settle(row, "2022-01-07", 20), (.25, .125))
        row["label_end_20"] = "2022-02-08"
        self.assertEqual(settle(row, "2022-01-07", 20), (None,None))
        row["qqq_label_end_20"] = "2022-02-08"
        self.assertEqual(settle(row, "2022-01-07", 20), (None,None))

    def test_empty_and_small_industries_do_not_rank(self):
        other = replace(mover("X"), provenance={"cik":"10"})
        bad = replace(mover("Y"), provenance={"sic":"7372"})
        group = screen(DAY, (other, bad, mover("Z", 11)), [])
        self.assertEqual(industries([group]), ([],{"73":1},1,1))

    def test_precision_survives_stock_decision_roundtrip(self):
        from ai_value_scanner.decision.model import stock_decision_from_dict, stock_decision_to_dict
        def restore(d):
            return stock_decision_from_dict(stock_decision_to_dict(d))

        low = restore(mover("X", return_20d=.1499999, price_to_sma50=1.01))
        a = restore(mover("A", return_20d=.1500001, return_60d=-.0000001))
        b = restore(mover("B", return_20d=.1500002, relative_strength_60d_qqq=.0000001))
        c = restore(mover("C", price_to_sma50=1.0000001))
        result = screen(DAY, (a,b,c,low), [])
        self.assertEqual(result.watch, ["C","B","A"])
        self.assertEqual(result.rows["A"].shape, "RECOVERY")
        legacy = stock_decision_to_dict(low)
        for gate in legacy["entry"]["gate_results"]:
            gate.pop("raw_observed", None)
        old = stock_decision_from_dict(legacy)
        self.assertEqual(screen(DAY,(old,),[]).watch, ["X"])
        self.assertEqual(stock_decision_to_dict(old), legacy)

    def test_grade_change_preserves_known_history(self):
        hit = mover("IIIV")
        before = replace(hit, quality=replace(hit.quality, grade=QualityGrade.C))
        days = [screen(DAY,(hit,),[])]*3 + [screen(DAY,(before,),[])]*2
        self.assertEqual(persistent(days), {"IIIV"})
        self.assertFalse(persistent(days, "watch"))
        self.assertNotIn("IIIV", days[-1].rows)
        self.assertIn("今日新入", render_watch(days[2:]))
        days[-1] = screen(DAY, (), [])
        self.assertFalse(persistent(days))

    def test_issuer_appearance_across_share_classes(self):
        others = tuple(mover(str(i), i, return_20d=.01) for i in range(2,6))
        def session(symbol, strength):
            return screen(DAY, (mover(symbol, 1, return_20d=strength), *others), [])
        now = session("NEW", .2)
        old = session("OLD", .2)
        quiet = session("NEW", .01)
        self.assertEqual(industries([now]+[quiet]*4+[old])[0][0][-2:], (0,5))
        self.assertEqual(industries([quiet]*4+[old,quiet])[0][0][-2:], (1,5))
        self.assertEqual(industries([now]+[quiet]*4+[screen(DAY,others,[])])[0][0][-2:], (0,4))


class SnapshotReadingTests(unittest.TestCase):
    def test_snapshot_order_filters_and_missing_data(self):
        from ai_value_scanner.reporting.daily_snapshot import momentum

        names = tuple(mover(s) for s in "PONMLKJIHGFEDCBA")
        day = screen(DAY, names, [])
        html = momentum(day, {d.symbol: d for d in names})
        doc = BeautifulSoup(html, "html.parser")
        self.assertEqual([t.text for t in doc.select(".listing summary b")], day.watch)
        self.assertEqual(len(doc.select("#watch-rest .listing")), 1)
        self.assertIn("Not an entry signal", doc.text)
        self.assertIn("Close N/A", doc.text)
        self.assertIn("SMA50 Band", doc.text)
        self.assertNotRegex(doc.text, r"[一-龥]|WATCH_PULLBACK|LIST |Ready age")
        self.assertIn("No matches", momentum(screen(DAY, (), []), {}))

    def test_company_hides_prior_state_and_keeps_evidence(self):
        from ai_value_scanner.reporting.daily_snapshot import company

        archive = BeautifulSoup("<ul><li>Ready age · 5</li><li>Previous action: AVOID</li>"
                                "<li>State change: before</li><li>As of today</li></ul>", "html.parser")
        report = company(mover("AAA"), archive)
        self.assertNotRegex(report, "Ready age|Previous action|State change")
        self.assertIn("As of today", report)
        self.assertIn("Company Report", report)

    def test_legacy_defensive_and_verified_retention_only(self):
        from ai_value_scanner.reporting.daily_snapshot import snapshot
        from ai_value_scanner.decision.research_workflow import build_research_day
        from test_research_workflow import archive

        d = mover("A", regime="down", benchmark_trend_ok=False)
        d = replace(d, entry=replace(d.entry, gate_results=tuple(
            replace(g, components=()) for g in d.entry.gate_results)))
        current = archive(DAY, [d], ["A"])
        records = build_research_day(current, None)["records"]
        view = screen(DAY, (d,), ["A"])

        def render():
            return snapshot(current, view, BeautifulSoup("", "html.parser"), records).text

        current.manifest["in_list_streaks"] = {"A": 3}
        self.assertIn("Defensive market", render())
        self.assertNotIn("Grace retention", render())
        current.manifest.pop("in_list_streaks")
        records[0]["reason"] = "grace"
        self.assertIn("Grace retention", render())


class ReadingListTests(unittest.TestCase):
    def render_day(self, decisions, markup="", weekly="", cap=None):
        from ai_value_scanner.reporting.reader import _body
        from ai_value_scanner.reporting.daily_snapshot import snapshot
        from ai_value_scanner.reporting.reading_lists import take_reports
        from ai_value_scanner.decision.research_workflow import build_research_day
        from test_research_workflow import archive

        current = archive(DAY, decisions, [])
        current.manifest["input_provenance"]["decision_attention_cap"] = cap
        records = build_research_day(current, None)["records"]
        for record in records:
            record["reason"] = "outside_capacity"
        daily, week = [_body(text, load_detail=lambda path: "# Shared evidence") for text in (markup, weekly)]
        return snapshot(current, screen(DAY, decisions, []), daily, records, take_reports(daily, week))

    def test_archived_order_controls_membership_and_primary_report(self):
        markup = """## Growth Compounder Leaders (2)

- **Offense #1 B** [Full Report](detailed/B.md)
- **Offense #2 A** [Full Report](detailed/A.md)

## Secondary Radar

<details>
<summary>Secondary Watch (1 names)</summary>

- **#21 B** [Full Report](detailed/B.md)

</details>
"""
        with self.assertLogs("ai_value_scanner.reporting.reading_lists", "WARNING"):
            doc = self.render_day([mover("A"), mover("B"), mover("C")], markup,
                                  "[Full Report](detailed/C.md)")
        self.assertEqual([b.text for b in doc.select("#growth .row b")], ["B", "A"])
        self.assertIn("Archived order", doc.select_one("#growth").text)
        self.assertEqual(len(doc.select("#momentum-watch .inline-report")), 3)
        self.assertFalse(doc.select("#research .inline-report"))
        self.assertEqual(doc.select_one("#growth-1 [data-from]")["data-jump"], "watch-2")
        self.assertEqual(doc.select_one("#secondary-1 [data-from]")["data-jump"], "watch-2")
        self.assertNotIn("Growth", doc.select_one("#watch-3 summary").text)

    def test_unverified_membership_and_supplement_only_evidence_survive(self):
        markup = """## Growth Compounder Leaders (2)

- **Offense #1 UNKNOWN** [Full Report](detailed/A.md)

## Topic Screens

- [Full Report](detailed/A.md)
"""
        doc = self.render_day([mover("A", return_20d=0, price_to_sma50=1)], markup)
        self.assertIn("Membership unverified", doc.text)
        self.assertFalse(doc.select("#growth"))
        self.assertEqual(len(doc.select("#research .inline-report")), 1)

    def test_full_outside_list_requires_real_capacity_evidence(self):
        names = [replace(mover(f"X{i:02}"), action_state=PR) for i in range(18)]
        for cap in (None, 0, True, 15):
            doc = self.render_day(names, cap=cap)
            self.assertEqual(len(doc.select("#off-list .listing")), 18)
            self.assertEqual(doc.select_one("#outside-rest #outside-18 b").text, "X17")
            self.assertEqual("Shortlist capacity reached" in doc.text, cap == 15)
            self.assertNotIn("Why not Priority Review", doc.text)

    def test_weekly_context_ignores_daily_retention_and_memberships(self):
        from ai_value_scanner.reporting.daily_snapshot import card, WEEK
        html = card(mover("X"), WEEK, {WEEK: 5}, {}, record={"reason": "grace"})
        self.assertIn("Official weekly selection", html)
        self.assertNotRegex(html, "Grace|Off-List|Why outside|Why not Priority")

    def test_independent_memberships_require_screen_and_issuer_evidence(self):
        from ai_value_scanner.reporting.daily_snapshot import research_tags

        d = replace(mover("X"), source_lists=("momentum",))
        self.assertEqual(research_tags(d, False, {"X": "0000000002"}), [])
        self.assertEqual(research_tags(d, True, {"X": "0000000001"}),
                         ["Topic Screens", "Downside Research"])

    def test_exclusion_preserves_defensive_and_overflow_evidence(self):
        from ai_value_scanner.reporting.daily_snapshot import why_outside

        record = {
            "actionBlockers": [{"label": "Entry", "observed": "WATCH_PULLBACK", "target": "ENTRY_READY"},
                               {"label": "B Entry score", "observed": .75, "target": ">= 0.80"}],
            "marketLegs": [
                {"metric": "relative_strength_60d_qqq", "observed": .0301743, "target": ">= 5%", "status": "BLOCK"},
                {"metric": "return_20d", "observed": .188584, "target": ">= 0%", "status": "PASS"},
            ],
            "blockers": [{"key": "ret20_band", "label": "20d Momentum", "observed": .188584,
                          "target": "-3% to +12%", "status": "BLOCK"}],
        }
        doc = BeautifulSoup(why_outside(mover("FFIV"), record, False), "html.parser")
        self.assertIn("RS60 vs QQQ 3.02% (required >= 5%)", doc.p.text)
        self.assertNotIn("20D return", doc.text)
        self.assertIn("20d Momentum 18.86% (required -3% to +12%)", doc.details.text)
        record["marketLegs"][0].update(observed=None, status="UNKNOWN")
        self.assertIn("Unknown N/A", why_outside(mover("FFIV"), record, False))

    def test_unrecognized_secondary_keeps_original_and_unique_evidence(self):
        markup = """<details>
<summary>Secondary Radar (2)</summary>

<details>
<summary>Cap-Omitted Priority Review (Quality A + READY beyond Top-15: 1 names)</summary>

- **#1 X** [Full Report](detailed/X.md)

</details>

<details>
<summary>Alternate group</summary>

- **#2 Y** [Full Report](detailed/Y.md)

</details>
</details>
"""
        names = [replace(mover("X"), action_state=PR), mover("Y", return_20d=0, price_to_sma50=1)]
        for total in (1, 2):
            doc = self.render_day(names, markup.replace("Radar (2)", f"Radar ({total})"))
            self.assertIsNone(doc.select_one("#secondary"))
            self.assertIn("Membership unverified", doc.text)
            self.assertIn("Alternate group", doc.text)
            self.assertIn("Full Report · Y", doc.select_one("#research").text)
            self.assertEqual(len(doc.select(".inline-report")), 2)
        cap_only = markup.split("<details>\n<summary>Alternate")[0] + "</details>"
        doc = self.render_day(names, cap_only.replace("Radar (2)", "Radar (1)"))
        self.assertIn("0 stocks", doc.select_one("#secondary summary").text)
        self.assertIn("Membership unverified", self.render_day(names, cap_only).text)
