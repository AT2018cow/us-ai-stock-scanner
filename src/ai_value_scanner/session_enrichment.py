"""Incremental source reads for cutoff-bound session cross-sections."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from threading import Event
from time import perf_counter
from typing import Callable, ContextManager

import requests

from .alpaca_session_data import MarketRequestPacer
from .decision.review import issuer_cik
from .fundamentals.session_evidence import FilingIssuerMismatch, reconstruct_session_filing, session_visible_accessions
from .market_calendar import session_close_utc
from .market_data import SIP_PUBLICATION_DELAY
from .session_calendar import Phase, Venue, trading_windows
from .session_enrichment_cache import CacheObservation, SessionEvidenceCache

SETTLED_DAILY_TTL = timedelta(hours=12)
UNSETTLED_DAILY_TTL = timedelta(minutes=3)
SPLITS_TTL = timedelta(minutes=12)
SUBMISSIONS_TTL = timedelta(minutes=4)
COMPANYFACTS_TTL = timedelta(minutes=45)
MAX_SEC_WORKERS = 4


def _now() -> datetime:
    return datetime.now(timezone.utc)


def cache_policy() -> dict:
    return {key: int(value.total_seconds()) for key, value in (
        ("daily_settled", SETTLED_DAILY_TTL), ("daily_unsettled", UNSETTLED_DAILY_TTL),
        ("splits", SPLITS_TTL), ("sec_submissions", SUBMISSIONS_TTL), ("sec_companyfacts", COMPANYFACTS_TTL),
    )}


def read_price_observations(
    client, *, names: list[str], securities: dict, start: str, closed_through: date, split_end: str,
    cutoff: datetime, cache: SessionEvidenceCache | None = None, now: Callable[[], datetime] = _now,
    split_only_names: tuple[str, ...] | list[str] = (),
) -> tuple[dict[str, CacheObservation], dict[str, CacheObservation], dict]:
    """Cache individual securities, not the changing set of currently tradeable names."""
    action_names = list(dict.fromkeys([*names, *split_only_names]))
    if cache and (client.feed != "sip" or any(name != "QQQ" and not securities.get(name, {}).get("security_id")
                                               for name in action_names)):
        raise ValueError("price source reuse requires SIP and a frozen security identity")
    settled_after = next(
        (window.end for window in trading_windows(closed_through, Venue.NYSE_ARCA) if window.phase == Phase.POST_MARKET),
        session_close_utc(closed_through),
    ) + SIP_PUBLICATION_DELAY
    settled = cutoff >= settled_after
    ttl = SETTLED_DAILY_TTL if settled else UNSETTLED_DAILY_TTL
    common = {name: {"provider": client.data_endpoint, "symbol": name,
                     "security_id": securities.get(name, {}).get("security_id") if name != "QQQ" else "benchmark:QQQ",
                     "start": start} for name in action_names}
    day = closed_through.isoformat()
    daily_binding = {name: {**common[name], "session": day, "feed": "sip", "adjustment": "raw",
                            "revision_window": "settled" if settled else "late_volume_may_change"} for name in names}
    split_binding = {name: {**common[name], "split_end": split_end} for name in action_names}
    daily, splits, invalid = {}, {}, {}
    if cache:
        for name in names:
            if item := cache.get("daily", name, daily_binding[name], cutoff=cutoff, now=now(), ttl=ttl):
                daily[name] = item
        for name in action_names:
            if item := cache.get("splits", name, split_binding[name], cutoff=cutoff, now=now(), ttl=SPLITS_TTL):
                splits[name] = item
    bar_names = [name for name in names if name not in daily]
    if bar_names:
        returned = client.get_daily_bars(bar_names, start, min(25, len(bar_names)))
        observed = now()
        for name in bar_names:
            rows = returned.get(name, [])
            daily[name] = CacheObservation.observed(rows, observed)
            if cache and any(str(row.get("t", ""))[:10] == day for row in rows):
                cache.put("daily", name, daily_binding[name], daily[name])
    split_names = [name for name in action_names if name not in splits]
    for i in range(0, len(split_names), 25):
        group = split_names[i:i + 25]
        returned = client.get_corporate_action_splits(
            group, start, split_end, invalid_events=invalid, strict_response=True,
        )
        observed = now()
        for name in group:
            splits[name] = CacheObservation.observed(returned.get(name, []), observed)
            # Missing/malformed action evidence must never become a fresh empty list.
            if cache and name not in invalid:
                cache.put("splits", name, split_binding[name], splits[name])
    return daily, splits, invalid


def _visible_identity(submissions: dict, cutoff: datetime) -> str:
    visible = session_visible_accessions(submissions, cutoff)
    recent = submissions.get("filings", {}).get("recent", {})
    fields = [recent.get(key, []) for key in ("form", "reportDate", "filingDate")]
    witness = [(accession, stamp.isoformat(), [values[i] if i < len(values) else None for values in fields])
               for accession, (i, stamp) in sorted(visible.items())]
    return hashlib.sha256(json.dumps(witness, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class IssuerSources:
    submissions: CacheObservation
    facts: CacheObservation
    facts_binding: dict
    facts_pending_write: bool


class SessionSecReader:
    """Poll submissions separately so a newly seen accession invalidates raw facts."""

    def __init__(self, session: requests.Session, limiter, user_agent: str, *, cutoff: datetime,
                 cache: SessionEvidenceCache | None = None, now: Callable[[], datetime] = _now,
                 halt_requests: Event | None = None):
        self.session, self.limiter, self.user_agent = session, limiter, user_agent
        self.cutoff, self.cache, self.now = cutoff, cache, now
        self.halt_requests = halt_requests
        self.issuers: dict[str, IssuerSources] = {}
        self.failures: dict[str, Exception] = {}

    def _fetch(self, path: str, cik: str) -> CacheObservation:
        def check_halt() -> None:
            if self.halt_requests is not None and self.halt_requests.is_set():
                raise SecProviderHalted("SEC stopped accepting this attempt's requests")

        check_halt()
        self.limiter.wait()
        check_halt()
        result = self.session.get(f"https://data.sec.gov/{path}", timeout=20,
                                  headers={"User-Agent": self.user_agent}, allow_redirects=False)
        if self.halt_requests is not None and result.status_code in (403, 429):
            self.halt_requests.set()
        result.raise_for_status()
        payload = result.json()
        if not isinstance(payload, dict) or issuer_cik(payload.get("cik")) != cik:
            raise FilingIssuerMismatch("SEC payloads belong to a different issuer")
        return CacheObservation.observed(payload, self.now())

    def _read(self, cik: str) -> IssuerSources:
        if cik in self.issuers:
            return self.issuers[cik]
        cache = self.cache
        identity = {"provider": "data.sec.gov", "cik": cik}
        submissions = cache.get("submissions", cik, identity, cutoff=self.cutoff, now=self.now(),
                                ttl=SUBMISSIONS_TTL) if cache else None
        if submissions is None:
            submissions = self._fetch(f"submissions/CIK{cik}.json", cik)
            if cache:
                cache.put("submissions", cik, identity, submissions)
        facts_key = {**identity, "current_visible_accessions_sha256": _visible_identity(submissions.payload, self.cutoff)}
        facts = cache.get("companyfacts", cik, facts_key, cutoff=self.cutoff, now=self.now(),
                          ttl=COMPANYFACTS_TTL) if cache else None
        download = facts is None
        if download:
            facts = self._fetch(f"api/xbrl/companyfacts/CIK{cik}.json", cik)
        record = IssuerSources(submissions, facts, facts_key, download and cache is not None)
        self.issuers[cik] = record
        return record

    def filing(self, ticker: str, cik: str, config) -> dict | None:
        normalized = issuer_cik(cik)
        if normalized is None:
            raise FilingIssuerMismatch("no valid SEC issuer identity")
        cik = normalized
        if failure := self.failures.get(cik):
            raise failure
        try:
            sources = self._read(cik)
        except (requests.RequestException, FilingIssuerMismatch) as exc:
            self.failures[cik] = exc
            raise
        record = reconstruct_session_filing(ticker, cik, config, cutoff=self.cutoff,
                                            submissions=sources.submissions.payload, companyfacts=sources.facts.payload)
        if record is not None and self.cache:
            if sources.facts_pending_write:
                self.cache.put("companyfacts", cik, sources.facts_binding, sources.facts)
                self.issuers[cik] = IssuerSources(sources.submissions, sources.facts, sources.facts_binding, False)
            record["provider_observations"] = {"submissions": sources.submissions.provenance(),
                                               "companyfacts": sources.facts.provenance()}
        return record


class SecProviderHalted(requests.RequestException):
    """No new network fetch after the provider refuses or rate-limits this attempt."""


def sec_worker_count(override: int | None = None, *, live_sip: bool = False) -> int:
    value = (4 if live_sip else 1) if override is None else override
    if type(value) is not int or not 1 <= value <= MAX_SEC_WORKERS:
        raise ValueError(f"SEC workers must be between 1 and {MAX_SEC_WORKERS}")
    return value


def read_session_filings(tickers: dict[str, str], config, *, cutoff: datetime, user_agent: str,
                         workers: int, cache: SessionEvidenceCache | None = None, allow_partial: bool = False,
                         open_session: Callable[[], ContextManager] = requests.Session,
                         now: Callable[[], datetime] = _now, halt_requests: Event | None = None) -> tuple[dict, dict]:
    """Assemble filings per issuer over bounded clients sharing one SEC start rate."""
    workers = sec_worker_count(workers)
    by_issuer: dict[str, list[str]] = defaultdict(list)
    failed = {}
    for symbol, cik in tickers.items():
        identity = issuer_cik(cik)
        if identity is None:
            if not allow_partial:
                raise FilingIssuerMismatch("no valid SEC issuer identity")
            failed[symbol] = "sec_issuer_identity_mismatch"
        else:
            by_issuer[identity].append(symbol)
    if not by_issuer:
        return {}, failed
    pacer, halt = MarketRequestPacer(3), halt_requests if halt_requests is not None else Event()
    workers = min(workers, len(by_issuer))
    tasks = list(by_issuer.items())
    chains = [tasks[index::workers] for index in range(workers)]

    def read_chain(chain):
        scoped_cache = SessionEvidenceCache(cache.root) if cache else None
        results, errors = {}, {}
        with open_session() as session:
            reader = SessionSecReader(session, pacer, user_agent, cutoff=cutoff, cache=scoped_cache, now=now,
                                      halt_requests=halt)
            for cik, symbols in chain:
                for symbol in symbols:
                    try:
                        record = reader.filing(symbol, cik, config)
                    except (requests.RequestException, FilingIssuerMismatch) as exc:
                        if not allow_partial:
                            halt.set()
                            raise
                        errors[symbol] = ("sec_issuer_identity_mismatch" if isinstance(exc, FilingIssuerMismatch)
                                          else type(exc).__name__)
                    else:
                        if record is not None:
                            results[symbol] = record
                # The group owns all share classes. Do not retain raw documents
                # for every issuer in a wide snapshot after reconstruction.
                reader.issuers.pop(cik, None)
                reader.failures.pop(cik, None)
        return results, errors, scoped_cache

    partitions = []
    if workers == 1:
        partitions.append(read_chain(chains[0]))
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="session-sec") as pool:
            partitions.extend(pool.map(read_chain, chains))
    filings = {}
    for records, errors, scoped_cache in partitions:
        filings.update(records)
        failed.update(errors)
        if cache and scoped_cache:
            for source, counts in scoped_cache.stats.items():
                cache.stats[source].update(counts)
    return ({key: filings[key] for key in tickers if key in filings},
            {key: failed[key] for key in tickers if key in failed})


def collect_session_sources(load_prices: Callable, load_filings: Callable, *, overlap: bool) -> tuple:
    """Read two independent providers without changing either pacing budget."""
    halt = Event()

    def measure(load, *args):
        began = perf_counter()
        try:
            return load(*args), round(perf_counter() - began, 3)
        except BaseException:
            halt.set()
            raise

    if overlap:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="session-enrichment") as pool:
            prices = pool.submit(measure, load_prices)
            filings = pool.submit(measure, load_filings, halt)
            try:
                (price_result, price_wall), (filing_result, sec_wall) = prices.result(), filings.result()
            except BaseException:
                halt.set()
                prices.cancel()
                filings.cancel()
                raise
    else:
        price_result, price_wall = measure(load_prices)
        filing_result, sec_wall = measure(load_filings, halt)
    return price_result, filing_result, {"sources_overlap": overlap, "price_wall_seconds": price_wall,
                                        "sec_wall_seconds": sec_wall}
