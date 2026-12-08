"""Build a bounded retrospective session cross-section from frozen market evidence."""

import argparse
import hashlib
import json
import csv
import os
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock
from time import perf_counter
from urllib.parse import urlsplit

from dotenv import dotenv_values
import requests

from ai_value_scanner.config import load_config
from ai_value_scanner.decision.discovery import TICKER_PATTERN
from ai_value_scanner.decision.review import load_followed_securities
from ai_value_scanner.market_calendar import latest_completed_session, session_close_utc
from ai_value_scanner.market_data import SIP_PUBLICATION_DELAY
from ai_value_scanner.reporting.publication import read_publication_asof
from ai_value_scanner.reporting.snapshot import load_snapshot_decisions
from ai_value_scanner.research.session_baseline import (
    FROZEN_DATASET_SCOPES, PUBLISHED_SCOPE, RECONSTRUCTED_SCOPE, RESEARCH_SCOPES,
    read_reconstructed_sip_baseline, session_config_sha256,
)
from ai_value_scanner.research.session_dataset_reference import read_frozen_sip_dataset
from ai_value_scanner.research.session_economics import SCOPE_PLAN_VERSION
from ai_value_scanner.scanner import AlpacaClient, RequestRateLimiter
from ai_value_scanner.session_capture import load_market_archive
from ai_value_scanner.session_discovery import BENCHMARK_MAX_SKEW, QUOTE_MAX_AGE
from ai_value_scanner.session_enrichment import (
    cache_policy, collect_session_sources, read_price_observations, read_session_filings, sec_worker_count,
)
from ai_value_scanner.session_enrichment_cache import ENRICHMENT_CACHE_VERSION, SessionEvidenceCache
from ai_value_scanner.session_medium import freeze_session_medium_reference, medium_peer_names
from ai_value_scanner.session_replay import _time
from ai_value_scanner.session_topics import SESSION_TOPIC_BENCHMARKS, topic_benchmark_symbols, topic_capture_scope
from ai_value_scanner.session_universe import UNIVERSE_VERSION
from ai_value_scanner.session_volume_catalog import resolve_volume_input
from ai_value_scanner.swing.events import load_calendar

ROOT = Path(__file__).resolve().parents[1]
ALPACA_DATA = "https://data.alpaca.markets"


def quote_backed_names(market: dict, *, all_windows: bool = False, require_benchmark: bool = True) -> set[str]:
    """Find names with a synchronized two-sided quote in the requested window(s)."""
    cutoff = _time(market["history"]["end"])
    by_window = {}
    window = timedelta(minutes=5)
    for symbol, rows in market["quotes"].items():
        for raw in rows:
            stamp = _time(raw["t"])
            if stamp >= cutoff or (not all_windows and stamp < cutoff - QUOTE_MAX_AGE):
                continue
            edge = cutoff - ((cutoff - stamp - timedelta(microseconds=1)) // window) * window
            if edge - stamp > QUOTE_MAX_AGE:
                continue
            quotes = by_window.setdefault(edge, {})
            if symbol not in quotes or stamp > quotes[symbol][0]:
                quotes[symbol] = stamp, raw

    def valid(row):
        bid, ask, bid_size, ask_size = (row.get(field) for field in ("bp", "ap", "bs", "as"))
        return (all(isinstance(x, (int, float)) and not isinstance(x, bool) and 0 < x < float("inf")
                    for x in (bid, ask, bid_size, ask_size)) and bid <= ask)

    names = {symbol for quotes in by_window.values() if "QQQ" in quotes and valid(quotes["QQQ"][1])
             for symbol, (stamp, row) in quotes.items()
             if valid(row) and abs(stamp - quotes["QQQ"][0]) <= BENCHMARK_MAX_SKEW}
    if require_benchmark and "QQQ" not in names:
        raise ValueError("no current two-sided benchmark quote")
    return names


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-evidence", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--common-stocks", help="Comma-delimited ordinary shares to enrich")
    scope.add_argument("--scope-plan", type=Path, help="Verify the predeclared pilot scope")
    parser.add_argument("--universe", type=Path, help="Use a verified, time-bound full listing snapshot")
    parser.add_argument("--volume-history", type=Path, help="Single-window history or a frozen volume catalog")
    parser.add_argument("--baseline-root", type=Path, default=ROOT / "outputs" / "decisions")
    parser.add_argument("--frozen-sip-dataset", type=Path, help="Original daily feature dataset specified by the scope plan")
    parser.add_argument("--config", default="configs/config.production.json")
    parser.add_argument("--delay-seconds", type=int, default=900)
    parser.add_argument("--capture-clock", action="store_true", help="Use the archive's recorded receive clock")
    parser.add_argument("--quote-backed-only", action="store_true",
                        help="Only enrich stocks with synchronous two-sided quotes")
    parser.add_argument("--allow-partial-filings", action="store_true",
                        help="Record individual SEC failures without dropping the other resolved issuers")
    parser.add_argument("--sec-workers", type=int, help="SEC filing workers under one request cap (default live SIP 4, otherwise 1)")
    parser.add_argument("--enrichment-cache-root", type=Path, help="Isolated cache for recorded live input enrichment")
    args = parser.parse_args()
    if args.output.exists() or "decisions" in args.output.resolve().parts:
        parser.error("output must be a new file outside the official decisions tree")
    if args.delay_seconds < 0:
        parser.error("delay cannot be negative")
    if args.enrichment_cache_root and (not args.capture_clock or not args.universe):
        parser.error("source reuse requires recorded capture time and a frozen listed universe")
    source_cache = SessionEvidenceCache(args.enrichment_cache_root) if args.enrichment_cache_root else None
    historical_price_scope = args.quote_backed_only and not args.capture_clock
    market_raw, market = load_market_archive(
        args.market_evidence, tail_windows=1 if args.quote_backed_only and not historical_price_scope else None,
    )
    raw_history = market["history"]
    try:
        sec_workers = sec_worker_count(args.sec_workers, live_sip=args.quote_backed_only and raw_history["feed"] == "sip")
    except ValueError as exc:
        parser.error(str(exc))
    cutoff = _time(raw_history["end"])
    if args.capture_clock and not raw_history.get("capture_slices"):
        parser.error("--capture-clock requires sealed receive clocks")
    historical_available = (_time(market["checked_at_utc"]) if args.capture_clock
                            else cutoff + timedelta(seconds=args.delay_seconds))
    try:
        volume_inputs = resolve_volume_input(args.volume_history, raw_history, available=historical_available,
                                             capture_clock=args.capture_clock) if args.volume_history else {}
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    now = datetime.now(timezone.utc)
    universe, universe_digest = None, None
    if args.universe:
        universe_raw = args.universe.read_bytes()
        universe = json.loads(universe_raw)
        universe_digest = hashlib.sha256(universe_raw).hexdigest()
        if (universe.get("contract") != UNIVERSE_VERSION
                or _time(universe["available_at_utc"]) > historical_available
                or raw_history.get("universe_sha256", universe_digest) != universe_digest):
            parser.error("the full universe must match the market archive and predate its decision")
    plan, plan_digest = None, None
    if args.scope_plan:
        raw = args.scope_plan.read_bytes()
        plan = json.loads(raw)
        plan_digest = hashlib.sha256(raw).hexdigest()
        if (args.capture_clock or universe is not None or plan.get("contract") != SCOPE_PLAN_VERSION
                or plan["delay_seconds"] != args.delay_seconds or plan["cutoff_utc"] != cutoff.isoformat()
                or plan["feed"] != raw_history["feed"] or plan_digest != raw_history.get("scope_plan_sha256")
                or set(market["quotes"]) != set(plan["symbols"]) | {"QQQ"}):
            parser.error("scope plan does not match market archive, delay or selection mode")
        names = plan["symbols"]
    elif raw_history.get("scope_plan_sha256"):
        parser.error("this archive requires its original --scope-plan")
    elif args.common_stocks:
        names = sorted({s.strip().upper() for s in args.common_stocks.split(",") if s.strip()})
    elif universe is not None:
        names = sorted((set(market["quotes"]) - {"QQQ"}) & set(universe["symbols"]))
    else:
        names = []
    if (not names or (universe is None and len(names) > 24)
            or any(not TICKER_PATTERN.fullmatch(s) or s == "QQQ" for s in names)):
        parser.error("provide 1–24 ordinary shares for a pilot study, or supply a full --universe")
    if now < historical_available or any(s not in market["quotes"] for s in (*names, "QQQ")):
        parser.error("each requested symbol must have a frozen market slot and the modeled cutoff must have passed")
    scope_name = plan.get("scope") if plan is not None else None
    frozen = scope_name in FROZEN_DATASET_SCOPES.values()
    if plan and scope_name not in {PUBLISHED_SCOPE, *RESEARCH_SCOPES}:
        parser.error("unknown official comparison scope")
    if frozen != (args.frozen_sip_dataset is not None):
        parser.error("frozen-feature scope and original --frozen-sip-dataset must be supplied together")
    tickers = {}
    if frozen:
        reference = read_frozen_sip_dataset(args.frozen_sip_dataset, plan["official_session"], Path(args.config),
                                            asof=historical_available)
        proof = reference["baseline_evidence"]
        if (proof != plan.get("baseline_evidence") or reference["scope"] != scope_name
                or reference["daily_symbols"] != plan["official_members"] or plan.get("outside_pool")):
            parser.error("frozen dataset baseline constitutes a different scope or reference")
        baseline = {"decision_date": reference["decision_date"], "manifest_sha256": proof["manifest_sha256"]}
        baseline_available, baseline_source = proof["modeled_available_at_utc"], "frozen SIP daily research features"
        identities, prior = reference["identities"], reference["decisions"]
        tickers = {s: identities[s] for s in names if s in identities}
        prior_universe = {s: identity[0] for s, identity in identities.items()}
        old_manifest = {"daily_symbols": reference["daily_symbols"]}
    else:
        if scope_name == RECONSTRUCTED_SCOPE:
            baseline = read_reconstructed_sip_baseline(
                args.baseline_root, plan["official_session"], asof=historical_available,
            )
            proof = baseline["baseline_evidence"]
            if plan.get("baseline_evidence") != proof:
                parser.error("frozen comparison archive constituents changed")
            baseline_available = proof["generated_at_utc"]
            baseline_source = "archived SIP generation, not verified publication"
        else:
            baseline = read_publication_asof(args.baseline_root, "production", asof=historical_available)
            proof = None
            baseline_available = baseline["first_readable_at_utc"]
            baseline_source = "validated production publication"
        directory = args.baseline_root / baseline["snapshot_dir"]
        prior = load_snapshot_decisions(directory / "decisions.jsonl")
        prior_universe = {d.symbol: d.provenance.get("cik") for d in prior}
        old_manifest = json.loads((directory / "run_manifest.json").read_text(encoding="utf-8"))
    if plan and (plan["official_manifest_sha256"] != baseline["manifest_sha256"]
                 or plan["official_session"] != baseline["decision_date"]):
        parser.error("frozen plan and historical official baseline differ")
    if universe is not None:
        if not set(names).issubset(universe["symbols"]):
            parser.error("every requested symbol must be in the certified universe")
        for symbol in names:
            issuer = universe["symbols"][symbol]
            tickers[symbol] = (issuer["cik"], issuer["company_name"])
    elif not frozen:
        ticker_rows = json.loads((directory / "ticker_map_rows.json").read_text(encoding="utf-8"))
        for record in ticker_rows:
            if record["symbol"] in names:
                typ = (record["cik"], record["company_name"])
                if tickers.setdefault(record["symbol"], typ) != typ:
                    parser.error("ambiguous issuer in the frozen baseline")
    if set(tickers) != set(names):
        parser.error("the frozen SEC map must identify every requested issuer")
    day = raw_history["trade_date_at_start"]
    priced = (quote_backed_names(market, require_benchmark=not historical_price_scope)
              if args.quote_backed_only else set(names) | {"QQQ"})
    benchmark = [*sorted(set(names) & priced), "QQQ"]
    split_scope = sorted(set(benchmark) | (set(names) & quote_backed_names(
        market, all_windows=True, require_benchmark=False))) if historical_price_scope else benchmark
    closed_through = latest_completed_session(min(cutoff, historical_available - SIP_PUBLICATION_DELAY))
    available_close = session_close_utc(closed_through) + SIP_PUBLICATION_DELAY
    config = load_config(args.config)
    lookback = max(config.price_lookback_days, config.own_history_valuation_window_days + 30)
    start = (closed_through - timedelta(days=lookback)).isoformat()
    env = dotenv_values(ROOT / ".env")
    required = ("ALPACA_API_KEY", "ALPACA_API_SECRET", "SEC_USER_AGENT")
    if any(not env.get(k) for k in required):
        parser.error("Alpaca market-data and SEC access settings are required in .env")
    inputs = {
        "schema_version": 1,
        "captured_at_utc": now.isoformat(),
        "market_archive_sha256": hashlib.sha256(market_raw).hexdigest(),
        "mode": "frozen_listed_universe" if universe is not None else "retrospective_curated_universe",
        "universe_source_sha256": universe_digest,
        "universe": {
            "available_at_utc": baseline_available,
            "source": ("frozen SIP daily dataset identity at the reference date" if frozen
                       else "manual ordinary-share smoke sample and archived SEC ticker identities"),
            "symbols": {s: {"cik": c, "company_name": n, "security_type": "common_stock",
                            "security_id": f"sec-ticker:{c}:{s}"} for s, (c, n) in tickers.items()},
        },
        "official_baseline": {
            "source": baseline_source, "available_at_utc": baseline_available,
            "manifest_sha256": baseline["manifest_sha256"], "trade_date": baseline["decision_date"],
            **({"baseline_evidence": proof} if proof is not None else {}),
            **({"effective_config_sha256": session_config_sha256(config)} if frozen else {}),
            "daily_symbols": old_manifest["daily_symbols"], "universe": prior_universe,
            "quality_scores": {d.symbol: d.quality.score for d in prior if d.quality.score is not None},
            "topics_paused": old_manifest.get("input_provenance", {}).get("legacy_lists_paused"),
            **({} if frozen else {"topics": {key: [d.symbol for d in prior if key in d.source_lists]
                                             for key in ("low_value", "momentum", "industry_trend", "research_pool")}}),
        },
        "price_basis": {"trade_date": day, "symbols": {}}, "daily_history": {}, "filings": {},
    }
    if universe is not None:
        inputs["universe"] = universe
    elif plan:
        inputs["mode"] = plan["scope"]
        inputs["scope_plan_sha256"] = plan_digest
    inputs.update(volume_inputs)
    if args.quote_backed_only:
        inputs["enrichment_scope"] = {
            "mode": "quote_backed_only", "requested_symbols": len(names), "price_supported": len(benchmark) - 1,
            **({"clock_basis": "historical_delay_model", "price_basis_scope": "all_studied_windows",
                "split_checked_symbols": len(split_scope) - 1} if historical_price_scope else {}),
        }
    if config.review_watchlist_csv:
        try:
            followed, digest = load_followed_securities(Path(config.review_watchlist_csv), asof=historical_available)
        except (OSError, ValueError, csv.Error):
            inputs["followed_securities_unavailable"] = "watchlist_evidence_unavailable"
        else:
            inputs["followed_securities"] = [asdict(entry) for entry in followed]
            inputs["followed_securities_sha256"] = digest
    if config.enable_swing_review and config.swing_event_calendar_csv:
        try:
            calendar, digest = load_calendar(Path(config.swing_event_calendar_csv))
        except (OSError, ValueError, csv.Error):
            inputs["event_calendar_unavailable"] = "session_event_calendar_unavailable"
        else:
            inputs["event_calendar"] = [asdict(event) for items in calendar.values() for event in items
                                        if _time(event.known_at_utc) <= historical_available]
            inputs["event_calendar_sha256"] = digest
    started_enrichment = perf_counter()
    http = Counter()
    http_lock = Lock()

    def count_response(response, *args, **kwargs):
        host = urlsplit(response.url).hostname
        service = "sec" if host == "data.sec.gov" else "alpaca"
        with http_lock:
            http[f"{service}_{response.status_code}"] += 1

    @contextmanager
    def provider_session():
        with requests.Session() as session:
            if source_cache:
                session.hooks["response"].append(count_response)
            yield session

    do_overlap = args.quote_backed_only and raw_history["feed"] == "sip" and sec_workers > 1
    price_cache = SessionEvidenceCache(source_cache.root) if source_cache and do_overlap else source_cache

    def load_prices():
        with TemporaryDirectory() as temp, provider_session() as session:
            client = AlpacaClient(session, ALPACA_DATA, ALPACA_DATA, env["ALPACA_API_KEY"], env["ALPACA_API_SECRET"],
                                  "sip", 25, RequestRateLimiter(3), Path(temp), False, 0, 0, 0)
            client.daily_end_iso = session_close_utc(closed_through).isoformat()
            client.eod_session = closed_through
            return read_price_observations(
                client, names=benchmark, split_only_names=[name for name in split_scope if name not in priced and name != "QQQ"],
                securities=inputs["universe"]["symbols"], start=start,
                closed_through=closed_through, split_end=now.date().isoformat(), cutoff=historical_available,
                cache=price_cache,
            )

    def load_filings(halt):
        return read_session_filings(
            {symbol: cik for symbol, (cik, _name) in tickers.items() if symbol in priced}, config,
            cutoff=historical_available, user_agent=env["SEC_USER_AGENT"], workers=sec_workers,
            cache=source_cache, allow_partial=args.quote_backed_only or args.allow_partial_filings,
            open_session=provider_session, halt_requests=halt,
        )

    (daily, splits, invalid), (inputs["filings"], failed), timings = collect_session_sources(
        load_prices, load_filings, overlap=do_overlap,
    )
    if source_cache is not None and price_cache is not source_cache:
        for source, counts in price_cache.stats.items():
            source_cache.stats[source].update(counts)
    for symbol in split_scope:
        known_splits = [(ex, factor) for ex, factor in splits[symbol].payload if ex < day]
        # A split effective in this trading session needs dated price-basis
        # evidence on both sides of the transition.
        if invalid.get(symbol) or any(ex == day for ex, _ in splits[symbol].payload):
            continue
        inputs["daily_history"][symbol] = {
            "source": "Alpaca raw SIP reconstruction" if symbol in daily else "Alpaca split reconstruction",
            "available_at_utc": available_close.isoformat(),
            "feed": "sip", "bars": daily[symbol].payload if symbol in daily else [], "splits": known_splits,
            **({"provider_observations": {"daily": daily[symbol].provenance(),
                                          "splits": splits[symbol].provenance()}} if source_cache else {}),
        }
        inputs["price_basis"]["symbols"][symbol] = {
            "source": "Alpaca split reconstruction", "verified_at_utc": available_close.isoformat(),
        }
    if failed:
        if len(failed) == len(benchmark) - 1:
            raise ValueError("every quote-backed SEC request failed")
        inputs["fundamental_evidence_errors"] = failed
    if config.enable_medium_review and universe is not None and proof is None:
        peer_began = perf_counter()
        missing_peers = []
        peer_daily_history = inputs["medium_peer_daily_history"] = {}
        try:
            inputs["medium_peer_reference"] = freeze_session_medium_reference(prior, inputs["official_baseline"])
            missing_peers = sorted(set(medium_peer_names(inputs, benchmark, historical_available))
                                   - set(inputs["daily_history"]))
            if missing_peers:
                peer_cache = SessionEvidenceCache(source_cache.root / "medium") if source_cache else None
                with TemporaryDirectory() as temporary, provider_session() as session:
                    peer_client = AlpacaClient(session, ALPACA_DATA, ALPACA_DATA, env["ALPACA_API_KEY"],
                                               env["ALPACA_API_SECRET"], "sip", 25, RequestRateLimiter(3),
                                               Path(temporary), False, 0, 0, 0)
                    peer_client.daily_end_iso = session_close_utc(closed_through).isoformat()
                    peer_client.eod_session = closed_through
                    peer_daily, peer_splits, peer_invalid = read_price_observations(
                        peer_client, names=missing_peers, securities=universe["symbols"],
                        start=(closed_through - timedelta(days=45)).isoformat(), closed_through=closed_through,
                        split_end=now.date().isoformat(), cutoff=historical_available, cache=peer_cache,
                    )
                for symbol in missing_peers:
                    if symbol not in peer_invalid:
                        peer_daily_history[symbol] = {"source": "Alpaca raw SIP peer daily history", "feed": "sip",
                            "security_id": universe["symbols"][symbol]["security_id"], "bars": peer_daily[symbol].payload,
                            "available_at_utc": available_close.isoformat(), "splits": peer_splits[symbol].payload,
                            "provider_observations": {"daily": peer_daily[symbol].provenance(),
                                                      "splits": peer_splits[symbol].provenance()}}
        except (OSError, ValueError, TypeError, KeyError) as exc:
            inputs["medium_peer_enrichment_issue"] = type(exc).__name__
        inputs["medium_peer_enrichment"] = {"requested": len(missing_peers), "returned": len(peer_daily_history),
                                            "wall_seconds": round(perf_counter() - peer_began, 3)}
    # Only ask for the eight (or explicitly configured) ETF histories when
    # the capture actually covers the eligible thematic watchlist.
    if universe is not None and raw_history["feed"] == "sip":
        try:
            _, topics = topic_capture_scope(universe, market, universe_digest)
            etfs = sorted(topic_benchmark_symbols(config))
            if topics["complete_capture"] and proof is None:
                policy = (directory / "run_manifest.json").read_bytes()
                if hashlib.sha256(policy).hexdigest() != baseline["manifest_sha256"]:
                    raise ValueError("official topic policy changed during input preparation")
                inputs["topic_policy_manifest"] = policy.decode("utf-8")
            if topics["complete_capture"] and etfs:
                etf_cache = SessionEvidenceCache(source_cache.root / "topics") if source_cache else None
                with TemporaryDirectory() as temporary, provider_session() as session:
                    etf_client = AlpacaClient(session, ALPACA_DATA, ALPACA_DATA, env["ALPACA_API_KEY"],
                                              env["ALPACA_API_SECRET"], "sip", 25, RequestRateLimiter(3),
                                              Path(temporary), False, 0, 0, 0)
                    etf_client.daily_end_iso = session_close_utc(closed_through).isoformat()
                    etf_client.eod_session = closed_through
                    archive_daily, archive_splits, invalid_etfs = read_price_observations(
                        etf_client, names=etfs, securities={name: {"security_id": f"topic-benchmark:{name}"} for name in etfs},
                        start=(closed_through - timedelta(days=max(105, config.price_lookback_days))).isoformat(),
                        closed_through=closed_through, split_end=closed_through.isoformat(),
                        cutoff=historical_available, cache=etf_cache,
                    )
                inputs["topic_benchmarks"] = {"contract": SESSION_TOPIC_BENCHMARKS, "feed": "sip", "adjustment": "raw",
                    "completed_through": closed_through.isoformat(), "available_at_utc": available_close.isoformat(),
                    "daily_history": {name: {"bars": archive_daily[name].payload, "splits": archive_splits[name].payload,
                        "provider_observations": {"daily": archive_daily[name].provenance(),
                                                  "splits": archive_splits[name].provenance()}}
                        for name in etfs if name not in invalid_etfs}}
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            inputs["topic_benchmark_issue"] = type(exc).__name__
    inputs["evidence_collected_at_utc"] = datetime.now(timezone.utc).isoformat()
    if source_cache:
        inputs["enrichment_receipt"] = {
            "contract": ENRICHMENT_CACHE_VERSION,
            "market_receive_cutoff_utc": historical_available.isoformat(), "ttl_seconds": cache_policy(),
            "cache": {source: dict(counts) for source, counts in source_cache.stats.items()},
            "http_responses": dict(http), "wall_seconds": round(perf_counter() - started_enrichment, 3),
            "sec_worker_limit": sec_workers, **timings,
        }

    with NamedTemporaryFile(dir=args.output.parent, mode="w", encoding="utf-8") as file:
        json.dump(inputs, file, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
        file.flush()
        os.link(file.name, args.output)
    print(f"sample={len(names)} history={len(inputs['daily_history'])} filings={len(inputs['filings'])} output={args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
