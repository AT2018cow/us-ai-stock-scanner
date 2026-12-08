"""Freeze eligible listed shares with SEC and Alpaca security identities."""

import csv
import json
import re
from collections import Counter
from datetime import datetime
from io import StringIO
from typing import Iterable

from .decision.discovery import TICKER_PATTERN
from .decision.review import issuer_cik

UNIVERSE_VERSION = "listed_common_shares_v1"
# Only explicit share classes are admitted. The directory also covers units,
# ADRs, rights and other securities listed alongside ordinary shares.
COMMON = re.compile(r"\b(?:common\s+(?:stock|shares?)|ordinary\s+shares?)\b", re.I)
OTHER = re.compile(r"\b(?:warrants?|rights|units|preferred|preference|depositary|depository|notes|debentures)\b", re.I)


def frozen_universe_bytes(universe: dict) -> bytes:
    return json.dumps(universe, ensure_ascii=False, indent=2).encode("utf-8")


def session_eligible_symbols(symbols: dict, phase: str) -> set[str]:
    """Same observed listing scope for capture and independent peer research."""
    return {symbol for symbol, item in symbols.items() if symbol != "QQQ" and (
        phase != "overnight" or item.get("overnight_tradable") is True and item.get("overnight_halted") is not True
    )}


def parse_symbol_directory(text: str, *, nasdaq: bool) -> list[dict]:
    field = "Symbol" if nasdaq else "ACT Symbol"
    table = csv.DictReader(StringIO(text), delimiter="|")
    required = {field, "Security Name", "ETF", "Test Issue", "Round Lot Size"}
    required.add("NextShares" if nasdaq else "Exchange")
    if not required.issubset(table.fieldnames or []):
        raise ValueError("invalid US symbol directory header")
    rows = []
    for row in table:
        if row[field].startswith("File Creation Time:"):
            break
        symbol = row[field].strip().upper()
        # The full listing may contain class syntax the data adapter cannot
        # address. Do not guess an alias that could bind to a different asset.
        language = "NASDAQ" if nasdaq else row["Exchange"]
        lot = row["Round Lot Size"]
        rows.append({"symbol": symbol, "listing_name": row["Security Name"].strip(),
                     "exchange_directory": language, "etf": row["ETF"] != "N",
                     "nextshares": nasdaq and row["NextShares"] != "N", "test_issue": row["Test Issue"] != "N",
                     "round_lot_shares": int(lot) if lot and lot.isascii() and lot.isdigit() else None})
    else:
        raise ValueError("symbol directory completion footer missing")
    return rows


def freeze_listed_universe(
    listings: Iterable[dict], sec_rows: Iterable[dict], assets: Iterable[dict], *,
    observed_at: datetime, source_hashes: dict, watchlist: Iterable[dict] = (),
) -> dict:
    if observed_at.utcoffset() is None:
        raise ValueError("universe snapshot requires a timezone-aware observation")
    issuer_candidates = {}
    for row in sec_rows:
        symbol, cik = str(row.get("symbol") or "").strip().upper(), issuer_cik(row.get("cik"))
        if cik:
            issuer_candidates.setdefault(symbol, set()).add(cik)
    brokerage = {}
    for asset in assets:
        asset_id = asset.get("id")
        symbol = str(asset.get("symbol") or "").strip().upper()
        if asset_id and symbol:
            brokerage.setdefault(symbol, {})[str(asset_id)] = asset
    themes = {}
    for row in watchlist:
        symbol = str(row.get("symbol") or "").strip().upper()
        if symbol and str(row.get("enabled")) == "1":
            themes.setdefault(symbol, set()).add((row.get("bucket") or "", row.get("etfs") or ""))
    listing_rows = {}
    for row in listings:
        listing_rows.setdefault(row["symbol"], []).append(row)

    symbols, excluded = {}, {}
    for symbol, entries in sorted(listing_rows.items()):
        row = entries[0]
        candidates = issuer_candidates.get(symbol, set())
        asset_ids = brokerage.get(symbol, {})
        if len(entries) != 1:
            reason = "listing_symbol_ambiguous"
        elif not TICKER_PATTERN.fullmatch(symbol):
            reason = "unsupported_ticker_notation"
        elif row["etf"] or row["nextshares"] or row["test_issue"]:
            reason = "fund_or_test_issue"
        elif not COMMON.search(row["listing_name"]) or OTHER.search(row["listing_name"].split(" - ")[-1]):
            reason = "ordinary_share_class_unverified"
        elif len(candidates) != 1:
            reason = "sec_issuer_ambiguous" if candidates else "sec_issuer_missing"
        elif len(asset_ids) != 1:
            reason = "market_identity_ambiguous" if asset_ids else "market_identity_missing"
        else:
            identifier, asset = next(iter(asset_ids.items()))
            if (asset.get("class") != "us_equity" or asset.get("status") != "active"
                    or asset.get("tradable") is not True):
                reason = "brokerage_asset_ineligible"
            else:
                attributes = asset.get("attributes")
                night_tradable = asset.get("overnight_tradable")
                night_halted = asset.get("overnight_halted")
                if isinstance(attributes, list):
                    if not isinstance(night_tradable, bool):
                        night_tradable = "overnight_tradable" in attributes
                    if not isinstance(night_halted, bool):
                        night_halted = "overnight_halted" in attributes
                symbols[symbol] = {
                    "company_name": row["listing_name"],
                    "security_id": f"alpaca:{identifier}",
                    "security_type": "common_stock",
                    "cik": next(iter(candidates)),
                    "exchange": asset.get("exchange"),
                    "round_lot_shares": row["round_lot_shares"],
                    "overnight_tradable": night_tradable if isinstance(night_tradable, bool) else None,
                    "overnight_halted": night_halted if isinstance(night_halted, bool) else None,
                    "theme_memberships": sorted(themes.get(symbol, ())),
                }
                continue
        excluded[symbol] = reason
    return {
        "contract": UNIVERSE_VERSION,
        "source": "Nasdaq Trader listed directories, SEC ticker map, Alpaca active assets",
        "available_at_utc": observed_at.isoformat(),
        "source_sha256": source_hashes,
        "listing_count": len(listing_rows),
        "symbols": symbols,
        "excluded": excluded,
        "exclusion_counts": dict(Counter(excluded.values())),
    }
