"""Archive the source files and eligible shares for the 23-hour candidate pool."""

import argparse
import csv
import hashlib
import json
import os
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

import requests
from dotenv import dotenv_values

from ai_value_scanner.session_universe import freeze_listed_universe, frozen_universe_bytes, parse_symbol_directory

ROOT = Path(__file__).resolve().parents[1]
LISTINGS = "https://www.nasdaqtrader.com/dynamic/SymDir/"
TICKERS = "https://www.sec.gov/files/company_tickers_exchange.json"
BROKERAGE = {"https://paper-api.alpaca.markets", "https://api.alpaca.markets"}


def _sec_records(payload: dict) -> list[dict]:
    indexes = {key: payload["fields"].index(key) for key in ("ticker", "cik")}
    return [{"symbol": row[indexes["ticker"]], "cik": row[indexes["cik"]]} for row in payload["data"]]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--watchlist", type=Path, default=ROOT / "data" / "ai_watchlist.csv")
    parser.add_argument("--sec-map", type=Path, help="Use a source-specific archived ticker map instead of retrieving one")
    args = parser.parse_args()
    if args.output_dir.exists() or "decisions" in args.output_dir.resolve().parts:
        parser.error("select a new directory outside the official decisions tree")
    env = dotenv_values(ROOT / ".env")
    host = (env.get("ALPACA_API_ENDPOINT") or "").rstrip("/")
    host = host.removesuffix("/v2")
    if host not in BROKERAGE or not env.get("ALPACA_API_KEY") or not env.get("ALPACA_API_SECRET"):
        parser.error("Alpaca read-only asset endpoint and credentials are required in .env")
    if args.sec_map is None and not env.get("SEC_USER_AGENT"):
        parser.error("SEC_USER_AGENT is needed when retrieving the current SEC ticker map")

    with requests.Session() as session:
        def read(url, *, headers=None, params=None):
            response = session.get(url, headers=headers, params=params, timeout=30, allow_redirects=False)
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError("unexpected listing response status")
            return response.content

        source = {name: read(LISTINGS + name) for name in ("nasdaqlisted.txt", "otherlisted.txt")}
        source["sec_tickers.json"] = (args.sec_map.read_bytes() if args.sec_map else
                                     read(TICKERS, headers={"User-Agent": env["SEC_USER_AGENT"]}))
        source["broker_assets.json"] = read(
            host + "/v2/assets", params={"status": "active", "asset_class": "us_equity"},
            headers={"APCA-API-KEY-ID": env["ALPACA_API_KEY"], "APCA-API-SECRET-KEY": env["ALPACA_API_SECRET"]},
        )
    if args.watchlist.is_file():
        source["watchlist.csv"] = args.watchlist.read_bytes()
    listings = [
        row for name in ("nasdaqlisted.txt", "otherlisted.txt")
        for row in parse_symbol_directory(source[name].decode("utf-8-sig"), nasdaq=name == "nasdaqlisted.txt")
    ]
    assets, sec = (json.loads(source[k]) for k in ("broker_assets.json", "sec_tickers.json"))
    stamp = datetime.now(timezone.utc)
    universe = freeze_listed_universe(
        listings, _sec_records(sec) if isinstance(sec, dict) else sec, assets, observed_at=stamp,
        source_hashes={name: hashlib.sha256(data).hexdigest() for name, data in source.items()},
        watchlist=csv.DictReader(StringIO(source.get("watchlist.csv", b"").decode("utf-8-sig"))),
    )
    universe["sec_mapping_origin"] = "archived_map" if args.sec_map else "SEC current ticker and exchange file"
    args.output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output_dir.parent) as staging:
        working = Path(staging) / "snapshot"
        working.mkdir()
        for name, data in source.items():
            (working / name).write_bytes(data)
        (working / "universe.json").write_bytes(frozen_universe_bytes(universe))
        os.rename(working, args.output_dir)
    print(json.dumps({"captured_at": stamp.isoformat(), "directory_rows": universe["listing_count"],
                      "eligible": len(universe["symbols"]), "excluded": universe["exclusion_counts"],
                      "output": str(args.output_dir)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
