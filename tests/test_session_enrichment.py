from contextlib import contextmanager
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Lock, get_ident
from unittest.mock import Mock, patch

import requests

from ai_value_scanner.config import ScanConfig
from ai_value_scanner.fundamentals.session_evidence import FilingIssuerMismatch
from ai_value_scanner.scanner import AlpacaClient
from ai_value_scanner.session_enrichment import (
    SessionSecReader, collect_session_sources, read_price_observations, read_session_filings, sec_worker_count,
)
from ai_value_scanner.session_enrichment_cache import CacheObservation, SessionEvidenceCache


class SessionEnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.clock = datetime(2026, 12, 7, 7, tzinfo=timezone.utc)
        self.cache = SessionEvidenceCache(self.root)

    def test_cache_refuses_future_observations_and_never_reads_corrupt_content(self):
        record = CacheObservation.observed({"x": 1, "a": 0}, self.clock)
        binding = {"security_id": "sec-class-1"}
        self.cache.put("daily", "ABC", binding, record)
        cached = self.cache.get("daily", "ABC", binding, cutoff=self.clock, now=self.clock, ttl=timedelta(minutes=1))
        self.assertEqual(list(cached.payload), ["x", "a"])
        self.assertEqual(cached.provenance(), record.provenance())
        self.assertIsNone(self.cache.get("daily", "ABC", binding, cutoff=self.clock-timedelta(seconds=1),
                                         now=self.clock, ttl=timedelta(minutes=1)))
        self.assertIsNone(self.cache.get("daily", "ABC", {"security_id":"other"},
                                         cutoff=self.clock, now=self.clock, ttl=timedelta(minutes=1)))
        self.cache.put("daily", "ABC", binding, CacheObservation.observed({}, self.clock-timedelta(seconds=1)))
        self.assertEqual(self.cache.stats["daily"]["newer_preserved"], 1)
        file, = (self.root / "daily").glob("*.json.gz")
        file.write_bytes(b"corrupt")
        self.assertIsNone(self.cache.get("daily", "ABC", binding, cutoff=self.clock,
                                         now=self.clock, ttl=timedelta(minutes=1)))
        self.assertEqual(self.cache.stats["daily"]["invalid_miss"], 1)

    def test_daily_and_split_cache_follow_security_identity_and_late_volume_regime(self):
        client = Mock(feed="sip", data_endpoint="https://data.alpaca.markets")
        day = date(2026, 12, 7)
        client.get_daily_bars.side_effect = lambda names, *_: {
            name: [{"t": day.isoformat(), "c": 99, "v": 100}] for name in names
        }
        client.get_corporate_action_splits.return_value = {}
        securities = {"ABC": {"security_id": "abc-1"}, "DEF": {"security_id": "def"}}
        early = datetime(2026, 12, 7, 21, 25, tzinfo=timezone.utc)

        def run(when, identities=securities, which=("ABC","QQQ")):
            return read_price_observations(client, names=list(which), securities=identities,
                                           start="2025-12-01", closed_through=day, split_end="2026-12-07",
                                           cutoff=when, now=lambda: when, cache=self.cache)

        cold, _, _ = run(early)
        warm, _, _ = run(early + timedelta(minutes=1))
        self.assertEqual(cold, warm)
        self.assertEqual((client.get_daily_bars.call_count, client.get_corporate_action_splits.call_count), (1, 1))
        run(early + timedelta(minutes=2), {**securities, "ABC": {"security_id": "abc-2"}}, ("ABC","DEF","QQQ"))
        self.assertEqual(client.get_daily_bars.call_args.args[0], ["ABC","DEF"])
        self.assertEqual(client.get_corporate_action_splits.call_args.args[0], ["ABC","DEF"])
        # QQQ's immature-volume entry cannot be reused after its short TTL.
        run(early + timedelta(minutes=4), which=("QQQ",))
        self.assertEqual(client.get_daily_bars.call_count, 3)
        self.assertEqual(client.get_corporate_action_splits.call_count, 2)
        # A just-closed old-phase observation cannot seed the finalized epoch,
        # even if that fetch was within the short TTL at boundary.
        run(datetime(2026, 12, 8, 1, 19, tzinfo=timezone.utc), which=("QQQ",))
        run(datetime(2026, 12, 8, 1, 20, tzinfo=timezone.utc), which=("QQQ",))
        self.assertEqual(client.get_daily_bars.call_count, 5)

    def test_bad_split_and_missing_completed_bars_do_not_get_cached_as_coverage(self):
        client = Mock(feed="sip", data_endpoint="https://data.alpaca.markets")
        client.get_daily_bars.return_value = {"ABC": [{"t":"2026-12-03", "c":99}]}

        def bad_splits(*args, **kwargs):
            kwargs["invalid_events"]["ABC"] = [""]
            self.assertTrue(kwargs["strict_response"])
            return {}
        client.get_corporate_action_splits.side_effect = bad_splits
        for offset in (0, 1):
            stamp = self.clock + timedelta(minutes=offset)
            _, _, invalid = read_price_observations(
                client, names=["ABC"], securities={"ABC": {"security_id": "abc"}},
                start="2025-12-01", closed_through=date(2026, 12, 4), split_end="2026-12-07",
                cutoff=stamp, now=lambda: stamp, cache=self.cache,
            )
            self.assertIn("ABC", invalid)
        self.assertEqual((client.get_daily_bars.call_count, client.get_corporate_action_splits.call_count), (2, 2))
        self.assertEqual(sum(counts["writes"] for counts in self.cache.stats.values()), 0)

    def test_early_only_names_get_split_evidence_without_daily_bar_fetch(self):
        client = Mock(feed="sip", data_endpoint="https://data.alpaca.markets")
        client.get_daily_bars.return_value = {}
        client.get_corporate_action_splits.return_value = {"EARLY": [("2026-12-04", 2.0)]}
        daily, splits, invalid = read_price_observations(
            client, names=["QQQ"], split_only_names=["EARLY"], securities={"EARLY": {"security_id": "shares-1"}},
            start="2026-12-01", closed_through=date(2026, 12, 4), split_end="2026-12-07", cutoff=self.clock,
        )
        self.assertEqual(client.get_daily_bars.call_args.args[0], ["QQQ"])
        self.assertEqual(client.get_corporate_action_splits.call_args.args[0], ["QQQ", "EARLY"])
        self.assertNotIn("EARLY", daily)
        self.assertEqual(splits["EARLY"].payload, [("2026-12-04", 2.0)])
        self.assertEqual(invalid, {})

    def test_split_provider_validation_does_not_depend_on_enrichment_cache(self):
        client = Mock(feed="sip", data_endpoint="https://data.alpaca.markets")
        client.get_daily_bars.return_value = {"ABC": [{"t": "2026-12-04", "c": 99, "v": 100}]}
        client.get_corporate_action_splits = AlpacaClient.get_corporate_action_splits.__get__(client, AlpacaClient)

        def run(cache):
            return read_price_observations(
                client, names=["ABC"], securities={"ABC": {"security_id": "abc"}},
                start="2025-12-01", closed_through=date(2026, 12, 4), split_end="2026-12-07",
                cutoff=self.clock, now=lambda: self.clock, cache=cache,
            )

        for payload, error in (({"message": "not a corporate-action response"}, "invalid split action response"),
                               ({"corporate_actions": {}, "next_page_token": 0}, "invalid split action pagination")):
            for cache in (None, self.cache):
                with self.subTest(cache=cache is not None, error=error):
                    client._get.return_value.json.return_value = payload
                    with self.assertRaisesRegex(ValueError, error):
                        run(cache)
        self.assertEqual(self.cache.stats.get("splits", {}).get("writes", 0), 0)
        for index, events in enumerate(([], [{"symbol": "ABC", "ex_date": "2026-12-04", "old_rate": 1, "new_rate": 4}])):
            client._get.return_value.json.return_value = {"corporate_actions": {"forward_splits": events}}
            cache = SessionEvidenceCache(self.root / f"valid-{index}")
            _, cold, cold_invalid = run(None)
            _, cached, cache_invalid = run(cache)
            self.assertEqual(cold_invalid, cache_invalid)
            self.assertEqual(cold["ABC"].payload, cached["ABC"].payload)
            self.assertEqual(cold["ABC"].payload, [("2026-12-04", 0.25)] if events else [])

    def test_sec_poll_detects_new_filing_and_does_not_cache_incomplete_or_wrong_issuer(self):
        provider = Mock()
        current = self.clock
        accepted = {"old": (current - timedelta(days=30)).isoformat()}
        accounting_availability = {"accn": "old"}
        fetch_log = []

        def fetch(url, **kwargs):
            if "/submissions/" in url:
                fetch_log.append("submissions")
                payload = {"cik": "123", "filings": {"recent": {
                    "accessionNumber": list(accepted), "acceptanceDateTime": list(accepted.values()),
                    "form": ["10-Q"]*len(accepted),
                }}}
            else:
                fetch_log.append("companyfacts")
                payload = {"cik": "123", "facts": accounting_availability.copy()}
            return Mock(json=Mock(return_value=payload))
        provider.get.side_effect = fetch

        def filing(cfg=None):
            reader = SessionSecReader(provider, Mock(), "test-agent", cutoff=current, now=lambda: current, cache=self.cache)
            return reader.filing("ABC", "123", cfg or ScanConfig())

        def reconstruction(symbol, cik, config, *, cutoff, submissions, companyfacts):
            recent = submissions["filings"]["recent"]
            newest = recent["accessionNumber"][-1]
            return {"accession": newest} if companyfacts["facts"]["accn"] == newest else None

        with patch("ai_value_scanner.session_enrichment.reconstruct_session_filing", side_effect=reconstruction):
            self.assertEqual(filing()["accession"], "old")
            current += timedelta(minutes=1)
            self.assertEqual(filing()["accession"], "old")
            self.assertEqual(fetch_log, ["submissions", "companyfacts"])
            current += timedelta(minutes=4)
            self.assertEqual(filing()["accession"], "old")
            self.assertEqual(fetch_log[-1], "submissions")
            current += timedelta(minutes=5)
            accepted["new"] = (current - timedelta(seconds=1)).isoformat()
            self.assertIsNone(filing())  # Submissions changed but facts are not in sync.
            self.assertEqual(fetch_log[-2:], ["submissions", "companyfacts"])
            self.assertEqual(self.cache.stats["companyfacts"]["writes"], 1)
            current += timedelta(minutes=1)
            accounting_availability["accn"] = "new"
            self.assertEqual(filing()["accession"], "new")
            self.assertEqual(fetch_log[-1], "companyfacts")
            self.assertEqual(self.cache.stats["companyfacts"]["writes"], 2)
            current += timedelta(minutes=5)
            provider.get.side_effect = requests.ConnectionError("provider unavailable")
            with self.assertRaises(requests.ConnectionError):
                filing()
            provider.get.side_effect = lambda *_a, **_k: Mock(json=Mock(return_value={"cik":"999"}))
            with self.assertRaises(FilingIssuerMismatch):
                filing()
            self.assertEqual(self.cache.stats["submissions"]["writes"], 3)

    def test_parallel_filings_match_serial_preserve_order_and_coalesce_share_classes(self):
        tickers = {"ZZZ": "123", "BAD": "999", "ZZZ.A": "0000000123", "AAA": "321", "BAD.A": "999"}
        config = ScanConfig()
        logs = []
        lock = Lock()
        rendezvous = Barrier(2, timeout=4)

        def scope(parallel):
            @contextmanager
            def open_session():
                owner = get_ident()

                def respond(url, **kwargs):
                    self.assertEqual(get_ident(), owner)
                    self.assertFalse(kwargs["allow_redirects"])
                    cik = url.split("CIK")[-1].split(".")[0]
                    kind = "submissions" if "/submissions/" in url else "facts"
                    with lock:
                        logs.append((cik, kind, owner))
                    if parallel and kind == "submissions" and cik in ("0000000123", "0000000999"):
                        rendezvous.wait()
                    if kind == "facts" and cik == "0000000999":
                        return Mock(status_code=404, raise_for_status=Mock(side_effect=requests.HTTPError("missing")))
                    payload = {"cik": cik, "filings": {"recent": {"accessionNumber": [cik],
                               "acceptanceDateTime": [(self.clock - timedelta(days=1)).isoformat()]}}}
                    return Mock(status_code=200, json=Mock(return_value=payload))

                yield Mock(get=Mock(side_effect=respond))
            return open_session

        def reconstruct(symbol, cik, config, **kwargs):
            return {"accession": cik, "symbol": symbol}

        def run(workers):
            cache = SessionEvidenceCache(self.root / f"workers-{workers}")
            result, errors = read_session_filings(tickers, config, cutoff=self.clock, user_agent="test-agent",
                                                  workers=workers, allow_partial=True, cache=cache,
                                                  open_session=scope(workers > 1), now=lambda: self.clock)
            self.assertEqual(list(result), ["ZZZ", "ZZZ.A", "AAA"])
            self.assertEqual(errors, {"BAD": "HTTPError", "BAD.A": "HTTPError"})
            self.assertEqual(cache.stats["submissions"]["writes"], 3)
            self.assertEqual(cache.stats["companyfacts"]["writes"], 2)
            self.assertEqual([kind for cik, kind, _ in logs if cik == "0000000999"], ["submissions", "facts"])
            return result, errors

        with patch("ai_value_scanner.session_enrichment.reconstruct_session_filing", side_effect=reconstruct), patch(
            "ai_value_scanner.session_enrichment.MarketRequestPacer",
        ) as pace:
            serial = run(1)
            logs.clear()
            self.assertEqual(run(2), serial)
            pace.assert_called_with(3)
        self.assertEqual(len({owner for _, _, owner in logs}), 2)

    def test_sec_refusal_stops_new_http_but_ordinary_404_does_not(self):
        @contextmanager
        def scope():
            yield session

        session = Mock()
        limited = Mock(status_code=429, raise_for_status=Mock(side_effect=requests.HTTPError("429")))
        session.get.return_value = limited
        with patch("ai_value_scanner.session_enrichment.MarketRequestPacer"):
            filings, failed = read_session_filings({"A": "1", "B": "2", "C": "3"}, ScanConfig(),
                                                     cutoff=self.clock, user_agent="test-agent", workers=1,
                                                     allow_partial=True, open_session=scope)
        self.assertEqual(filings, {})
        self.assertEqual(failed, {"A": "HTTPError", "B": "SecProviderHalted", "C": "SecProviderHalted"})
        self.assertEqual(session.get.call_count, 1)
        self.assertEqual((sec_worker_count(live_sip=True), sec_worker_count()), (4, 1))
        with self.assertRaisesRegex(ValueError, "between 1 and 4"):
            sec_worker_count(5)

    def test_price_and_filing_sources_overlap_only_when_requested(self):
        started = []
        gate = Barrier(2, timeout=3)

        def prices():
            started.append("price")
            gate.wait()
            return {"price": 42}

        def filings(halt):
            started.append("sec")
            gate.wait()
            self.assertFalse(halt.is_set())
            return {"filing": 123}

        a, b, stats = collect_session_sources(prices, filings, overlap=True)
        self.assertEqual((a, b), ({"price": 42}, {"filing": 123}))
        self.assertCountEqual(started, ["price", "sec"])
        self.assertTrue(stats["sources_overlap"])
        self.assertGreaterEqual(stats["price_wall_seconds"], 0)
        self.assertGreaterEqual(stats["sec_wall_seconds"], 0)

        started.clear()
        serial = collect_session_sources(lambda: started.append("price"), lambda halt: started.append("sec"),
                                         overlap=False)
        self.assertEqual(started, ["price", "sec"])
        self.assertFalse(serial[-1]["sources_overlap"])

    def test_price_failure_halts_peer_source_and_does_not_return_partial_results(self):
        gate = Barrier(2, timeout=3)
        stopped = []

        def prices():
            gate.wait()
            raise OSError("price provider missing")

        def filings(halt):
            gate.wait()
            self.assertTrue(halt.wait(timeout=3))
            stopped.append(True)
            return {"filing": "partial"}

        with self.assertRaisesRegex(OSError, "price provider missing"):
            collect_session_sources(prices, filings, overlap=True)
        self.assertEqual(stopped, [True])
