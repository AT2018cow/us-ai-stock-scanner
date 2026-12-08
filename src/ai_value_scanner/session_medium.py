"""Point-in-time reference groups for the session medium-term review."""

from .decision.discovery import TICKER_PATTERN
from .decision.medium_term import classifications_asof, market_profile
from .decision.review import issuer_cik
from .session_replay import _time

SESSION_MEDIUM_REFERENCE = "session_medium_published_pool_v1"


def freeze_session_medium_reference(prior, baseline: dict) -> dict:
    """The denominator is the published decision pool, not the current movers."""
    return {"contract": SESSION_MEDIUM_REFERENCE, "manifest_sha256": baseline["manifest_sha256"],
            "trade_date": baseline["trade_date"], "available_at_utc": baseline["available_at_utc"],
            "records": {row.symbol: {"cik": issuer_cik(row.provenance.get("cik")),
                                     "sic": row.provenance.get("sic")} for row in prior}}


def medium_peer_inputs(dataset: dict, available) -> tuple[dict, dict]:
    """Keep archived members in the denominator even when their price is missing."""
    baseline = dataset.get("official_baseline") or {}
    reference = dataset.get("medium_peer_reference")
    if not reference:
        return {}, {}
    if (reference.get("contract") != SESSION_MEDIUM_REFERENCE or baseline.get("baseline_evidence") is not None
            or any(reference.get(k) != baseline.get(k) for k in ("manifest_sha256", "trade_date", "available_at_utc"))
            or not baseline.get("manifest_sha256") or _time(reference["available_at_utc"]) > available
            or set(reference["records"]) != set(baseline["universe"])):
        raise ValueError("medium-term reference differs from the point-in-time official pool")
    peers, stored = {}, []
    known_at = reference["available_at_utc"]
    for symbol, row in reference["records"].items():
        cik = issuer_cik(row.get("cik"))
        if not TICKER_PATTERN.fullmatch(symbol) or cik != issuer_cik(baseline["universe"].get(symbol)):
            raise ValueError("medium-term peer identity differs from the official pool")
        if cik:
            peers[symbol] = cik
            stored.append({"cik": cik, "sic": row.get("sic"), "known_at_utc": known_at})
    groups = classifications_asof(stored, available)
    # A new issuer may be compared with an archived industry, but it does not
    # change that denominator. An ambiguous old classification stays unknown.
    archived_issuers = set(peers.values())
    live_securities = dataset["universe"]["symbols"]
    new_groups = classifications_asof((
        {"cik": row.get("cik"), "sic": row.get("metrics", {}).get("sic"), "known_at_utc": row["available_at_utc"]}
        for symbol, row in dataset.get("filings", {}).items() if row.get("source") and row.get("accession")
        and issuer_cik(row.get("cik")) is not None and issuer_cik(row.get("cik")) not in archived_issuers
        and issuer_cik(row.get("cik")) == issuer_cik(live_securities.get(symbol, {}).get("cik"))
    ), available)
    return peers, {**new_groups, **groups}


def medium_peer_names(dataset: dict, targets, available) -> list[str]:
    peers, groups = medium_peer_inputs(dataset, available)
    securities = dataset["universe"]["symbols"]
    target_groups = {groups.get(issuer_cik(securities.get(symbol, {}).get("cik"))) for symbol in targets} - {None}
    return sorted(symbol for symbol, cik in peers.items() if groups.get(cik) in target_groups
                  and issuer_cik(securities.get(symbol, {}).get("cik")) == cik and securities[symbol].get("security_id"))


def bound_medium_profiles(dataset: dict, peers: dict, names, *, session, available) -> dict:
    out = {}
    securities = dataset["universe"]["symbols"]
    for symbol in names:
        security = securities.get(symbol, {})
        if not security.get("security_id") or issuer_cik(security.get("cik")) != peers[symbol]:
            continue
        row = dataset.get("medium_peer_daily_history", {}).get(symbol) or dataset.get("daily_history", {}).get(symbol)
        if (not row or row.get("feed") != "sip" or not row.get("source") or not row.get("available_at_utc")
                or _time(row["available_at_utc"]) > available
                or row.get("security_id", security["security_id"]) != security["security_id"] or "splits" not in row):
            continue
        out[symbol] = market_profile(row["bars"], session, splits=row["splits"])
    return out
