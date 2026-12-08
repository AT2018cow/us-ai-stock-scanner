"""Predeclare a bounded market scope with explicit baseline provenance."""

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from ai_value_scanner.decision.discovery import TICKER_PATTERN
from ai_value_scanner.decision.review import issuer_cik
from ai_value_scanner.reporting.publication import read_publication_asof
from ai_value_scanner.reporting.snapshot import load_snapshot_decisions
from ai_value_scanner.research.session_baseline import PUBLISHED_SCOPE, RECONSTRUCTED_SCOPE, read_reconstructed_sip_baseline
from ai_value_scanner.research.session_dataset_reference import read_frozen_sip_dataset
from ai_value_scanner.research.session_economics import SCOPE_PLAN_VERSION
from ai_value_scanner.session_calendar import Phase, Venue, session_clock
from ai_value_scanner.session_replay import _time

ROOT = Path(__file__).resolve().parents[1]


def plan_scope(root: Path, *, cutoff: datetime, feed: str, delay_seconds: int, outside: list[str],
               pool_count: int, reconstructed_sip_session: str | None = None,
               frozen_dataset: Path | None = None, frozen_session: str | None = None,
               config_path: Path = ROOT / "configs/config.production.json") -> dict:
    if cutoff.utcoffset() is None:
        raise ValueError("scope cutoff requires a timezone")
    cutoff = cutoff.astimezone(timezone.utc)
    venue = Venue.BOATS if feed == "boats" else Venue.NYSE_ARCA
    clock = session_clock(cutoff - timedelta(microseconds=1), venue)
    if (
        not clock.window or clock.phase == Phase.MAINTENANCE or delay_seconds < 0
        or feed not in {"boats", "sip"} or pool_count < 0
        or cutoff < clock.window.start + timedelta(minutes=12)
        or any(not TICKER_PATTERN.fullmatch(s) or s == "QQQ" for s in outside)
    ):
        raise ValueError("scope requires a valid historical phase, symbols and delay")
    asof = cutoff + timedelta(seconds=delay_seconds)
    if frozen_dataset is not None or frozen_session is not None:
        if not frozen_dataset or not frozen_session or reconstructed_sip_session is not None or outside:
            raise ValueError("a frozen dataset scope needs its date and cannot certify outside-pool issuer identities")
        reference = read_frozen_sip_dataset(frozen_dataset, frozen_session, config_path, asof=asof)
        scope = reference["scope"]
        official_day, official = reference["decision_date"], reference["daily_symbols"]
        decisions, baseline_evidence = reference["decisions"], reference["baseline_evidence"]
        manifest_hash = baseline_evidence["manifest_sha256"]
    else:
        if reconstructed_sip_session is not None:
            scope = RECONSTRUCTED_SCOPE
            publication = read_reconstructed_sip_baseline(root, reconstructed_sip_session, asof=asof)
        else:
            scope = PUBLISHED_SCOPE
            publication = read_publication_asof(root, "production", asof=asof)
        archive = root / publication["snapshot_dir"]
        raw_manifest = json.loads((archive / "run_manifest.json").read_bytes())
        official_day, official = publication["decision_date"], raw_manifest["daily_symbols"]
        decisions = load_snapshot_decisions(archive / "decisions.jsonl")
        baseline_evidence, manifest_hash = publication.get("baseline_evidence"), publication["manifest_sha256"]
    prior_pool = {d.symbol for d in decisions if issuer_cik(d.provenance.get("cik"))}
    if set(outside) & {d.symbol for d in decisions}:
        raise ValueError("predeclared outside-pool symbol belongs to the archived pool")
    excluded = set(official) | {"QQQ"}
    ranked = [d.symbol for d in sorted(decisions, key=lambda d: (d.priority, d.symbol))
              if d.symbol in prior_pool - excluded][:pool_count]
    names = official + ranked + sorted(set(outside))
    if not 1 <= len(names) <= 24 or len(names) != len(set(names)) or "QQQ" in names:
        raise ValueError("pilot protocol supports at most 24 distinct, non-benchmark symbols")
    return {
        "contract": SCOPE_PLAN_VERSION,
        "scope": scope,
        "cutoff_utc": cutoff.isoformat(), "phase": clock.phase,
        "trade_date": clock.window.trade_date.isoformat(), "feed": feed, "delay_seconds": delay_seconds,
        "official_session": official_day, "official_manifest_sha256": manifest_hash,
        "official_members": official, "additional_pool": ranked, "outside_pool": sorted(set(outside)),
        "symbols": sorted(names),
        **({"baseline_evidence": baseline_evidence} if baseline_evidence is not None else {}),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cutoff", required=True)
    parser.add_argument("--feed", choices=("sip", "boats"), default="sip")
    parser.add_argument("--delay-seconds", type=int, default=900)
    parser.add_argument("--outside", default="", help="Comma-separated, manually vetted ordinary shares")
    parser.add_argument("--additional-pool", type=int, default=0, help="Number ordered by archived priority")
    parser.add_argument("--baseline-root", type=Path, default=ROOT / "outputs" / "decisions")
    parser.add_argument("--reconstructed-sip-session", help="Explicit SIP archive date without a formal readback receipt")
    parser.add_argument("--frozen-sip-dataset", type=Path, help="Frozen SIP daily feature dataset, not a publication archive")
    parser.add_argument("--frozen-sip-session", help="Reference date in the frozen daily feature dataset")
    parser.add_argument("--config", type=Path, default=ROOT / "configs/config.production.json")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists() or "decisions" in args.output.resolve().parts:
        parser.error("scope plan must be a new file outside official decisions")
    outside = [s.strip().upper() for s in args.outside.split(",") if s.strip()]
    result = plan_scope(args.baseline_root, cutoff=_time(args.cutoff), feed=args.feed,
                        delay_seconds=args.delay_seconds, outside=outside, pool_count=args.additional_pool,
                        reconstructed_sip_session=args.reconstructed_sip_session, frozen_dataset=args.frozen_sip_dataset,
                        frozen_session=args.frozen_sip_session, config_path=args.config)
    with NamedTemporaryFile(dir=args.output.parent, mode="w", encoding="utf-8") as staged:
        json.dump(result, staged, ensure_ascii=False, indent=2)
        staged.write("\n")
        staged.flush()
        os.link(staged.name, args.output)
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
