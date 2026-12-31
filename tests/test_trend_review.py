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
        self.assertEqual(len(dates), 20)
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
