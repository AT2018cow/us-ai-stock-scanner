import json
import unittest
from datetime import date, datetime, timezone

from ai_value_scanner.market_calendar import NYSE_TZ
from ai_value_scanner.session_calendar import Phase, Venue, session_clock


def et(value):
    return datetime.fromisoformat(value).replace(tzinfo=NYSE_TZ)


class SessionCalendarTests(unittest.TestCase):
    def test_enum_keeps_wire_and_path_values_on_supported_python(self):
        self.assertEqual(str(Phase.OVERNIGHT), "overnight")
        self.assertEqual(f"now_{Phase.PRE_MARKET}", "now_pre_market")
        self.assertEqual(f"{Venue.NYSE_ARCA:>12}", "   nyse_arca")
        self.assertEqual(json.dumps({"phase": Phase.POST_MARKET, Venue.BOATS: 1}),
                         '{"phase": "post_market", "boats": 1}')
        self.assertEqual({Phase.REGULAR: 1}["regular"], 1)

    def test_launch_and_midnight_trade_date(self):
        for value in ("2026-12-06T21:00", "2026-12-07T00:00", "2026-12-07T03:54:59"):
            with self.subTest(value=value):
                clock = session_clock(et(value), Venue.NASDAQ)
                self.assertEqual(clock.phase, Phase.OVERNIGHT)
                self.assertEqual(clock.window.trade_date, date(2026, 12, 7))
                self.assertEqual(clock.regular_close_date, date(2026, 12, 4))
        self.assertEqual(session_clock(et("2026-11-29T21:30"), Venue.NASDAQ).phase, Phase.CLOSED)
        self.assertEqual(session_clock(et("2026-12-06T20:59:59"), Venue.NASDAQ).phase, Phase.CLOSED)

    def test_venue_handoff_and_maintenance(self):
        self.assertEqual(session_clock(et("2026-12-07T03:55"), Venue.NASDAQ).phase, Phase.CLOSED)
        self.assertEqual(session_clock(et("2026-12-07T03:55"), Venue.NYSE_ARCA).phase, Phase.OVERNIGHT)
        self.assertEqual(session_clock(et("2026-12-07T04:00"), Venue.NASDAQ).phase, Phase.PRE_MARKET)
        self.assertEqual(session_clock(et("2026-12-07T09:30"), Venue.NASDAQ).phase, Phase.REGULAR)
        clock = session_clock(et("2026-12-07T16:00"), Venue.NASDAQ)
        self.assertEqual(clock.phase, Phase.POST_MARKET)
        self.assertEqual(clock.regular_close_date, date(2026, 12, 7))
        self.assertEqual(session_clock(et("2026-12-07T20:00"), Venue.NASDAQ).phase, Phase.MAINTENANCE)
        self.assertEqual(session_clock(et("2026-12-07T20:00"), Venue.BOATS).phase, Phase.OVERNIGHT)
        self.assertEqual(session_clock(et("2026-12-11T21:00"), Venue.NYSE_ARCA).phase, Phase.CLOSED)

    def test_early_close_holiday_and_dst(self):
        self.assertEqual(session_clock(et("2026-12-24T13:00"), Venue.NYSE_ARCA).phase, Phase.POST_MARKET)
        self.assertEqual(session_clock(et("2026-12-24T17:00"), Venue.NYSE_ARCA).phase, Phase.CLOSED)
        self.assertEqual(session_clock(et("2026-12-24T21:00"), Venue.NYSE_ARCA).phase, Phase.CLOSED)
        self.assertEqual(session_clock(et("2027-01-18T21:00"), Venue.NYSE_ARCA).phase, Phase.OVERNIGHT)
        before = session_clock(et("2027-03-07T21:30"), Venue.NYSE_ARCA).window
        after = session_clock(et("2027-03-14T21:30"), Venue.NYSE_ARCA).window
        self.assertEqual(before.start, datetime(2027, 3, 8, 2, tzinfo=timezone.utc))
        self.assertEqual(after.start, datetime(2027, 3, 15, 1, tzinfo=timezone.utc))

    def test_naive_clock_fails(self):
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            session_clock(datetime(2026, 12, 7), Venue.NASDAQ)
