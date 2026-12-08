"""One-pass first-trigger replay of a continuous phase archive."""

import hashlib
import json
from bisect import bisect_left
from collections import Counter
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path

from .market_calendar import NYSE_TZ
from .session_calendar import Phase, Venue, session_clock
from .session_capture import load_market_archive
from .session_discovery import (
    BENCHMARK_MAX_SKEW, DEFAULT_THRESHOLDS, WINDOW, DiscoveryResult, Series, _window_quotes, evaluate_discovery, merge_discovery,
    quote_within_spread,
)
from .session_replay import _replay_loaded_discovery, _series, _time, capture_receipts, comparable_dates

VERSION = "first_session_trigger_v1"
ACTIVE = {"research_lead", "confirmed"}


def _early_pair(quotes, benchmark, clocks, max_spread=None):
    for quote in quotes:
        if not quote_within_spread(quote, max_spread):
            continue
        index = bisect_left(clocks, quote.event_at - BENCHMARK_MAX_SKEW)
        if index < len(benchmark) and clocks[index] <= quote.event_at + BENCHMARK_MAX_SKEW:
            return quote, benchmark[index]
    return None


def _with_anchor(tail, quote):
    return (quote, *tail) if quote not in tail else tail


def replay_first_triggers(
    archive_path: Path, price_basis_path: Path | None = None, *, delay_seconds: int = 900, capture_clock: bool = False,
    volume_paths: tuple[Path, ...] = (), input_basis: dict | None = None,
    input_volumes: tuple[dict, ...] = (), include_lifecycle: bool = False,
    scoped_security_ids: dict[str, str] | None = None,
    discovery_version: str = "v1", prior_market_path: Path | None = None,
    auto_prior_market: bool = False,
    cross_section_path: Path | None = None,
) -> dict:
    """Report first confirmed signal and first research lead per issuer ticker.

    Windows share parsed event arrays. Each scan evaluates only two windows
    plus the earliest synchronized anchor. Earlier receipts cannot borrow
    raw events or a volume/reference basis from a later decision.
    """
    if delay_seconds < 0:
        raise ValueError("decision delay cannot be negative")
    raw, archive = load_market_archive(archive_path)
    section = {}
    section_hash = None
    if cross_section_path is not None:
        if price_basis_path is not None or input_basis is not None or volume_paths or input_volumes:
            raise ValueError("a frozen cross-section supplies both price basis and volume history")
        section_raw = cross_section_path.read_bytes()
        section = json.loads(section_raw)
        section_hash = hashlib.sha256(section_raw).hexdigest()
        history = archive["history"]
        if (section.get("schema_version") != 1
                or section.get("market_archive_sha256") != hashlib.sha256(raw).hexdigest()
                or section.get("universe_source_sha256") != history.get("universe_sha256")
                or section.get("scope_plan_sha256") != history.get("scope_plan_sha256")):
            raise ValueError("frozen cross-section does not match trigger replay inputs")
        securities = section["universe"]["symbols"]
        if any(securities.get(name, {}).get("security_id") != identity
               for name, identity in (history.get("security_ids") or {}).items()):
            raise ValueError("trigger replay archive uses different share identities")
        if section.get("scope_plan_sha256"):
            scoped_security_ids = {name: item["security_id"] for name, item in securities.items()}
        input_basis = section["price_basis"]
        volumes = dict(section.get("volume_history_by_clock") or {})
        if current_volume := section.get("volume_history"):
            volumes[current_volume["clock_et"]] = current_volume
        input_volumes = tuple(volumes.values())
    opening = {}
    normalized = None
    if discovery_version != "v1" or prior_market_path is not None or section:
        market, normalized = _replay_loaded_discovery(
            raw, archive, delay_seconds=delay_seconds, price_basis_path=price_basis_path,
            input_basis=input_basis, capture_clock=capture_clock, scoped_security_ids=scoped_security_ids,
            discovery_version=discovery_version, prior_market_path=prior_market_path, opening=opening,
            auto_prior_from=archive_path if auto_prior_market else None,
            daily_history=section.get("daily_history"), securities=section.get("universe", {}).get("symbols"),
            volume_history=section.get("volume_history"),
        )
        if volume_input := section.get("volume_input"):
            from .session_volume_catalog import validate_frozen_volume_input

            validate_frozen_volume_input(volume_input, market, active=section.get("volume_history"),
                                         prior=section.get("volume_history_by_clock"))
    result = _replay_loaded_first_triggers(
        raw, archive, price_basis_path=price_basis_path, delay_seconds=delay_seconds,
        capture_clock=capture_clock, volume_paths=volume_paths, input_basis=input_basis,
        input_volumes=input_volumes, include_lifecycle=include_lifecycle, scoped_security_ids=scoped_security_ids,
        normalized=normalized, opening=opening, discovery_version=discovery_version,
    )
    if section_hash is not None:
        result["cross_section_sha256"] = section_hash
    if discovery_version == "v2":
        result["prior_market_sha256"] = market["prior_market_sha256"]
    return result


def _replay_loaded_first_triggers(
    raw: bytes, archive: dict, *, delay_seconds: int = 900, capture_clock: bool = False,
    price_basis_path: Path | None = None, volume_paths: tuple[Path, ...] = (), input_basis: dict | None = None,
    input_volumes: tuple[dict, ...] = (), include_lifecycle: bool = False,
    scoped_security_ids: dict[str, str] | None = None, normalized: dict[str, Series] | None = None,
    opening: dict | None = None, diagnostic_opening: dict | None = None,
    discovery_version: str = "v1", thresholds=DEFAULT_THRESHOLDS,
    include_observations: bool = False,
) -> dict:
    h = archive["history"]
    start, cutoff = _time(h["start"]), _time(h["end"])
    feed = h["feed"]
    if feed not in {"sip", "boats"} or h.get("sampling_mode", "continuous_phase_prefix") != "continuous_phase_prefix":
        raise ValueError("first triggers require continuous phase coverage, not fixed-clock samples")
    clock = session_clock(start, Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA)
    window = clock.window
    if (window is None or window.phase == Phase.MAINTENANCE or window.start != start
            or not start + 2 * WINDOW <= cutoff <= window.end or (cutoff - start) % WINDOW
            or _time(archive["checked_at_utc"]) < cutoff):
        raise ValueError("first triggers require a full phase prefix with aligned windows")
    if h.get("phase_at_start", window.phase) != window.phase or h.get(
        "trade_date_at_start", window.trade_date.isoformat()
    ) != window.trade_date.isoformat():
        raise ValueError("phase prefix conflicts with its calendar identity")

    names = sorted(archive["quotes"])
    if "QQQ" not in names or set(names) != set(archive["trades"]):
        raise ValueError("first triggers require the same quote/trade coverage and QQQ")
    receipts = capture_receipts(archive, start=start, cutoff=cutoff, symbols=set(names)) if capture_clock else {}
    delay = timedelta(seconds=delay_seconds)
    if (price_basis_path is None) == (input_basis is None):
        raise ValueError("choose one source of phase price basis")
    basis_raw = (price_basis_path.read_bytes() if price_basis_path is not None else
                 json.dumps(input_basis, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())
    basis = json.loads(basis_raw)
    if basis["trade_date"] != window.trade_date.isoformat():
        raise ValueError("price basis trade date does not match")
    price_evidence = basis["symbols"]
    volumes, volume_hashes = {}, {}
    data_bytes = [path.read_bytes() for path in volume_paths] + [
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() for value in input_volumes
    ]
    for content in data_bytes:
        data = json.loads(content)
        time = data["clock_et"]
        if (not data.get("source") or data["feed"] != feed or data["phase"] != window.phase or time in volumes
                or (data.get("scope_plan_sha256") and (capture_clock or not scoped_security_ids
                    or h.get("scope_plan_sha256") != data["scope_plan_sha256"]))
                or (capture_clock and (data.get("modeled_delay") is not None
                                      or data.get("clock_basis") == "modeled_history"))):
            raise ValueError("incompatible first-trigger volume evidence")
        volumes[time] = data
        volume_hashes[time] = hashlib.sha256(content).hexdigest()

    series = {}
    for name in names:
        raw_quotes, raw_trades = archive["quotes"].pop(name), archive["trades"].pop(name)
        parsed = (normalized.pop(name) if normalized is not None else
                  _series(feed, raw_quotes, raw_trades, delay, verified=True,
                          receive_clock={slot: times[name] for slot, times in receipts.items()} if receipts else None))
        quotes, trades = (sorted(parsed.quotes, key=lambda q: (q.event_at, q.available_at)),
                          sorted(parsed.trades, key=lambda t: t.event_at))
        if any(not start <= row.event_at < cutoff for row in (*quotes, *trades)):
            raise ValueError("event lies outside the advertised phase prefix")
        series[name] = quotes, [q.event_at for q in quotes], trades, [t.event_at for t in trades]
    bench_quotes = [quote for quote in series["QQQ"][0] if quote.valid]
    bench_times = [quote.event_at for quote in bench_quotes]
    stocks = [name for name in names if name != "QQQ"]
    anchors = {name: _early_pair(series[name][0], bench_quotes, bench_times) for name in stocks}
    v2_anchors = anchors
    diagnostic = anchors
    if discovery_version == "v2":
        def qualified_anchors(cap):
            benchmark = [quote for quote in bench_quotes if quote_within_spread(quote, cap)]
            clocks = [quote.event_at for quote in benchmark]
            return {name: _early_pair(series[name][0], benchmark, clocks, cap) for name in stocks}

        v2_anchors = qualified_anchors(thresholds.max_spread)
        diagnostic = v2_anchors if thresholds.max_spread == DEFAULT_THRESHOLDS.max_spread else qualified_anchors(
            DEFAULT_THRESHOLDS.max_spread
        )
    identities = h.get("security_ids") or scoped_security_ids or {}
    windows, hits, observations = [], [], []
    transitions, latest, first_by_symbol = [], {}, {}
    seen = set()
    end = start
    observed = start
    while end < cutoff:
        if receipts:
            earlier = observed
            observed = max(observed, *receipts[end].values())
        end += WINDOW
        opening_window = end == start + WINDOW
        if opening_window and not include_observations:
            continue
        available = observed if receipts else end + delay
        if not receipts:
            earlier = available - WINDOW
        first_window = end - 2 * WINDOW
        time = end.astimezone(NYSE_TZ).time().isoformat()
        volume = volumes.get(time) or {}
        if volume and _time(volume["available_at_utc"]) > available:
            volume = {}  # Not yet known in this window. Do not backfill.
        days = comparable_dates(window, end) if volume else ()
        tail = {}
        for name, (quote, qt, trade, tt) in series.items():
            record = price_evidence.get(name) or {}
            known_at = record.get("verified_at_utc")
            verified = bool(record.get("source") and known_at is not None and _time(known_at) <= available)
            # The deadline is at least the latest receipt for its full prefix.
            # Each price check therefore needs exactly its last quote, even if
            # stale or crossed. Keep the first pair separately for the anchor.
            positions = {bisect_left(qt, end - WINDOW) - 1, bisect_left(qt, end) - 1}
            quotes_at_edges = tuple(quote[i] for i in sorted(positions) if i >= 0 and qt[i] >= first_window)
            tail[name] = Series(feed, quotes_at_edges,
                                trade[bisect_left(tt, first_window):bisect_left(tt, end)], True, verified)
        counts = Counter()
        for name in stocks:
            price, market = tail[name], tail["QQQ"]
            pair = anchors[name]
            def with_pair(pair):
                if not pair or max(q.event_at for q in pair) >= end - WINDOW:
                    return price, market
                return (Series(feed, _with_anchor(price.quotes, pair[0]), price.trades, True, price.price_basis_verified),
                        Series(feed, _with_anchor(market.quotes, pair[1]), market.trades, True, market.price_basis_verified))
            history = [
                volume.get("symbols", {}).get(name, {}).get(day)
                if not (h.get("universe_sha256") or volume.get("scope_plan_sha256")) or (identities.get(name) and
                    volume.get("security_ids", {}).get(name, {}).get(day) == identities[name])
                else None for day in reversed(days)
            ]
            kwargs = {"window": window, "cutoff": end, "available_at": available, "earlier_available_at": earlier,
                      "historical_dollars": history, "reference_close": price_evidence.get(name, {}).get("reference_close"),
                      "thresholds": thresholds}
            robust = discovery_version == "v2"
            result = baseline = DiscoveryResult("unavailable", "incomplete_windows")
            if not opening_window:
                result = evaluate_discovery(*with_pair(v2_anchors[name]), **kwargs, verify_benchmark_spread=robust)
                baseline = (evaluate_discovery(*with_pair(pair), **{**kwargs, "thresholds": DEFAULT_THRESHOLDS})
                            if include_observations and (robust or thresholds != DEFAULT_THRESHOLDS) else result)
            reference = None
            selected_anchor = "within_phase"
            if not opening_window and opening and name in opening:
                reference, first_gap = opening[name]
                if first_gap.state in ACTIVE and reference.opening_stock.available_at <= earlier:
                    gap_result = evaluate_discovery(
                        price, market, **kwargs, gap=reference,
                    )
                    result = merge_discovery(result, gap_result)
                    if result is gap_result:
                        selected_anchor = "opening_gap"
            if include_observations:
                end_pair = _window_quotes(price.quotes, market.quotes, end, available)
                own = {}
                fixed_gap = (diagnostic_opening or {}).get(name)
                gap_pair = (fixed_gap.reference.stock, fixed_gap.reference.benchmark) if fixed_gap else None
                for kind, origin in (("within_phase", diagnostic[name]), ("opening_gap", gap_pair)):
                    if (end_pair and origin and price.price_basis_verified and market.price_basis_verified
                            and quote_within_spread(end_pair[1], DEFAULT_THRESHOLDS.max_spread)
                            and all(q.event_at < end and q.available_at <= available for q in origin)):
                        a, b = origin
                        c, d = end_pair
                        own[kind] = {"excess": c.mid / a.mid - d.mid / b.mid, "anchor_prices": [a.mid, b.mid],
                                     "final_prices": [c.mid, d.mid],
                                     "final_quote_times_utc": [c.event_at.isoformat(), d.event_at.isoformat()]}
                observations.append({"symbol": name, "cutoff_utc": end.isoformat(),
                                     "available_at_utc": available.isoformat(), "price_intervals": own,
                                     "selected_anchor": selected_anchor,
                                     "v1": [baseline.state, baseline.direction], "v2": [result.state, result.direction]})
            if opening_window:
                continue
            counts[result.state] += 1
            key = (name, result.state)
            if result.state in ACTIVE and key not in seen:
                seen.add(key)
                hits.append({"symbol": name, "cutoff_utc": end.isoformat(), "available_at_utc": available.isoformat(),
                             **asdict(result)})
            if include_lifecycle:
                prior = latest.get(name)
                before = prior.get("state") if prior else None
                if result.state in ACTIVE or before in ACTIVE:
                    changed = before != result.state or prior and prior.get("direction") != result.direction
                    if changed:
                        if result.state not in ACTIVE:
                            change = "evidence_lost" if result.state == "unavailable" else "withdrawn"
                        elif before not in ACTIVE:
                            change = "returned" if name in first_by_symbol else "first_seen"
                        elif prior.get("direction") != result.direction:
                            change = "reversed"
                        else:
                            change = "confirmed" if result.state == "confirmed" else "weakened"
                        transition = {"symbol": name, "security_id": identities.get(name), "change": change,
                                      "prior_state": before, "state": result.state, "direction": result.direction,
                                      "reason": result.reason, "cutoff_utc": end.isoformat(),
                                      "available_at_utc": available.isoformat()}
                        first_by_symbol.setdefault(name, transition)
                        transitions.append(transition)
                        latest[name] = transition
        if not opening_window:
            windows.append({"cutoff_utc": end.isoformat(), "available_at_utc": available.isoformat(),
                            "counts": dict(sorted(counts.items()))})
    return {
        "contract": VERSION, "source": feed, "phase": window.phase, "trade_date": window.trade_date.isoformat(),
        "phase_completed": cutoff == window.end, "start_utc": start.isoformat(), "end_utc": cutoff.isoformat(),
        "archive_sha256": hashlib.sha256(raw).hexdigest(), "price_basis_sha256": hashlib.sha256(basis_raw).hexdigest(),
        "volume_sha256_by_clock": volume_hashes, "mode": "recorded_capture_replay" if receipts else "modeled_replay",
        "delay_seconds": None if receipts else delay_seconds, "windows": windows, "first_by_state": hits,
        **({"discovery_version": discovery_version} if discovery_version != "v1" else {}),
        **({"observations": observations} if include_observations else {}),
        **({"lifecycle": {"status": "ready", "transitions": transitions,
                         "tracked": {name: {"first": first_by_symbol[name], "last": last, "active": last["state"] in ACTIVE}
                                     for name, last in sorted(latest.items())}}} if include_lifecycle else {}),
    }
