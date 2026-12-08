import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from ai_value_scanner.config import ScanConfig
from ai_value_scanner.fundamentals.session_evidence import reconstruct_session_filing


class SessionFundamentalsTests(unittest.TestCase):
    def test_same_date_future_filing_and_fact_are_filtered_by_acceptance_time(self):
        submissions = {"cik": 42, "filings": {"recent": {
            "accessionNumber": ["late", "prior"], "form": ["10-Q", "10-K"],
            "filingDate": ["2026-12-07", "2026-12-07"],
            "reportDate": ["2026-09-30", "2026-06-30"],
            "acceptanceDateTime": ["2026-12-07T14:00:00Z", "2026-12-07T01:00:00Z"],
        }}}
        facts = {"cik": 42, "facts": {"us-gaap": {"Revenue": {"units": {"USD": [
            {"accn": "late", "val": 350},
            {"accn": "prior", "val": 100},
            {"accn": "unknown", "val": 150},
        ]}}}}}
        cutoff = datetime(2026, 12, 7, 2, tzinfo=timezone.utc)
        with patch("ai_value_scanner.fundamentals.session_evidence.compute_one_fundamental",
                   return_value={"fundamental_facts_cover_latest_periodic": True}) as parser:
            output = reconstruct_session_filing("ABC", "42", ScanConfig(), cutoff=cutoff,
                                                submissions=submissions, companyfacts=facts)
        self.assertEqual(output["accession"], "prior")
        self.assertEqual(output["available_at_utc"], "2026-12-07T01:00:00+00:00")
        _, _, _, filtered_submissions, filtered_facts = parser.call_args.args
        self.assertEqual(filtered_submissions["filings"]["recent"]["accessionNumber"], ["prior"])
        self.assertEqual(filtered_facts["facts"]["us-gaap"]["Revenue"]["units"]["USD"],
                         [{"accn": "prior", "val": 100}])
        self.assertFalse(parser.call_args.kwargs["allow_edgartools_fallback"])
        self.assertEqual(len(facts["facts"]["us-gaap"]["Revenue"]["units"]["USD"]), 3)
