"""Build opening-gap price anchors from the neighboring trading window."""

import hashlib
import json
import re
from datetime import timedelta
from pathlib import Path

from .session_calendar import Phase, TradingWindow, trading_windows
from .session_discovery import BENCHMARK_MAX_SKEW, WINDOW, GapReference, Quote
from .session_replay import _series, _time


def _adjacent_phase(window: TradingWindow) -> TradingWindow | None:
    days = (window.trade_date - timedelta(days=1), window.trade_date)
    return max((part for day in days for part in trading_windows(day, window.venue)
                if part.phase != Phase.MAINTENANCE and part.end <= window.start),
               key=lambda part: part.end, default=None)


def sealed_adjacent_archive(current: Path, *, window: TradingWindow, feed: str) -> tuple[Path, str] | None:
    """Find the exact boundary archive in a standard capture tree, including its seal."""
    current = current.absolute()
    phase_dir = current.parent
    if (phase_dir.name, phase_dir.parent.name, phase_dir.parent.parent.name) != (
        window.phase, window.trade_date.isoformat(), feed,
    ):
        return None
    prior = _adjacent_phase(window)
    if prior is None:
        return None
    feed_dir = phase_dir.parent.parent
    candidate = (feed_dir / prior.trade_date.isoformat() / prior.phase
                 / f"archive_{prior.end:%Y%m%dT%H%M%SZ}.json")
    seal = candidate.with_suffix(".sha256.json")
    if (not candidate.is_file() or not seal.is_file() or candidate.is_symlink() or seal.is_symlink()
            or not candidate.resolve().is_relative_to(feed_dir.resolve())):
        return None
    checksum = json.loads(seal.read_bytes())
    digest = checksum.get("sha256") if isinstance(checksum, dict) else None
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("invalid adjacent capture archive seal")
    return candidate, digest


def load_gap_references(path: Path, *, window, feed: str, identities: dict, price_basis: dict,
                        daily_history: dict, delay: timedelta, capture_clock: bool,
                        expected_sha256: str | None = None) -> tuple[str, dict]:
    from .session_capture import SLICE_VERSION, load_market_archive, read_market_slice

    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("adjacent capture archive checksum mismatch")
    if json.loads(raw).get("version") == SLICE_VERSION:
        item = read_market_slice(path, expected_sha256=digest)
        source_feed, source_day, source_phase, _ = item.identity
        archive = {"history": {"feed": source_feed, "trade_date_at_start": source_day,
                               "phase_at_start": source_phase, "start": item.start.isoformat(),
                               "end": item.end.isoformat(), "security_ids": item.security_ids,
                               "capture_slices": [{"start": item.start.isoformat(), "received_by_symbol": {
                                   name: item.receipt.isoformat() for name in item.quotes}}]},
                   "checked_at_utc": item.receipt.isoformat(), "quotes": item.quotes}
    else:
        checked, archive = load_market_archive(path, tail_windows=1)
        if checked != raw:
            raise ValueError("opening gap archive changed before it was opened")
    history = archive["history"]
    prior = _adjacent_phase(window)
    if (prior is None or history["feed"] != feed or _time(history["end"]) != prior.end
            or not prior.start <= _time(history["start"]) <= prior.end - WINDOW
            or _time(archive["checked_at_utc"]) < prior.end
            or history.get("phase_at_start", prior.phase) != prior.phase
            or history.get("trade_date_at_start", prior.trade_date.isoformat()) != prior.trade_date.isoformat()):
        raise ValueError("opening gap archive must end at the adjacent trading phase")
    old_ids = history.get("security_ids") or {}
    edge = prior.end - WINDOW
    receipt = next((item["received_by_symbol"] for item in history.get("capture_slices", ())
                    if _time(item["start"]) == edge), {})
    marks = {}
    for name, rows in archive["quotes"].items():
        basis = price_basis.get(name) or {}
        prices = daily_history.get(name) or {}
        same_shares = name == "QQQ" or identities.get(name) and identities[name] == old_ids.get(name)
        if not same_shares or not basis.get("source"):
            continue
        if prior.trade_date != window.trade_date and (
            "splits" not in prices or any(prior.trade_date.isoformat() < item[0] <= window.trade_date.isoformat()
                                          for item in prices["splits"])
        ):
            continue
        known = _time(receipt[name]) if capture_clock and name in receipt else None
        if capture_clock and (known is None or not prior.end <= known <= _time(archive["checked_at_utc"])):
            continue
        edge_rows = [row for row in rows if edge <= _time(row["t"]) < prior.end]
        record = max(edge_rows, key=lambda row: _time(row["t"]), default=None)
        if record is None:
            continue
        series = _series(feed, [record], [], delay, verified=True, receive_clock={edge: known} if known else None)
        quote = series.quotes[0]
        verified_at = _time(basis["verified_at_utc"])
        marks[name] = Quote(quote.event_at, max(quote.available_at, verified_at), quote.bid, quote.ask,
                            quote.bid_size, quote.ask_size)
    benchmark = marks.pop("QQQ", None)
    if benchmark is None or not benchmark.valid:
        return digest, {}
    return digest, {
        name: GapReference(quote, benchmark, "adjacent_phase_end", digest)
        for name, quote in marks.items() if quote.valid and abs(quote.event_at - benchmark.event_at) <= BENCHMARK_MAX_SKEW
    }


def closing_auction_references(archive: dict, *, raw_sha256: str, securities: dict,
                               window, cutoff, available, capture_clock, delay_seconds) -> dict:
    """Auction prints use the regular close as their reference clock and retain actual arrival."""
    if window.phase != Phase.POST_MARKET or archive["history"]["feed"] != "sip":
        return {}
    from .session_auction import auction_prints

    market = {
        "feed": "sip", "phase": window.phase, "trade_date": window.trade_date.isoformat(),
        "mode": "recorded_capture" if capture_clock else "historical_research",
        "modeled_delay_seconds": delay_seconds, "cutoff_utc": cutoff.isoformat(),
        "available_at_utc": available.isoformat(),
        "rows": [{"symbol": name, "current_quote": {"event_at_utc": cutoff.isoformat()}}
                 for name in (*securities, "QQQ")],
    }
    prints = auction_prints(archive, market, securities, (*securities, "QQQ"), include_benchmark=True)
    benchmark = prints.pop("QQQ", None)
    if benchmark is None:
        return {}

    def quote(record):
        return Quote(window.start, _time(record["available_at_utc"]), record["price"], record["price"],
                     record["size"], record["size"])

    return {name: GapReference(quote(record), quote(benchmark), "listing_venue_closing_auction", raw_sha256,
                                (record["event_at_utc"], benchmark["event_at_utc"]))
            for name, record in prints.items()}
