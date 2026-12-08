import unittest
from dataclasses import replace
from datetime import date, timedelta

from ai_value_scanner.session_calendar import Phase, Venue, trading_windows
from ai_value_scanner.session_discovery import (
    DiscoveryResult, GapReference, Quote, Series, Trade, evaluate_discovery, merge_discovery, opening_gap,
)


class SessionDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.window = next(w for w in trading_windows(date(2026, 12, 7), Venue.NYSE_ARCA)
                           if w.phase == Phase.OVERNIGHT)
        self.start = self.window.start
        self.cutoff = self.start + timedelta(minutes=10)
        self.delay = timedelta(minutes=15)
        self.stock = Series("sip", (self.quote(2, 100), self.quote(290, 102), self.quote(590, 102.5)),
                            (self.trade(30, "a"), self.trade(320, "b")), True, True)
        self.bench = Series("sip", (self.quote(1, 100), self.quote(292, 100.2), self.quote(589, 100.3)),
                            price_basis_verified=True)

    def quote(self, seconds, price):
        event = self.start + timedelta(seconds=seconds)
        return Quote(event, event + self.delay, price - 0.04, price + 0.04, 50, 50)

    def trade(self, seconds, identity):
        event = self.start + timedelta(seconds=seconds)
        return Trade(identity, event, event + self.delay, 100, 400)

    def run_signal(self, *, stock=None, bench=None, history=()):
        return evaluate_discovery(stock or self.stock, bench or self.bench, window=self.window,
                                  cutoff=self.cutoff, available_at=self.cutoff + self.delay,
                                  historical_dollars=history, reference_close=98)

    def test_two_windows_with_known_comparable_volume(self):
        result = self.run_signal(history=[40_000] * 10)
        self.assertEqual((result.state, result.direction), ("confirmed", "up"))
        self.assertAlmostEqual(result.excess, 0.022)
        self.assertAlmostEqual(result.phase_return, 0.025)
        self.assertAlmostEqual(result.close_return, 102.5 / 98 - 1)
        self.assertEqual((result.dollars, result.volume_multiple), (80_000, 2.0))

    def test_history_missing_is_separate_from_failing_volume_gate(self):
        self.assertEqual(self.run_signal(history=[40_000] * 9 + [None]).state, "research_lead")
        self.assertEqual(self.run_signal(history=[0] * 10).state, "research_lead")
        self.assertEqual(self.run_signal(history=[60_000] * 10).reason, "relative_volume_gate")

    def test_late_and_boundary_events_cannot_establish_signal(self):
        too_late = replace(self.stock.trades[0], available_at=self.cutoff + self.delay)
        stock = replace(self.stock, trades=(too_late, self.stock.trades[1]))
        self.assertEqual(self.run_signal(stock=stock).reason, "one_window_without_trades")
        on_boundary = self.trade(300, "edge")
        stock = replace(stock, trades=(on_boundary, self.stock.trades[1]))
        self.assertEqual(self.run_signal(stock=stock).reason, "one_window_without_trades")

    def test_sources_crossed_quotes_and_unverified_prices_fail(self):
        self.assertEqual(self.run_signal(bench=replace(self.bench, feed="boats")).reason, "benchmark_feed_mismatch")
        self.assertEqual(self.run_signal(stock=replace(self.stock, price_basis_verified=False)).reason,
                         "price_basis_unverified")
        crossed = replace(self.stock.quotes[-1], bid=110)
        stock = replace(self.stock, quotes=(*self.stock.quotes[:-1], crossed))
        self.assertEqual(self.run_signal(stock=stock).reason, "bid_ask_missing_stale_or_unsynchronized")

    def test_trade_duplicates_do_not_change_dollar_volume(self):
        stock = replace(self.stock, trades=(*self.stock.trades, self.stock.trades[-1]))
        self.assertEqual(self.run_signal(stock=stock).dollars, 80_000)
        conflict = replace(self.stock.trades[-1], shares=500)
        stock = replace(self.stock, trades=(*self.stock.trades, conflict))
        self.assertEqual(self.run_signal(stock=stock).reason, "trade_evidence_conflict")

    def test_gap_and_within_phase_move_are_independent(self):
        prior = GapReference(self.quote(-3601, 100), self.quote(-3601, 100), "adjacent_phase_end", "0" * 64)
        flat_benchmark = replace(self.bench, quotes=tuple(self.quote(i, 100) for i in (1, 292, 589)))
        for opening_price, late_price, expected in ((108, 108, "confirmed"), (100, 108, "no_signal"),
                                                   (92, 92, "confirmed")):
            stock = replace(self.stock, quotes=(self.quote(2, opening_price), self.quote(290, late_price),
                                                self.quote(590, late_price)))
            gap = opening_gap(stock, flat_benchmark, window=self.window,
                              first_available_at=self.cutoff + self.delay - timedelta(minutes=5), reference=prior)
            assert gap is not None
            original = self.run_signal(stock=stock, bench=flat_benchmark, history=[40_000] * 10)
            result = evaluate_discovery(stock, flat_benchmark, window=self.window, cutoff=self.cutoff,
                                        available_at=self.cutoff + self.delay, gap=gap,
                                        historical_dollars=[40_000] * 10)
            self.assertEqual(result.state, expected)
            self.assertEqual(original.state, "confirmed" if opening_price == 100 else "no_signal")
            if opening_price != 100:
                self.assertEqual(gap.first_window_state, "pending_second_window")
                self.assertEqual(result.direction, "up" if opening_price > 100 else "down")
                self.assertEqual(result.phase_return, 0)
                thin_history = evaluate_discovery(stock, flat_benchmark, window=self.window, cutoff=self.cutoff,
                                                  available_at=self.cutoff + self.delay, gap=gap,
                                                  historical_dollars=[40_000] * 9)
                self.assertEqual(thin_history.state, "research_lead")

    def test_gap_rejects_unverified_share_basis_and_late_anchor(self):
        anchor = self.quote(-60, 100)
        first_available = self.cutoff + self.delay - timedelta(minutes=5)
        prior = GapReference(anchor, anchor, "adjacent_phase_end", "0" * 64)
        self.assertIsNone(opening_gap(replace(self.stock, price_basis_verified=False), self.bench,
                                      window=self.window, first_available_at=first_available, reference=prior))
        late = replace(prior, benchmark=replace(anchor, available_at=first_available + timedelta(seconds=1)))
        self.assertIsNone(opening_gap(self.stock, self.bench, window=self.window,
                                      first_available_at=first_available, reference=late))

    def test_merge_deduplicates_equal_direction_and_surfaces_conflict(self):
        phase = DiscoveryResult("research_lead", "phase", "up")
        gap = DiscoveryResult("confirmed", "gap", "up")
        self.assertIs(merge_discovery(phase, gap), gap)
        conflict = merge_discovery(phase, replace(gap, direction="down"))
        self.assertEqual((conflict.state, conflict.reason), ("no_signal", "discovery_direction_conflict"))

    def test_opening_qqq_spread_does_not_create_a_false_relative_move(self):
        first = self.quote(1, 620)
        wide = replace(first, bid=555, ask=684)
        stock = replace(self.stock, quotes=tuple(self.quote(i, 100) for i in (2, 290, 590)))
        qqq = replace(self.bench, quotes=(wide, *(self.quote(i, 645) for i in (3, 292, 589))))
        self.assertEqual(self.run_signal(stock=stock, bench=qqq, history=[40_000] * 10).direction, "down")
        robust = evaluate_discovery(stock, qqq, window=self.window, cutoff=self.cutoff,
                                    available_at=self.cutoff + self.delay, historical_dollars=[40_000] * 10,
                                    verify_benchmark_spread=True)
        self.assertEqual((robust.state, robust.reason), ("no_signal", "two_window_excess_gate"))
