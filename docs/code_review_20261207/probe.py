"""Verify the review fixes without modifying local scanner data."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
HISTORICAL = "74d5e8346c965dc0042804bda00283f0b81dc634"


def historical_sip_probe(work: Path) -> None:
    stage = work / "snapshot-shadow"
    stage.mkdir()
    sources = subprocess.check_output(["git", "archive", HISTORICAL, "scripts", "src"], cwd=ROOT)
    subprocess.run(["tar", "-xf", "-", "-C", str(stage)], input=sources, check=True)
    archive = Path("outputs/decisions_v1_1_0/2026-11-05/production")
    shutil.copytree(ROOT / archive, stage / archive)
    previous = archive.parent.parent / "2026-11-04/production/run_manifest.json"
    (stage / previous).parent.mkdir(parents=True)
    shutil.copyfile(ROOT / previous, stage / previous)
    evidence = ROOT / "docs/value_pullback_optimization_20261106/snapshot_validation.json"
    inputs = json.loads(evidence.read_bytes())["inputs"]
    sip = {name: digest for name, digest in inputs.items() if name.startswith("cache/alpaca_sip/")}
    for name in sip:
        (stage / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, stage / name)

    sample = json.loads((stage / next(iter(sip))).read_bytes())
    symbol, close = next((symbol, row["c"]) for symbol, rows in sample.items()
                         for row in rows if row["t"][:10] == "2026-11-05")
    extra = stage / "cache/alpaca_sip/bars_extra_review_fixture.json"
    extra.write_text(json.dumps({symbol: [{"t": "2026-11-05T05:00:00Z", "c": close + 1.0}]}))
    result = subprocess.run([sys.executable, "scripts/audit_value_pullback_inputs.py",
                             "--snapshot-input-root", str(stage)], cwd=ROOT, check=False, capture_output=True)
    assert result.returncode == 1, result.stderr
    checks = json.loads(result.stdout)["checks"]
    assert checks["snapshot_sip_cache"]["counts"] == {"match": 10, "extra": 1}
    assert checks["snapshot_sip_cache"]["problems"] == [
        {"path": extra.relative_to(stage).as_posix(), "status": "extra"}
    ]
    assert checks["snapshot_financial_cache"]["counts"] == {"missing": 724}
    assert checks["snapshot_validator_inputs"]["counts"] == {"match": 59}
    run = subprocess.run([sys.executable, "-c",
                          "from pathlib import Path\n"
                          "from finalize_value_pullback_review import snapshot_shadow\n"
                          "snapshot_shadow(Path('.'))"],
                         cwd=stage, env={**os.environ, "PYTHONPATH": str(stage / "scripts")},
                         check=False, capture_output=True, text=True)
    assert run.returncode == 1 and "ValueError: conflicting frozen SIP closes" in run.stderr, run.stderr
    print("F04 PASS: audit detects the extra SIP file that the historical shadow rejects")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--with-local-sip", action="store_true",
                        help="also verify F04 with copies of the existing Nov 5 archive and SIP cache")
    args = parser.parse_args()
    subprocess.run(
        [sys.executable, "-m", "unittest", "test_decision_publication", "test_audit_value_pullback_inputs"],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), str(ROOT / "tests")))},
        check=True,
    )
    if args.with_local_sip:
        with TemporaryDirectory(prefix="scanner-code-review-") as directory:
            historical_sip_probe(Path(directory))


if __name__ == "__main__":
    main()
