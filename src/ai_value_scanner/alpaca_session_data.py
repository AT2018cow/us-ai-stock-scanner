"""Explicit Alpaca quote and trade history. No implicit feed or cache fallback."""

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, local
import time
from typing import Any, Callable, ContextManager, Literal

HISTORICAL_FEEDS = {"sip", "iex", "boats"}
HISTORY_PAGE_SIZE = 10_000
MAX_CAPTURE_WORKERS = 4


def capture_worker_count(feed: str, override: int | None = None) -> int:
    value = (4 if feed == "sip" else 1) if override is None else override
    if type(value) is not int or not 1 <= value <= MAX_CAPTURE_WORKERS:
        raise ValueError(f"capture workers must be between 1 and {MAX_CAPTURE_WORKERS}")
    return value


class MarketRequestPacer:
    """Grant actual starts at one shared rate, without reserving overdue slots."""

    def __init__(self, per_second: int, monitor=None):
        if per_second <= 0:
            raise ValueError("market request rate must be positive")
        self.interval = 1 / per_second
        self.monitor = monitor
        self._lock = Lock()
        self._next = 0.0

    def wait(self) -> None:
        began = time.monotonic()
        with self._lock:
            wait = self._next - time.monotonic()
            while wait > 0:
                time.sleep(wait)
                wait = self._next - time.monotonic()
            granted = time.monotonic()
            self._next = granted + self.interval
        if self.monitor and granted - began >= 0.001:
            self.monitor.record_limiter_wait("alpaca", granted - began)


def historical_events(
    client, symbols: Iterable[str], *, kind: Literal["quotes", "trades"],
    feed: str, start: datetime, end: datetime, chunk_size: int = 25,
) -> dict[str, list[dict[str, Any]]]:
    """Read complete half-open [start, end) samples, including empty symbols."""
    if (kind not in {"quotes", "trades"} or feed not in HISTORICAL_FEEDS
            or start.utcoffset() is None or end.utcoffset() is None
            or start >= end or chunk_size <= 0):
        raise ValueError("invalid quote or trade history request")
    ordered = sorted({symbol.strip().upper() for symbol in symbols if symbol.strip()})
    result: dict[str, list[dict[str, Any]]] = {symbol: [] for symbol in ordered}
    for offset in range(0, len(ordered), chunk_size):
        batch = ordered[offset:offset + chunk_size]
        params = {
            "symbols": ",".join(batch), "feed": feed, "sort": "asc",
            "start": start.astimezone(timezone.utc).isoformat(),
            "end": end.astimezone(timezone.utc).isoformat(),
            "limit": HISTORY_PAGE_SIZE,
        }
        seen_tokens = set()
        while True:
            response = client._get(f"{client.data_endpoint}/v2/stocks/{kind}", params=params)
            payload = response.json()
            page = payload.get(kind) if isinstance(payload, dict) else None
            if not isinstance(page, dict) or any(symbol not in batch for symbol in page):
                raise ValueError(f"unexpected Alpaca {kind} payload")
            for symbol, rows in page.items():
                if not isinstance(rows, list):
                    raise ValueError(f"unexpected Alpaca {kind} rows for {symbol}")
                for row in rows:
                    timestamp = row.get("t") if isinstance(row, dict) else None
                    if not isinstance(timestamp, str):
                        raise ValueError(f"missing Alpaca {kind} timestamp for {symbol}")
                    stamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                    if stamp.utcoffset() is None:
                        raise ValueError(f"missing Alpaca {kind} timezone for {symbol}")
                    if start <= stamp < end:
                        result[symbol].append(row)
            token = payload.get("next_page_token")
            if token is None:
                break
            if not isinstance(token, str) or not token or token in seen_tokens:
                raise ValueError(f"invalid Alpaca {kind} pagination token")
            seen_tokens.add(token)
            params["page_token"] = token
    return result


class ParallelSessionHistory:
    """Fetch independent endpoint/batch jobs, with one HTTP client per thread.

    The client scopes must share the *same* request pacer for the whole task.
    A result is all-or-nothing, and a paginated batch stays on one client.
    """

    def __init__(self, open_client: Callable[[], ContextManager], workers: int):
        self._open_client = open_client
        self._workers = capture_worker_count("sip", workers)
        self._clients = local()
        self._creation = Lock()
        self._contexts = ExitStack()
        self._pool: ThreadPoolExecutor | None = None

    @property
    def workers(self) -> int:
        return self._workers

    def __enter__(self):
        if self._pool is not None:
            raise RuntimeError("history reader is already running")
        self._pool = ThreadPoolExecutor(max_workers=self._workers, thread_name_prefix="session-market")
        return self

    def __exit__(self, exc_type, exc, traceback):
        try:
            self._pool.shutdown(wait=True, cancel_futures=True)
        finally:
            self._pool = None
            self._contexts.close()
            self._clients = local()

    def _read(self, batch, *, kind, feed, start, end, chunk_size):
        if not hasattr(self._clients, "client"):
            with self._creation:
                self._clients.client = self._contexts.enter_context(self._open_client())
        return historical_events(self._clients.client, batch, kind=kind, feed=feed, start=start, end=end,
                                 chunk_size=chunk_size)

    def read(self, symbols: Iterable[str], *, feed: str, start: datetime, end: datetime,
             chunk_size: int) -> dict[str, dict[str, list[dict[str, Any]]]]:
        if self._pool is None or chunk_size <= 0:
            raise ValueError("history worker context and positive batch size are required")
        ordered = sorted({symbol.strip().upper() for symbol in symbols if symbol.strip()})
        kinds = ("quotes", "trades")
        if self._workers == 1:
            return {kind: self._read(ordered, kind=kind, feed=feed, start=start, end=end, chunk_size=chunk_size)
                    for kind in kinds}
        result = {kind: {symbol: [] for symbol in ordered} for kind in kinds}
        pending = {}
        try:
            for i in range(0, len(ordered), chunk_size):
                for kind in kinds:
                    task = self._pool.submit(self._read, ordered[i:i + chunk_size], kind=kind, feed=feed,
                                             start=start, end=end, chunk_size=chunk_size)
                    pending[task] = kind
            for current in as_completed(pending):
                result[pending[current]].update(current.result())
        except BaseException:
            for task in pending:
                task.cancel()
            raise
        return result


@contextmanager
def open_capture_history(data_endpoint: str, api_key: str, api_secret: str, *, feed: str, workers: int, monitor=None):
    """Isolate sessions, but share pace and observability across the operation."""
    import requests
    from .scanner import AlpacaClient

    pacer = MarketRequestPacer(3, monitor)

    @contextmanager
    def open_client():
        with TemporaryDirectory() as cache, requests.Session() as session:
            yield AlpacaClient(session, data_endpoint, data_endpoint, api_key, api_secret, feed, 25, pacer,
                               Path(cache), False, 0, 0, 0, monitor=monitor)

    with ParallelSessionHistory(open_client, workers) as history:
        yield history
