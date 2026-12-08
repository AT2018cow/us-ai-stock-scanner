"""Prepare cutoff-bound SEC inputs with the scanner's financial reconstruction."""

from datetime import datetime, timezone

from ..config import ScanConfig
from ..decision.review import issuer_cik
from ..scanner import compute_one_fundamental, latest_periodic_filing
from .provenance import canonical_json_bytes, sha256_hex


class FilingIssuerMismatch(ValueError):
    """Returned provider record does not prove the requested issuer."""


def _accepted(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        timestamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return timestamp.astimezone(timezone.utc) if timestamp.utcoffset() is not None else None


def session_visible_accessions(submissions: dict, cutoff: datetime) -> dict[str, tuple[int, datetime]]:
    if cutoff.utcoffset() is None:
        raise ValueError("SEC submission cutoff requires a timezone")
    recent = submissions.get("filings", {}).get("recent", {})
    ids = recent.get("accessionNumber", [])
    accepted = recent.get("acceptanceDateTime", [])
    if not accepted or len(accepted) != len(ids):
        return {}
    visible = {}
    for index, (accession, raw) in enumerate(zip(ids, accepted)):
        stamp = _accepted(raw)
        if accession and stamp is not None and stamp <= cutoff:
            if accession in visible and visible[accession][1] != stamp:
                raise ValueError("conflicting SEC acceptance dates")
            visible[accession] = (index, stamp)
    return visible


def reconstruct_session_filing(
    symbol: str, cik: str, config: ScanConfig, *, cutoff: datetime,
    submissions: dict, companyfacts: dict,
) -> dict | None:
    """Use only accessions with an affirmative, timestamped SEC publication.

    This is a reconstruction from current SEC records and acceptance clocks.
    It does not certify byte-for-byte availability of historical Company Facts.
    """
    normalized = issuer_cik(cik)
    if cutoff.utcoffset() is None or not normalized:
        raise ValueError("a valid issuer and a timezone-aware cutoff are required")
    if any(issuer_cik(payload.get("cik")) != normalized for payload in (submissions, companyfacts)):
        raise FilingIssuerMismatch("SEC payloads belong to a different issuer")
    recent = submissions.get("filings", {}).get("recent", {})
    ids = recent.get("accessionNumber", [])
    visible = session_visible_accessions(submissions, cutoff)
    if not visible:
        return None
    indices = [index for index, _ in sorted(visible.values(), key=lambda item: item[1], reverse=True)]
    asof_submissions = {
        **submissions,
        "filings": {
            "recent": {key: [values[i] for i in indices] for key, values in recent.items()
                       if isinstance(values, list) and len(values) == len(ids)},
        },
    }
    periodic = latest_periodic_filing(asof_submissions, include_identity=True)
    if periodic is None:
        return None
    fields = {
        taxonomy: {
            tag: {
                **row, "units": {unit: [fact for fact in rows if fact.get("accn") in visible]
                                 for unit, rows in row.get("units", {}).items()},
            } for tag, row in tags.items()
        } for taxonomy, tags in companyfacts.get("facts", {}).items()
    }
    asof_facts = {**companyfacts, "facts": fields}
    metrics = compute_one_fundamental(
        symbol, normalized, config, asof_submissions, asof_facts, allow_edgartools_fallback=False,
    )
    if metrics["fundamental_facts_cover_latest_periodic"] is not True:
        return None
    facts_acceptances = [
        visible[fact["accn"]][1] for tags in fields.values() for row in tags.values()
        for facts in row["units"].values() for fact in facts
    ]
    latest_known = max([visible[periodic["accession"]][1], *facts_acceptances])
    return {
        "source": "sec_accession_acceptance_reconstruction",
        "available_at_utc": latest_known.isoformat(),
        "accession": periodic["accession"], "filing_date": periodic["filed"], "cik": normalized,
        "submissions_sha256": sha256_hex(canonical_json_bytes(asof_submissions)),
        "companyfacts_sha256": sha256_hex(canonical_json_bytes(asof_facts)),
        "metrics": metrics,
    }
