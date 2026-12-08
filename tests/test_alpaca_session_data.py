import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Barrier, get_ident
from unittest.mock import Mock, patch

from ai_value_scanner.alpaca_session_data import (
    MarketRequestPacer, ParallelSessionHistory, capture_worker_count, historical_events,
)


class AlpacaSessionDataTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 12, 7, 2, tzinfo=timezone.utc)
        self.end = self.start + timedelta(minutes=10)
        self.client = Mock()
        self.client.data_endpoint = "https://example.invalid"

    def test_follows_pagination_and_retains_known_empty_symbol(self):
        calls = []
        trade = {"t": self.start.isoformat(), "p": 12.5, "s": 15}
        boundary = {"t": self.end.isoformat(), "p": 12.8, "s": 10}
        pages = iter([
            {"trades": {"QQQ": [trade]}, "next_page_token": "next"},
            {"trades": {"QQQ": [boundary]}, "next_page_token": None},
        ])

        def get(endpoint, params):
            calls.append((endpoint, dict(params)))
            return Mock(json=lambda: next(pages))

        self.client._get.side_effect = get
        result = historical_events(self.client, ["QQQ", "MSFT"], kind="trades",
                                   feed="sip", start=self.start, end=self.end)
        self.assertEqual(result, {"QQQ": [trade], "MSFT": []})
        self.assertEqual(calls[0][1]["feed"], "sip")
        self.assertEqual(calls[1][1]["page_token"], "next")

    def test_partial_result_is_not_empty_coverage(self):
        self.client._get.return_value.json.return_value = {"quotes": {}, "next_page_token": "cycle"}
        with self.assertRaisesRegex(ValueError, "pagination token"):
            historical_events(self.client, ["QQQ"], kind="quotes", feed="boats",
                              start=self.start, end=self.end)

    def test_transport_batch_size_preserves_each_symbol_and_restarts_page_cursor(self):
        names = [f"TEST{i:03}" for i in range(101)]
        calls = []

        def get(endpoint, params):
            batch = params["symbols"].split(",")
            calls.append((len(batch), params.get("page_token")))
            if params.get("page_token"):
                return Mock(json=lambda: {"quotes": {s: [{"t": self.start.isoformat()}] for s in batch if s != "TEST050"}})
            return Mock(json=lambda: {"quotes": {}, "next_page_token": "same-token-for-each-batch"})

        self.client._get.side_effect = get
        def read(size):
            return historical_events(self.client, names, kind="quotes", feed="sip",
                                     start=self.start, end=self.end, chunk_size=size)

        result = read(100)
        self.assertEqual(calls, [(100, None), (100, "same-token-for-each-batch"),
                                 (1, None), (1, "same-token-for-each-batch")])
        self.assertEqual(result["TEST050"], [])
        self.assertEqual(result, read(25))

    def test_parallel_clients_are_thread_owned_and_batches_keep_cursor_order(self):
        first_page = Barrier(4, timeout=3)
        opened, closed = [], []
        names = ["AAA", "BBB", "QQQ"]
        payloads = [{"t": self.start.isoformat(), "row": page} for page in (1, 2)]

        @contextmanager
        def open_client():
            owner = get_ident()
            opened.append(owner)
            client = Mock(data_endpoint="https://example.invalid")

            def get(url, params):
                self.assertEqual(get_ident(), owner)
                kind = url.rsplit("/", 1)[-1]
                batch = params["symbols"].split(",")
                last = "page_token" in params
                if not last:
                    first_page.wait()
                return Mock(json=lambda: {
                    kind: {s: [payloads[int(last)]] for s in batch if s != "BBB"},
                    "next_page_token": None if last else "same-token-per-batch",
                })

            client._get.side_effect = get
            try:
                yield client
            finally:
                closed.append(owner)

        with ParallelSessionHistory(open_client, 4) as history:
            result = history.read(reversed(names), feed="sip", start=self.start, end=self.end, chunk_size=2)
        self.assertEqual(len(set(opened)), 4)
        self.assertCountEqual(opened, closed)
        self.assertEqual(list(result), ["quotes", "trades"])
        for rows in result.values():
            self.assertEqual(list(rows), names)
            self.assertEqual(rows, {"AAA": payloads, "BBB": [], "QQQ": payloads})

    def test_parallel_source_error_is_not_empty_coverage(self):
        opened, closed = [], []

        @contextmanager
        def unavailable():
            token = object()
            opened.append(token)
            try:
                yield Mock(data_endpoint="https://example.invalid", _get=Mock(side_effect=OSError("offline")))
            finally:
                closed.append(token)

        with self.assertRaisesRegex(OSError, "offline"), ParallelSessionHistory(unavailable, 2) as history:
            history.read(["AAA", "QQQ"], feed="sip", start=self.start, end=self.end, chunk_size=1)
        self.assertTrue(opened)
        self.assertCountEqual(opened, closed)

    def test_pacer_does_not_catch_up_old_slots_and_workers_are_bounded(self):
        self.assertEqual((capture_worker_count("sip"), capture_worker_count("boats")), (4, 1))
        with self.assertRaisesRegex(ValueError, "between 1 and 4"):
            capture_worker_count("sip", 5)

        current = 0.0
        delays = []

        def overrun(seconds):
            nonlocal current
            delays.append(seconds)
            current += seconds + 2.0

        pacer = MarketRequestPacer(3)
        with patch("ai_value_scanner.alpaca_session_data.time", Mock(monotonic=lambda: current, sleep=overrun)):
            pacer.wait()
            pacer.wait()
            pacer.wait()
        self.assertEqual(len(delays), 2)
        for interval in delays:
            self.assertAlmostEqual(interval, 1 / 3)
