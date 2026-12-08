import unittest
from datetime import date, datetime

import pandas as pd

from ai_value_scanner.session_context import _risk_card, session_short_research


class SessionContextTests(unittest.TestCase):
    def test_open_requires_sip_trade_evidence_before_quote_and_report(self):
        phase_day = date(2026, 12, 4)
        quote = {"price": 102, "event_at_utc": "2026-12-04T14:31:00+00:00"}
        context = {"session": "2026-12-03", "close": 100, "patterns": {
            "trend": {"state": {"stop": 95, "status": "confirmed", "resistance": {"price": 110}}},
        }}
        opening = {"feed": "sip", "source": "test opening cross", "kind": "opening_trade",
                   "event_at_utc": "2026-12-04T14:30:01+00:00", "available_at_utc": "2026-12-04T14:50:01+00:00",
                   "price": 101}

        def check(evidence):
            return _risk_card(context, quote, [], session=phase_day, phase="regular", feed="sip",
                              actual_open=evidence, available=datetime.fromisoformat("2026-12-04T14:51:00+00:00"))

        verified = check(opening)
        self.assertAlmostEqual(verified["quote_vs_completed_close"], 0.02)
        self.assertEqual(verified["regular_open_price"], 101)
        self.assertEqual(verified["patterns"]["trend"]["risk"], 7)
        for changes in ({"feed": "iex"}, {"kind": "first_quote"}, {"event_at_utc": "malformed"},
                        {"event_at_utc": "2026-12-04T14:32:00+00:00"},
                        {"available_at_utc": "2026-12-04T14:51:01+00:00"}):
            self.assertIsNone(check({**opening, **changes})["regular_open_evidence"])

    def test_noncomparable_downside_inputs_have_distinct_reasons(self):
        short = session_short_research(pd.DataFrame(), enabled=True, adjusted=True, full_market_frame=False,
                                       signal_date="2026-12-04", feed="boats")
        self.assertEqual(short.status, "unavailable")
        self.assertIn("SESSION_SHORT_REQUIRES_SIP", short.reason_codes)
        self.assertIn("SESSION_PEER_CROSS_SECTION_INCOMPLETE", short.reason_codes)
