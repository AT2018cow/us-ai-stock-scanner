import unittest
from dataclasses import replace
from datetime import date, timedelta

from ai_value_scanner.session_calendar import Phase, Venue, trading_windows
from ai_value_scanner.session_discovery import Quote, Series, Trade, evaluate_discovery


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
