"""Reconstruct a research-only baseline from validated frozen SIP daily features."""

from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import re

import pandas as pd

from ..config import load_config
from ..decision.discovery import TICKER_PATTERN
from ..decision.integrated import build_stock_decisions, select_weekly_attention
from ..decision.review import issuer_cik
from ..decision.universe import apply_price_liquidity_prefilter
from ..features.peer_valuation import compute_peer_relative_valuation
from ..market_calendar import is_session_day, session_close_utc
from ..market_data import SIP_PUBLICATION_DELAY
from .session_baseline import DATASET_CLOCK, FROZEN_DATASET_SCOPES
from .top15_backtest import market_group


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _signal_feature(column: str) -> bool:
    # None of the persisted outcomes can enter the feature frame, even if
    # they are malformed or do not conform to the registered horizon list.
    return not re.match(r"^(?:fwd_|label_|qqq_(?:return|label)_)", column)


def read_frozen_sip_dataset(dataset: Path, decision_date: str, config_path: Path, *, asof: datetime) -> dict:
    day = date.fromisoformat(decision_date)
    if not is_session_day(day) or asof.utcoffset() is None:
        raise ValueError("dataset comparison requires a trading date and an aware clock")
    available = session_close_utc(day) + SIP_PUBLICATION_DELAY
    if available > asof:
        raise ValueError("frozen daily baseline must predate the decision cutoff")
    meta_path = dataset.with_suffix(".meta.json")
    metadata_raw = meta_path.read_bytes()
    metadata = json.loads(metadata_raw)
    marker = json.loads((dataset.parent / "success.json").read_bytes())
    dataset_hash, metadata_hash = _sha(dataset), hashlib.sha256(metadata_raw).hexdigest()
    if (marker.get("sha256"), marker.get("metadata_sha256")) != (dataset_hash, metadata_hash):
        raise ValueError("frozen dataset checksum mismatch")
    if (metadata.get("market_data_feed") != "sip" or metadata.get("official_market_mode") != "sip_eod"
            or metadata.get("pre_strategy_cross_section") is not True):
        raise ValueError("dataset must have frozen SIP features before the strategy filter")
    pieces = []
    for chunk in pd.read_csv(dataset, chunksize=5000, low_memory=False, dtype={"cik": str}, usecols=_signal_feature):
        piece = chunk.loc[chunk["signal_date"].eq(decision_date)]
        if not piece.empty:
            pieces.append(piece)
    if not pieces:
        raise ValueError("frozen dataset has no rows for this trading date")
    frame = pd.concat(pieces, ignore_index=True)
    sources = frame["watchlist_source"].unique().tolist()
    if frame["symbol"].duplicated().any() or not frame["market_data_feed"].eq("sip").all() or len(sources) != 1:
        raise ValueError("invalid symbols, feed or mixed watchlist evidence in the frozen date")
    source, = sources
    if isinstance(source, str) and source.startswith("snapshot:") and re.search(r"@\d{4}-\d{2}-\d{2}$", source):
        if date.fromisoformat(source[-10:]) > day:
            raise ValueError("historical watchlist postdates signal")
        kind = "pit_watchlist"
    elif source == "union_superset_approx":
        kind = "approximate_watchlist"
    else:
        raise ValueError("unrecognized frozen watchlist basis")
    identities = {}
    for row in frame.to_dict(orient="records"):
        symbol, cik = row["symbol"], issuer_cik(row["cik"])
        if not isinstance(symbol, str) or not TICKER_PATTERN.fullmatch(symbol) or not cik:
            raise ValueError("invalid security identity in frozen SIP dataset")
        name = row.get("company_name", row.get("name", symbol))
        identities[symbol] = (cik, name if isinstance(name, str) and name else symbol)
    # Date-only filings on the day of the close cannot prove publication
    # before that close. Filter before rebuilding any peer comparators.
    filed = pd.to_datetime(frame["fundamental_data_asof"], errors="coerce", utc=True)
    market_day = pd.to_datetime(frame["market_asof"], errors="coerce", utc=True)
    signal = pd.Timestamp(day, tz="UTC")
    valid = filed.lt(signal) & market_day.eq(signal)
    complete = frame.loc[valid].copy()
    config = load_config(str(config_path))
    eligible, _ = apply_price_liquidity_prefilter(
        complete, min_price=config.min_price, min_dollar_volume=config.min_dollar_volume, market_data_feed="sip",
    )
    if eligible.empty or config.official_market_mode != "sip_eod":
        raise ValueError("SIP mode and a nonempty validated decision cross-section are required")
    eligible = eligible.copy()
    for key, values in compute_peer_relative_valuation(eligible).items():
        eligible[key] = values
    decisions = build_stock_decisions(eligible, decision_date=day, generated_at_utc=available.isoformat(),
                                      policy_version=config.decision_policy_version)
    members = [decision.symbol for decision in select_weekly_attention(decisions, cap=15)]
    ratios = frame["qqq_price_to_sma200"].dropna().unique().tolist()
    returns = frame["qqq_trailing_return_60d"].dropna().unique().tolist()
    if len(ratios) > 1 or len(returns) > 1:
        raise ValueError("inconsistent benchmark features within the same dataset date")
    evidence = {
        "signal_date": decision_date, "clock": DATASET_CLOCK, "first_readable_at_utc": None,
        "modeled_available_at_utc": available.isoformat(), "dataset_sha256": dataset_hash,
        "metadata_sha256": metadata_hash, "config_sha256": _sha(config_path),
        "watchlist_source": source, "watchlist_kind": kind,
        "baseline_regime": market_group(ratios[0] if ratios else None, returns[0] if returns else None),
        "dataset_rows": len(frame), "point_in_time_rows": len(complete), "eligible_rows": len(eligible),
        "comparison_scope": "within_frozen_pool_only",
    }
    evidence["manifest_sha256"] = hashlib.sha256(json.dumps(
        [evidence, members, sorted(identities.items())], sort_keys=True, allow_nan=False,
    ).encode()).hexdigest()
    return {"decision_date": decision_date, "scope": FROZEN_DATASET_SCOPES[kind], "daily_symbols": members,
            "decisions": decisions, "identities": identities, "baseline_evidence": evidence}
