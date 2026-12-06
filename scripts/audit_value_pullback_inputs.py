#!/usr/bin/env python3
"""Read-only identity audit for the 2026-11-06 value/pullback evidence.

The program reports recorded SHA256 comparisons and never reads pickle files,
executes the research, changes the input tree, or contacts a data provider.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs/value_pullback_optimization_20261106"
CHECKSUMS_SHA256 = "a58355bfafac9313ee255f1d4bb4d319b813dfd65933cd9716005419a6c93477"
SNAPSHOT_SUPPORT = ROOT / "docs/value_pullback_snapshot_support_20261206.sha256"
SNAPSHOT_SUPPORT_SHA256 = "5a5a73e6363eb879c9e168e4f5ba98409e554797afaf0f8fd6eac2e466eacbb7"
HISTORICAL_CODE_REF = "74d5e8346c965dc0042804bda00283f0b81dc634"
HISTORICAL_VALIDATOR = {
    "scripts/validate_mvp_snapshot.py": "789d85cd19fd2dc796d408b5d9e869394ec04cae3eefa48f015272c2302e8022",
}
EXPECTED_RUN = "value_pullback_20261106_v2"
SCOPES = ("monthly", "covid", "bear")


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_checksums(path: Path, expected_digest: str) -> dict[str, str]:
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != expected_digest:
        raise ValueError(f"{path.name} differs from the pinned research record")
    sums = {}
    for line in content.decode("utf-8").splitlines():
        digest, name = line.split("  ", 1)
        if name in sums or len(digest) != 64:
            raise ValueError(f"invalid or duplicate checksum entry in {path.name}")
        sums[name] = digest
    return sums


def contained_path(root: Path, name: str) -> Path:
    path = Path(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"unsafe manifest path: {name}")
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError(f"manifest path escapes root: {name}")
    return resolved


def verify_files(root: Path, expected: dict[str, str]) -> dict:
    counts = Counter()
    problems = []
    for name, wanted in sorted(expected.items()):
        path = contained_path(root, name)
        try:
            actual = file_digest(path)
        except FileNotFoundError:
            actual = None
            status = "missing"
        except OSError as exc:
            actual = None
            status = "unreadable"
            problems.append({"path": name, "status": status, "error": str(exc)})
            counts[status] += 1
            continue
        else:
            status = "match" if actual == wanted else "mismatch"
        counts[status] += 1
        if status != "match":
            problems.append({"path": name, "status": status,
                             "expected_sha256": wanted, "actual_sha256": actual})
    return {"expected": len(expected), "counts": dict(counts), "problems": problems}


def verify_snapshot_sip_cache(root: Path, expected: dict[str, str]) -> dict:
    result = verify_files(root, expected)
    # The pinned historical postprocessor opens every matching path before
    # inspecting its rows. Even an extra file without the signal date can fail.
    consumed = {path.relative_to(root).as_posix() for path in (root / "cache/alpaca_sip").glob("bars_*.json")}
    extra = sorted(consumed.difference(expected))
    if extra:
        result["counts"]["extra"] = len(extra)
        result["problems"].extend({"path": name, "status": "extra"} for name in extra)
    return result


def verify_git_sources(ref: str, expected: dict[str, str]) -> dict:
    counts = Counter()
    problems = []
    for name, wanted in sorted(expected.items()):
        contained_path(ROOT, name)
        result = subprocess.run(["git", "show", f"{ref}:{name}"], cwd=ROOT,
                                capture_output=True, check=False)
        actual = hashlib.sha256(result.stdout).hexdigest() if result.returncode == 0 else None
        status = "missing" if actual is None else "match" if actual == wanted else "mismatch"
        counts[status] += 1
        if status != "match":
            problems.append({"path": name, "status": status,
                             "expected_sha256": wanted, "actual_sha256": actual})
    return {"expected": len(expected), "counts": dict(counts), "problems": problems}


def verify_source_tree(ref: str, expected: dict[str, str]) -> dict:
    result = subprocess.run(["git", "ls-tree", "-r", "--name-only", ref, "--", "src"],
                            cwd=ROOT, capture_output=True, text=True, check=False)
    if result.returncode:
        raise ValueError(f"cannot read source tree for revision: {ref}")
    actual = {name for name in result.stdout.splitlines() if name.endswith(".py")}
    recorded = {name for name in expected if name.startswith("src/") and name.endswith(".py")}
    return {"missing": sorted(recorded - actual), "extra": sorted(actual - recorded)}


def ok(result: dict) -> bool:
    return (not result["problems"] and result["expected"] > 0
            and result["counts"].get("match", 0) == result["expected"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=ROOT / "outputs/review_followup_20261106",
                        help="Root containing frozen datasets/ and evaluations/")
    parser.add_argument("--snapshot-input-root", type=Path, default=ROOT,
                        help="Root containing recorded cache/ and outputs/ snapshot paths")
    parser.add_argument("--raw-root", type=Path, default=ROOT / "outputs/value_pullback_20261106/value_pullback_20261106_v2")
    parser.add_argument("--code-ref", default=HISTORICAL_CODE_REF,
                        help="Local Git revision to compare with recorded source and validator hashes")
    parser.add_argument("--details", action="store_true", help="Include every missing or mismatched path")
    args = parser.parse_args()

    sums = read_checksums(EVIDENCE / "SHA256SUMS", CHECKSUMS_SHA256)
    evidence = verify_files(EVIDENCE, sums)
    if not ok(evidence):
        raise ValueError("research evidence bundle failed SHA256SUMS validation")
    manifest = json.loads((EVIDENCE / "manifest.json").read_text())
    spec = json.loads((EVIDENCE / "run_spec.json").read_text())
    if (manifest["run_id"] != EXPECTED_RUN or manifest["sources"] != spec["sources"]
            or manifest["base_git_sha"] != spec["base_git_sha"]):
        raise ValueError("run identity mismatch")
    if manifest["config_sha256"] != spec["sources"]["configs/config.production.json"]:
        raise ValueError("configuration identity mismatch")
    evidence_manifest = verify_files(EVIDENCE, manifest["files"])
    protocol_bytes = (EVIDENCE / "protocol.json").read_bytes()
    if hashlib.sha256(protocol_bytes).hexdigest() != manifest["protocol_sha256"]:
        raise ValueError("protocol hash mismatch")
    if json.loads(protocol_bytes) != spec["protocol"]:
        raise ValueError("protocol and run specification differ")

    revision = subprocess.run(["git", "rev-parse", "--verify", "--end-of-options", f"{args.code_ref}^{{commit}}"],
                              cwd=ROOT, capture_output=True, text=True, check=False)
    if revision.returncode:
        raise ValueError(f"cannot resolve local code revision: {args.code_ref}")
    code_commit = revision.stdout.strip()
    results = {"evidence_checksums": evidence, "evidence_manifest": evidence_manifest,
               "current_sources": verify_files(ROOT, spec["sources"]),
               "current_postprocessors": verify_files(ROOT, manifest["postprocessors"]),
               "historical_sources": verify_git_sources(code_commit, spec["sources"]),
               "historical_postprocessors": verify_git_sources(code_commit, manifest["postprocessors"]),
               "historical_snapshot_validator": verify_git_sources(code_commit, HISTORICAL_VALIDATOR),
               "raw_run_spec": verify_files(args.raw_root, {"run_spec.json": sums["run_spec.json"]})}
    source_tree = verify_source_tree(code_commit, spec["sources"])
    for scope in SCOPES:
        prepared = json.loads((EVIDENCE / f"worker_manifests/prepared/{scope}/manifest.json").read_text())
        evaluation = json.loads((EVIDENCE / f"worker_manifests/evaluations/{scope}/manifest.json").read_text())
        if prepared["identity"] != spec or evaluation["identity"] != spec:
            raise ValueError(f"worker identity mismatch: {scope}")
        results[f"{scope}_frozen_inputs"] = verify_files(args.source_root, prepared["parity"]["inputs"])
        results[f"{scope}_prepared_checkpoint"] = verify_files(args.raw_root / "prepared" / scope, prepared["files"])
        results[f"{scope}_archived_evaluation"] = verify_files(args.raw_root / "evaluations" / scope, evaluation["files"])
        results[f"{scope}_raw_manifest"] = verify_files(
            args.raw_root / "evaluations" / scope,
            {"manifest.json": sums[f"worker_manifests/evaluations/{scope}/manifest.json"]},
        )
    snapshot = json.loads((EVIDENCE / "snapshot_validation.json").read_text())
    inputs = snapshot["inputs"]
    groups = {
        "snapshot_financial_cache": {k: v for k, v in inputs.items() if k.startswith("cache/parsed_fund_")},
        "snapshot_sip_cache": {k: v for k, v in inputs.items() if k.startswith("cache/alpaca_sip/")},
        "snapshot_archive": {k: v for k, v in inputs.items() if k.startswith("outputs/")},
    }
    if sum(map(len, groups.values())) != len(inputs) or not all(groups.values()):
        raise ValueError("unexpected snapshot input categories")
    # snapshot_shadow first validates the complete archive with the historical
    # validator. The additional receipts are recorded in the 2026-12-06 audit.
    groups["snapshot_validator_inputs"] = read_checksums(SNAPSHOT_SUPPORT, SNAPSHOT_SUPPORT_SHA256)
    for name, expected in groups.items():
        verify = verify_snapshot_sip_cache if name == "snapshot_sip_cache" else verify_files
        results[name] = verify(args.snapshot_input_root, expected)

    code_ok = (ok(results["historical_sources"]) and ok(results["historical_postprocessors"])
               and ok(results["historical_snapshot_validator"])
               and not source_tree["missing"] and not source_tree["extra"])
    archive_ok = ok(evidence_manifest)
    readiness = {
        "archived_evidence_integrity": archive_ok,
        "historical_code_ref_matches": code_ok,
        "frozen_study_inputs_match": {scope: ok(results[f"{scope}_frozen_inputs"]) for scope in SCOPES},
        "archived_evaluations_match": {
            scope: ok(results["raw_run_spec"]) and ok(results[f"{scope}_raw_manifest"])
            and ok(results[f"{scope}_archived_evaluation"]) for scope in SCOPES
        },
        "snapshot_recorded_inputs_match": all(ok(results[name]) for name in groups),
    }
    if not args.details:
        for result in results.values():
            result["problems"] = result["problems"][:5]
    print(json.dumps({"run_id": EXPECTED_RUN, "code_ref": args.code_ref, "code_commit": code_commit,
                      "historical_source_tree": source_tree,
                      "readiness": readiness, "checks": results}, indent=2, ensure_ascii=False))
    required = [archive_ok, code_ok, readiness["snapshot_recorded_inputs_match"],
                *readiness["frozen_study_inputs_match"].values(),
                *readiness["archived_evaluations_match"].values()]
    return 0 if all(required) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"Audit failed: {exc}", file=sys.stderr)
        sys.exit(2)
