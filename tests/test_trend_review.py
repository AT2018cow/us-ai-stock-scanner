from dataclasses import replace
import unittest

from ai_value_scanner.decision.momentum_watch import screen
from ai_value_scanner.decision.research_workflow import prior_session
from ai_value_scanner.reporting.trend_review import Session, period, transitions, window
from test_momentum_watch import mover
from test_research_workflow import archive, PR, NEXT


def sample(day, *, formal=False, cik=1, hot=True):
    d = mover("AAA", cik=cik, return_20d=.25 if hot else .02)
    d = replace(d, decision_date=day, entry=replace(d.entry, market_asof=day))
    if formal:
        d = replace(d, action_state=PR)
    a = archive(day, [d], ["AAA"] if formal else [])
    return Session(a, screen(day, a.decisions, a.daily), {"AAA": d.action_state.value}, {})


class TrendTests(unittest.TestCase):
    def test_full_watch_beyond_display_and_cross_list(self):
        before = sample(prior_session(NEXT))
        before.view.watch[:0] = [f"X{i}" for i in range(15)]
        current = sample(NEXT, formal=True)
        events = transitions([current, before])
        self.assertEqual(events["Left watch"], [(NEXT, "AAA", "Daily list")])
        self.assertEqual(events["Daily list"], [(NEXT, "AAA", "Entered")])
        self.assertEqual(events["Across lists"], [(NEXT, "AAA", "Watch → Daily")])
        self.assertEqual(len(events["Action"]), 1)

    def test_gaps_policy_identity_and_missing_prices(self):
        before = sample(prior_session(NEXT))
        current = sample(NEXT, formal=True)
        self.assertFalse(transitions([current, None, before]))
        changed = sample(NEXT, formal=True, cik=2)
        for newer in (changed, sample(NEXT, formal=True, cik=0)):
            events = transitions([newer, before])
            self.assertFalse(events["Daily list"])
            self.assertTrue(events["Unknown"])
        current.archive.manifest["quality_policy_version"] = "other"
        self.assertFalse(transitions([current, before]))
        before.view.identities.clear()
        self.assertTrue(transitions([sample(NEXT, hot=False), before])["Unknown"])

    def test_short_screen_availability_and_criteria_exit(self):
        before = sample(prior_session(NEXT))
        current = sample(NEXT, hot=False)
        current.downside = {"AAA": "0000000001"}
        changes = transitions([current, before])
        self.assertEqual(changes["Left watch"][0][-1], "Watch criteria no longer met")
        self.assertEqual(changes["Across lists"][0][-1], "Watch → Downside")
        before.downside = None
        self.assertFalse(transitions([current, before])["Downside"])

    def test_windows_and_incomplete_history(self):
        dates, days = period(NEXT, sample)
        self.assertEqual(len(dates), 120)
        dates, days = dates[:20], days[:20]
        self.assertIn("Present every session · AAA", window(dates, days))
        self.assertIn("Top 10", window(dates, days))
        self.assertIn("Top 15", window(dates, days))
        days[-1] = sample(dates[-1], hot=False)
        self.assertIn("On watch now, absent at start · AAA", window(dates, days))
        days[2] = None
        html = window(dates, days)
        self.assertIn("19/20 sessions", html)
        self.assertIn("17/19 comparable daily pairs", html)
        self.assertIn("Present every session · Unknown", html)
        self.assertIn("Missing or unavailable · " + dates[2], html)

    def test_history_keeps_grade_c_evidence_outside_watch(self):
        from ai_value_scanner.decision.model import QualityGrade
        from ai_value_scanner.reporting.trend_review import history
        before = sample(prior_session(NEXT))
        d = mover("AAA", return_20d=-.189)
        d = replace(d, decision_date=NEXT, entry=replace(d.entry, market_asof=NEXT),
                    quality=replace(d.quality, grade=QualityGrade.C,
                                    component_scores={"valuation_context": 1.0}))
        a = archive(NEXT, [d], [])
        current = Session(a, screen(NEXT, a.decisions, []), {"AAA": d.action_state.value}, {})
        self.assertNotIn("AAA", current.view.rows)
        html = history([current, before], [NEXT, before.date])
        self.assertIn("C / 1.00</td><td>-18.9%", html)

    def test_missing_issuer_in_unchanged_watch_is_unknown(self):
        dates, days = period(NEXT, sample)
        days[1].view.identities["AAA"] = None
        html = window(dates[:5], days[:5])
        self.assertIn("Present every session · Unknown", html)
        self.assertIn("Continuity · Unknown · AAA", html)
        self.assertNotIn("Present every session · None", html)

    def test_all_list_directions_and_no_repeat_overlap(self):
        def member(day, role):
            result = sample(day, formal=role == "Daily", hot=role == "Watch")
            if role == "Downside":
                result.downside = {"AAA": "0000000001"}
            return result

        for origin in ("Daily", "Watch", "Downside"):
            for destination in ("Daily", "Watch", "Downside"):
                with self.subTest(origin=origin, destination=destination):
                    before = member(prior_session(NEXT), origin)
                    now = member(NEXT, destination)
                    events = transitions([now, before])["Across lists"]
                    expected = [] if origin == destination else [(NEXT, "AAA", f"{origin} → {destination}")]
                    self.assertEqual(events, expected)
        before = sample(prior_session(NEXT))
        now = sample(NEXT)
        before.downside = now.downside = {"AAA": "0000000001"}
        self.assertFalse(transitions([now, before])["Across lists"])

    def test_downside_source_must_be_verified(self):
        before = sample(prior_session(NEXT), hot=False)
        now = sample(NEXT)
        before.downside = {"AAA": "0000000002"}
        self.assertFalse(transitions([now, before])["Across lists"])
        before.downside = {"AAA": "0000000001"}
        now.downside = None
        self.assertFalse(transitions([now, before])["Across lists"])

    def test_long_windows_include_exits_and_rank_sixteen(self):
        dates, days = period(NEXT, sample)
        days[0] = sample(NEXT, formal=True)
        days[1].view.watch[:0] = [f"X{i}" for i in range(15)]
        for n in (60, 120):
            html = window(dates[:n], days[:n])
            self.assertIn(f"AAA</td><td>{n-1}/{n}</td><td>1/{n}", html)
            self.assertIn("Unknown watch or reference observations", html)
            self.assertNotIn("Stock histories", html)
        days[5:7] = [None, None]
        days[2].view.identities["AAA"] = "0000000002"
        html = window(dates, days)
        self.assertIn(f"{dates[6]} – {dates[5]}", html)
        self.assertIn("AAA</td><td>1/2</td><td>1/2</td><td>2/120", html)
        self.assertIn("Period change · Unknown", html)
        self.assertIn("0000000002", html)

    def test_long_audit_separates_coverage_from_off_list(self):
        from ai_value_scanner.reporting.trend_review import long_summary
        _, days = period(NEXT, sample)
        days[0] = sample(NEXT, formal=True)
        days[1].view.watch.clear()
        days[1].view.extra.add("AAA")
        days[3].view.watch.clear()
        days[3].view.capacity.add("AAA")
        days[4].view.identities["AAA"] = None
        html = long_summary(days[:5])
        self.assertIn("AAA</td><td>4</td><td>3</td><td>1</td><td>1", html)
        self.assertIn("Unknown watch or reference observations", html)
        for day in days:
            day.view.reference.clear()
            day.view.watch.clear()
        self.assertEqual(long_summary(days).count("No verified matches"), 2)

    def test_rotation_counts_issuers_across_classes_and_both_directions(self):
        from ai_value_scanner.reporting.trend_review import rotation
        before, now = sample(prior_session(NEXT)), sample(NEXT)
        for day, breadth in ((before, 2), (now, 5)):
            row = day.view.rows["AAA"]
            day.view.rows = {str(i): replace(row, symbol=str(i), cik=str(i)) for i in range(20)}
            day.view.rows["B"] = replace(row, symbol="B", cik="0")
            day.view.watch = [str(i) for i in range(breadth)]
            day.view.watch.append("B")
        self.assertIn("+15.0 pp", rotation([now, before]))
        before.view.watch, now.view.watch = now.view.watch, before.view.watch
        self.assertIn("-15.0 pp", rotation([now, before]))
        now.view.rows = {str(i): now.view.rows[str(i)] for i in range(4)}
        self.assertNotIn(" pp", rotation([now, before]))

    def test_incomplete_rotation_excludes_conflicting_issuer_before_minimum(self):
        from ai_value_scanner.reporting.trend_review import rotation
        day = sample(NEXT)
        rows = day.view.rows
        for i in range(2, 6):
            rows[str(i)] = replace(rows["AAA"], symbol=str(i), cik=str(i))
        rows["B"] = replace(rows["AAA"], symbol="B", industry="99")
        for n in (60, 120):
            html = rotation([day] + [None] * (n - 1))
            self.assertIn("No eligible groups", html)
            self.assertIn("Missing or conflicting SIC · 1", html)
        rows["6"] = replace(rows["AAA"], symbol="6", cik="6")
        self.assertIn("0/5", rotation([day, None]))
        self.assertIn("AAA", day.view.rows)

    def test_company_timeline_coalesces_events_and_checks_cash_basis(self):
        from ai_value_scanner.reporting.company_timeline import comparison, list_events, timeline
        dates, days = period(NEXT, sample)
        now, prior, first = sample(NEXT, formal=True), days[1], days[2]
        run = [now, prior, first]
        for i, day in enumerate(run):
            day.observations["AAA"] = replace(
                day.observations["AAA"], accession="new" if not i else "original", filed=dates[2],
                growth=.20 - .05*i, basis="positive_base", grade="A" if not i else "B",
                valuation=None if i==2 else .55)
        events = list_events(transitions(run))
        html = timeline("AAA", "0000000001", run, events, False)
        self.assertEqual(html.count("New filing observed"), 1)
        self.assertIn("filed " + dates[2], html)
        self.assertIn("Grade B → A", html)
        self.assertIn("Watch → Daily", html)
        self.assertNotIn(dates[1], html)
        self.assertEqual(html.count("<tbody><tr>"), 1)
        self.assertEqual(html.count("</td></tr>"), 2)
        measures = comparison("AAA", run)
        self.assertIn("+10.0 pp", measures)
        self.assertIn("Valuation</td><td>N/A</td><td>0.55</td><td>—", measures)
        for cash, basis in ((None, "positive_base"), (.3, "both_negative"), (.3, None)):
            now.observations["AAA"] = replace(now.observations["AAA"], growth=cash, basis=basis)
            self.assertNotIn("OCF YoY", comparison("AAA", run))

    def test_future_filing_and_unverified_prices(self):
        from ai_value_scanner.reporting.company_timeline import observe
        from ai_value_scanner.reporting.trend_review import long_summary
        old = sample(prior_session(NEXT))
        d = old.archive.decisions[0]
        p = dict(d.provenance, fundamental_latest_periodic_accession="future",
                 fundamental_latest_periodic_filing_date=NEXT, official_sip_close=100)
        self.assertIsNone(observe(replace(d, provenance=p), True).accession)
        p["fundamental_latest_periodic_filing_date"] = old.date
        self.assertEqual(observe(replace(d, provenance=p), True).accession, "future")
        new = sample(NEXT)
        old.view.closes["AAA"], new.view.closes["AAA"] = 100, 55
        # A two-for-one split would mean +10%, but archived raw closes alone cannot establish it.
        self.assertAlmostEqual(55 / (100 / 2) - 1, .10)
        html = long_summary([new, old])
        self.assertIn("Period return unavailable", html)
        self.assertNotIn("-45.0%", html)
        self.assertIn("Trailing 60D", html)

    def test_timeline_splits_issuer_or_archive_break(self):
        from ai_value_scanner.reporting.trend_review import long_summary
        now = sample(NEXT, formal=True)
        for days in ([now, sample(prior_session(NEXT), cik=2)],
                     [now, None, sample(prior_session(prior_session(NEXT)))]):
            html = long_summary(days).split('<div class="company-history">')[1]
            self.assertIn("Evidence break", html)
            self.assertNotIn("Watch → Daily", html)
            self.assertEqual(html.count("Key events"), 2)

    def test_downside_gap_restates_membership_without_inventing_moves(self):
        from ai_value_scanner.reporting.trend_review import long_summary
        middle = prior_session(NEXT)
        member = {"AAA": "0000000001"}
        for start, gap, end, status in (
            ({}, None, member, "Selected"),
            (member, None, {}, "Not selected"),
            (member, {"AAA": "0000000002"}, member, "Selected"),
        ):
            with self.subTest(gap=gap, status=status):
                days = [sample(date, hot=False) for date in (NEXT, middle, prior_session(middle))]
                for day, screen_status in zip(days, (end, gap, start)):
                    day.downside = screen_status
                html = long_summary(days).split('<div class="company-history">')[1]
                self.assertIn(f"{middle}</td><td>Downside N/A", html)
                self.assertIn(f"{NEXT}</td><td>Downside restored · {status}", html)
                self.assertNotIn("Entered", html)
                self.assertNotIn("Exited", html)
                self.assertFalse(transitions(days)["Downside"])
