import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import audit_value_pullback_inputs as audit


class ValuePullbackIdentityAuditTests(unittest.TestCase):
    def test_reports_matching_changed_and_missing_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "good.json").write_bytes(b"original")
            (root / "changed.json").write_bytes(b"changed")
            digest = hashlib.sha256(b"original").hexdigest()
            result = audit.verify_files(root, {
                "good.json": digest,
                "changed.json": digest,
                "missing.json": digest,
            })
            self.assertEqual(result["counts"], {"match": 1, "mismatch": 1, "missing": 1})
            self.assertFalse(audit.ok(result))
            problems = {item["path"]: item for item in result["problems"]}
            self.assertEqual(problems["changed.json"]["expected_sha256"], digest)
            self.assertIsNone(problems["missing.json"]["actual_sha256"])
            self.assertFalse(audit.ok(audit.verify_files(root, {})))
            self.assertTrue(audit.ok(audit.verify_files(root, {"good.json": digest})))

    def test_rejects_paths_outside_the_candidate_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(ValueError):
                audit.contained_path(root, "../outside")
            (root / "link").symlink_to(root.parent, target_is_directory=True)
            with self.assertRaises(ValueError):
                audit.contained_path(root, "link/outside")

    def test_rejects_untrusted_checksum_list_before_reading_manifests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "SHA256SUMS").write_text("incorrect\n")
            with patch.object(audit, "EVIDENCE", root), patch("sys.argv", ["audit"]):
                with self.assertRaisesRegex(ValueError, "pinned research record"):
                    audit.main()

    def test_snapshot_readiness_rejects_unlisted_sip_files_regardless_of_content(self):
        evidence = json.loads((audit.EVIDENCE / "snapshot_validation.json").read_text())
        recorded = {name: b"frozen" for name in evidence["inputs"] if name.startswith("cache/alpaca_sip/")}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, data in recorded.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            extra_name = "cache/alpaca_sip/bars_unlisted.json"
            unrelated = root / "cache/alpaca_sip/README.md"
            unrelated.write_text("Not opened by the historical executor")

            read_files = audit.verify_files

            def matched(expected):
                return {"expected": len(expected), "counts": {"match": len(expected)}, "problems": []}

            def verify_files(path, expected):
                if path == root and expected.keys() == recorded.keys():
                    return read_files(root, {name: hashlib.sha256(data).hexdigest() for name, data in recorded.items()})
                return matched(expected)

            with (
                patch("sys.argv", ["audit", "--snapshot-input-root", directory]),
                patch.object(audit, "verify_files", side_effect=verify_files),
                patch.object(audit, "verify_git_sources", side_effect=lambda _, expected: matched(expected)),
                patch.object(audit, "verify_source_tree", return_value={"missing": [], "extra": []}),
                patch.object(audit.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout="a" * 40)),
            ):
                for payload in (None, b"frozen", b'{"AAA":[{"t":"2026-11-05","c":100}]}', b"bad JSON"):
                    with self.subTest(payload=payload):
                        if payload is not None:
                            (root / extra_name).write_bytes(payload)
                        report = io.StringIO()
                        with redirect_stdout(report):
                            self.assertEqual(audit.main(), int(payload is not None))
                        result = json.loads(report.getvalue())
                        self.assertEqual(result["readiness"]["snapshot_recorded_inputs_match"], payload is None)
                        sip = result["checks"]["snapshot_sip_cache"]
                        self.assertEqual(sip["counts"]["match"], len(recorded))
                        if payload is not None:
                            self.assertEqual(sip["counts"]["extra"], 1)
                            self.assertEqual(sip["problems"], [{"path": extra_name, "status": "extra"}])

    def test_readiness_requires_snapshot_support_and_the_pinned_validator(self):
        checksums = audit.read_checksums(audit.SNAPSHOT_SUPPORT, audit.SNAPSHOT_SUPPORT_SHA256)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def matched(expected):
                return {"expected": len(expected), "counts": {"match": len(expected)}, "problems": []}

            def verify_files(path, expected):
                if path == root and expected == checksums:
                    return read_files(path, expected)
                return matched(expected)

            def verify_git_sources(ref, expected):
                if expected != audit.HISTORICAL_VALIDATOR:
                    return matched(expected)
                return read_git_sources(ref, expected)

            read_files = audit.verify_files
            read_git_sources = audit.verify_git_sources
            git_reply = subprocess.CompletedProcess([], 0, stdout="a" * 40 + "\n")
            argv = ["audit", "--snapshot-input-root", directory, "--details"]
            report = io.StringIO()
            with (
                patch("sys.argv", argv),
                redirect_stdout(report),
                patch.object(audit, "verify_source_tree", return_value={"missing": [], "extra": []}),
                patch.object(audit, "verify_files", side_effect=verify_files),
                patch.object(audit, "verify_git_sources", side_effect=verify_git_sources),
                patch.object(audit.subprocess, "run", side_effect=[
                    git_reply, subprocess.CompletedProcess([], 0, stdout=b"changed validator"),
                ]),
            ):
                self.assertEqual(audit.main(), 1)

        result = json.loads(report.getvalue())
        self.assertTrue(audit.ok(result["checks"]["snapshot_archive"]))
        self.assertFalse(result["readiness"]["snapshot_recorded_inputs_match"])
        paths = {problem["path"] for problem in result["checks"]["snapshot_validator_inputs"]["problems"]}
        self.assertTrue(any(path.endswith("/2026-11-04/production/run_manifest.json") for path in paths))
        self.assertTrue(any(path.endswith("/universe_exclusions.jsonl") for path in paths))
        self.assertFalse(result["readiness"]["historical_code_ref_matches"])
        self.assertEqual(result["checks"]["historical_snapshot_validator"]["counts"], {"mismatch": 1})


if __name__ == "__main__":
    unittest.main()
