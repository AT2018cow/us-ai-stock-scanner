import unittest
from datetime import datetime, timezone

from ai_value_scanner.session_universe import freeze_listed_universe, parse_symbol_directory


class SessionUniverseTests(unittest.TestCase):
    def test_reconciles_common_stock_without_theme_or_security_class_guessing(self):
        listings = parse_symbol_directory(
            "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\n"
            "NEW|Known Inc. - Class A Common Stock|Q|N|N|100|N|N\n"
            "OLD|Known Inc. - Class B Common Stock|Q|N|N|100|N|N\n"
            "NEW.W|Known Inc. - Warrants to Purchase Common Stock|Q|N|N|100|N|N\n"
            "FUND|Equity Basket|Q|N|N|100|Y|N\n"
            "File Creation Time: 1206202621:00|||||||\n", nasdaq=True,
        )
        now = datetime(2026, 12, 7, tzinfo=timezone.utc)
        def stock(name):
            return {"id": name, "symbol": name, "class": "us_equity", "status": "active",
                    "tradable": True, "exchange": "NASDAQ", "attributes": ["overnight_tradable"]}
        assets = [stock(s) for s in ("NEW", "OLD", "FUND", "NEW.W")]
        mapping = [{"symbol": s, "cik": "22"} for s in ("NEW", "OLD", "FUND", "NEW.W")]
        universe = freeze_listed_universe(listings, mapping, assets, observed_at=now,
                                          source_hashes={"file": "abc"}, watchlist=[
                                              {"symbol": "OLD", "bucket": "core_ai", "etfs": "AIQ", "enabled": "1"},
                                          ])
        self.assertEqual(set(universe["symbols"]), {"NEW", "OLD"})
        self.assertEqual(universe["symbols"]["NEW"]["theme_memberships"], [])
        self.assertNotEqual(universe["symbols"]["NEW"]["security_id"], universe["symbols"]["OLD"]["security_id"])
        self.assertIs(universe["symbols"]["NEW"]["overnight_tradable"], True)
        self.assertEqual(universe["symbols"]["OLD"]["cik"], universe["symbols"]["NEW"]["cik"])
        self.assertEqual(universe["excluded"], {"FUND": "fund_or_test_issue", "NEW.W": "ordinary_share_class_unverified"})
        conflicted = freeze_listed_universe(listings, [*mapping, {"symbol": "NEW", "cik": "23"}], assets,
                                            observed_at=now, source_hashes={})
        self.assertEqual(conflicted["excluded"]["NEW"], "sec_issuer_ambiguous")

    def test_partial_directory_does_not_publish(self):
        with self.assertRaisesRegex(ValueError, "footer"):
            parse_symbol_directory(
                "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\n"
                "NEW|Known Inc. - Common Stock|Q|N|N|100|N|N\n", nasdaq=True,
            )
