"""Read explicit archival SIP comparisons without inventing a publication receipt."""

from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import re

from ..market_calendar import is_session_day, session_close_utc
from ..market_data import SIP_PUBLICATION_DELAY
from ..reporting.publication import validate_publication_reports, validate_publication_timing
from ..reporting.snapshot import snapshot_identity

PUBLISHED_SCOPE = "archived_shortlist_and_predeclared_sample"
RECONSTRUCTED_SCOPE = "reconstructed_sip_archive_and_predeclared_sample"
RECONSTRUCTED_CLOCK = "archived_generation_only"
FROZEN_DATASET_SCOPES = {
    "pit_watchlist": "frozen_sip_dataset_pit_watchlist",
    "approximate_watchlist": "frozen_sip_dataset_approximate_watchlist",
}
DATASET_CLOCK = "frozen_daily_features"
RESEARCH_SCOPES = {RECONSTRUCTED_SCOPE, *FROZEN_DATASET_SCOPES.values()}


def session_config_sha256(config) -> str:
    return sha256(json.dumps(vars(config), sort_keys=True, default=str).encode()).hexdigest()


def validate_research_baseline(evidence: object, *, scope: str, asof: datetime) -> datetime:
    if scope == RECONSTRUCTED_SCOPE:
        return validate_reconstructed_evidence(evidence, asof=asof)
    if (not isinstance(evidence, dict) or evidence.get("clock") != DATASET_CLOCK
            or "first_readable_at_utc" not in evidence or evidence["first_readable_at_utc"] is not None
            or FROZEN_DATASET_SCOPES.get(evidence.get("watchlist_kind")) != scope
            or evidence.get("baseline_regime") not in {"up", "down", "mixed", "unknown"}
            or not all(isinstance(evidence.get(key), str) and re.fullmatch(r"[a-f0-9]{64}", evidence[key])
                       for key in ("manifest_sha256", "dataset_sha256", "metadata_sha256", "config_sha256"))):
        raise ValueError("invalid frozen daily dataset baseline evidence")
    day = date.fromisoformat(evidence["signal_date"])
    modeled = datetime.fromisoformat(evidence["modeled_available_at_utc"])
    if (not is_session_day(day) or modeled != session_close_utc(day) + SIP_PUBLICATION_DELAY or modeled > asof):
        raise ValueError("frozen daily baseline must predate the decision cutoff")
    return modeled


def validate_reconstructed_evidence(evidence: object, *, asof: datetime) -> datetime:
    if (not isinstance(evidence, dict) or evidence.get("clock") != RECONSTRUCTED_CLOCK
            or "first_readable_at_utc" not in evidence or evidence["first_readable_at_utc"] is not None
            or not isinstance(evidence.get("generated_at_utc"), str)
            or not all(isinstance(evidence.get(key), str) and re.fullmatch(r"[a-f0-9]{64}", evidence[key])
                       for key in ("manifest_sha256", "decisions_sha256", "ticker_map_sha256"))):
        raise ValueError("invalid reconstructed SIP baseline evidence")
    generated = datetime.fromisoformat(evidence["generated_at_utc"].replace("Z", "+00:00"))
    if generated.utcoffset() is None or generated > asof:
        raise ValueError("reconstructed SIP baseline generation is not available at the cutoff")
    return generated


def read_reconstructed_sip_baseline(root: Path, decision_date: str, *, asof: datetime) -> dict:
    """Use a specific generated archive, never an as-of/latest publication lookup."""
    if asof.utcoffset() is None:
        raise ValueError("reconstructed comparison cutoff requires a timezone")
    day = date.fromisoformat(decision_date)
    if day.isoformat() != decision_date:
        raise ValueError("reconstructed comparison requires a canonical ISO date")
    archive = root / decision_date / "production"
    if not archive.resolve().is_relative_to(root.resolve()):
        raise ValueError("reconstructed comparison lies outside its archive root")
    raw = (archive / "run_manifest.json").read_bytes()
    manifest = json.loads(raw)
    if not isinstance(manifest, dict):
        raise ValueError("reconstructed comparison manifest is not an object")
    identity = snapshot_identity(manifest)
    if (identity["decision_date"], identity["strategy_style"]) != (decision_date, "production"):
        raise ValueError("reconstructed comparison has a different snapshot identity")
    validate_publication_timing(day, manifest, None, now_utc=asof, require_sip=True)
    validate_publication_reports(archive, manifest, require_sip=True)
    manifest_sha256 = sha256(raw).hexdigest()
    return {
        "decision_date": decision_date, "snapshot_dir": archive.relative_to(root).as_posix(),
        "manifest_sha256": manifest_sha256,
        "baseline_evidence": {
            "clock": RECONSTRUCTED_CLOCK, "generated_at_utc": manifest["generated_at_utc"],
            "first_readable_at_utc": None, "manifest_sha256": manifest_sha256,
            "decisions_sha256": sha256((archive / "decisions.jsonl").read_bytes()).hexdigest(),
            "ticker_map_sha256": sha256((archive / "ticker_map_rows.json").read_bytes()).hexdigest(),
        },
    }
