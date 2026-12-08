import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ai_value_scanner.config import load_config
from ai_value_scanner.reporting.session import (
    _advance_research_pointer, collect_phase_handoff, latest_session_research, read_session_report,
    session_publications, write_session_report,
)
from ai_value_scanner.session_capture import SLICE_VERSION, assemble_market_slices
from ai_value_scanner.session_operations import run_session_operation
from ai_value_scanner.session_phase_handoff import handoff_sha256, validate_phase_handoff
from ai_value_scanner.session_selection import SESSION_SELECTION_VERSION, build_session_selection
from test_session_selection import CONFIG, write_inputs


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, value):
    raw = json.dumps(value, ensure_ascii=False).encode()
    path.write_bytes(raw)
    return digest(raw)


class SessionPhaseHandoffTests(unittest.TestCase):
    midnight = datetime(2027, 2, 2, 0, tzinfo=timezone.utc)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.reports = self.root / "reports"
        self.reports.mkdir()

    def prior(self, label, *, verified, events, mode="recorded_capture", revision=False):
        cutoff = (self.midnight + timedelta(hours=2, minutes=10)).isoformat()
        target = self.reports / "2027-02-02" / "overnight" / label
        target.mkdir(parents=True)
        page = target / "daily.html"
        page.write_bytes(b"<main>original overnight report</main>")
        events_sha = write(target / "trigger_history.json", {"status": "ready", "transitions": events})
        identity = {"config_sha256": "c" * 64, "contract": SESSION_SELECTION_VERSION,
                    "feed": "sip", "phase": "overnight", "trade_date": "2027-02-02",
                    "cutoff_utc": cutoff, "clock_mode": mode, "clock_delay_seconds": 900}
        if revision:
            identity["revision_reason"] = "updated after next phase began"
        write(target / "run_manifest.json", {**identity,
                                               "files_sha256": {"daily.html": digest(page.read_bytes()),
                                                                "trigger_history.json": events_sha}})
        with patch("ai_value_scanner.reporting.session.datetime", wraps=datetime) as clock:
            clock.now.return_value = verified
            _advance_research_pointer(self.reports, target, identity)
        return target

    def event(self, symbol, identifier, direction="up"):
        first = self.midnight + timedelta(hours=2, minutes=10)
        return dict(symbol=symbol, security_id=identifier, direction=direction, change="first_seen",
                    state="research_lead", reason="comparable_volume_history_insufficient",
                    cutoff_utc=first.isoformat(), available_at_utc=(first + timedelta(minutes=20)).isoformat())

    def test_offline_reports_are_opt_in_and_observation_modes_have_distinct_identity(self):
        market, inputs = write_inputs(self.root)
        config = load_config(str(CONFIG))
        decision = build_session_selection(market, inputs, config, delay_seconds=900, discovery_version="v2")
        published = self.prior("published", verified=self.midnight + timedelta(hours=3), events=[])
        plain = write_session_report(self.reports, decision, config_sha256="c" * 64, offline_replay=True)
        traced = replace(decision, trigger_history={**decision.trigger_history, "observations": []})
        traced_path = write_session_report(self.reports, traced, config_sha256="c" * 64, offline_replay=True)
        self.assertNotEqual(plain, traced_path)
        self.assertEqual(latest_session_research(self.reports)[0], published)
        self.assertIn(plain, [path for path, _ in session_publications(self.reports, include_offline_replays=True)])
        self.assertTrue(json.loads((traced_path / "run_manifest.json").read_bytes())["trigger_observations"])
        self.assertIn("observations", json.loads((traced_path / "trigger_history.json").read_bytes()))

    def pre_history(self):
        return dict(feed="sip", trade_date_at_start="2027-02-02", phase_at_start="pre_market",
                    end=(self.midnight + timedelta(hours=9, minutes=10)).isoformat())

    def test_asof_handoff_excludes_unavailable_revisions_and_nonmatching_identities(self):
        earlier = self.midnight + timedelta(hours=3)
        available = self.midnight + timedelta(hours=9, minutes=30)
        old = self.prior("original", verified=earlier,
                         events=[self.event("LEAD", "shares:1"), self.event("REUSED", "shares:old"),
                                 self.event("NOTCURRENT", "shares:3")])
        self.prior("modeled", verified=earlier, events=[self.event("MODELED", "shares:4")], mode="historical_research")
        self.prior("after", verified=available + timedelta(seconds=1),
                   events=[self.event("LEAD", "shares:1", "down")], revision=True)
        history = self.pre_history()
        ids = {"LEAD": "shares:1", "REUSED": "shares:new", "MODELED": "shares:4"}
        handoff = collect_phase_handoff(self.reports, history, available=available, security_ids=ids)
        chosen, = handoff["reports"]
        self.assertEqual(chosen["verified_readable_at_utc"], earlier.isoformat())
        self.assertEqual(chosen["excluded_symbols"], 2)
        event, = chosen["transitions"]
        self.assertEqual((event["symbol"], event["direction"]), ("LEAD", "up"))
        market = dict(mode="recorded_capture", feed="sip", trade_date="2027-02-02", phase="pre_market",
                      cutoff_utc=history["end"], available_at_utc=available.isoformat())
        validate_phase_handoff(handoff, market, ids)
        with self.assertRaisesRegex(ValueError, "does not belong"):
            validate_phase_handoff(handoff, market, {"LEAD": "shares:later"})
        with self.assertRaisesRegex(ValueError, "differs from its captured window"):
            validate_phase_handoff(handoff, {**market, "mode": "historical_research"}, ids)
        with self.assertRaisesRegex(ValueError, "chronological order"):
            validate_phase_handoff({**handoff, "reports": [{**chosen, "transitions": [event, event]}]}, market, ids)
        (old / "trigger_history.json").write_text("{}")
        rejected = collect_phase_handoff(self.reports, history, available=available, security_ids=ids)
        self.assertEqual(rejected["reports"], [])
        self.assertEqual(rejected["invalid_receipts"], 1)

    def test_actual_operation_freezes_handoff_without_changing_rank_and_retries_offline(self):
        market_file, original_inputs = write_inputs(self.root)
        model = json.loads(market_file.read_bytes())
        source = json.loads(original_inputs.read_bytes())
        source.pop("volume_history")  # The fixture's baseline is for a different phase.
        ids = {symbol: entry["security_id"] for symbol, entry in source["universe"]["symbols"].items()}
        old = self.prior("prior", verified=self.midnight + timedelta(hours=5),
                         events=[self.event("LEAD", ids["LEAD"])])
        # The old receipt remains verifiable even if the old phase's current
        # pointer was damaged. The new phase must still publish safely.
        (self.reports / "latest_sip_overnight_capture.json").write_text("[]")
        start = self.midnight + timedelta(hours=9)
        asof = start + timedelta(minutes=30)
        config = load_config(str(CONFIG))
        config_sha = "e" * 64

        def capture(folder):
            folder.mkdir(exist_ok=True)
            paths = []
            for i in range(2):
                a = start + timedelta(minutes=5 * i)
                b = a + timedelta(minutes=5)
                piece = {"version": SLICE_VERSION, "feed": "sip", "phase": "pre_market", "trade_date": "2027-02-02",
                         "start": a.isoformat(), "end": b.isoformat(), "universe_sha256": "1" * 64,
                         "requested_at_utc": (b + timedelta(minutes=20)).isoformat(),
                         "received_at_utc": (b + timedelta(minutes=20)).isoformat(), "security_ids": ids}
                for kind in ("quotes", "trades"):
                    tape = {s: [] for s in model[kind]}
                    for symbol, rows in model[kind].items():
                        for row in rows:
                            stamp = datetime.fromisoformat(row["t"]) + timedelta(hours=7)
                            if a <= stamp < b:
                                tape[symbol].append({**row, "t": stamp.isoformat()})
                    piece[kind] = tape
                path = folder / f"fragment-{i}.json"
                write(path, piece)
                paths.append(path)
            archive = folder / "sealed.json"
            expected = write(archive, assemble_market_slices(paths, indexed=True))
            write(archive.with_suffix(".sha256.json"), {"sha256": expected})
            return {"status": "ready", "archive": str(archive), "phase": "pre_market", "target_cutoff_utc":
                    (start + timedelta(minutes=10)).isoformat()}

        def prepare(archive, target):
            write(target, {**source, "market_archive_sha256": digest(archive.read_bytes()),
                           "universe_source_sha256": "1" * 64})

        calls = []
        def publish(archive, target):
            selection = build_session_selection(archive, target, config, delay_seconds=0, capture_clock=True)
            calls.append(selection)
            raw = json.loads(target.read_bytes())
            raw.pop("prior_phase_handoff")
            without = self.root / "no-handoff.json"
            write(without, raw)
            other = build_session_selection(archive, without, config, delay_seconds=0, capture_clock=True)
            self.assertEqual(selection.shortlist, other.shortlist)
            self.assertEqual(selection.trigger_history, other.trigger_history)
            return write_session_report(self.reports, selection, config_sha256=config_sha)

        options = dict(root=self.root, report_root=self.reports, feed="sip", asof=asof, config_sha256=config_sha,
                       capture=capture, prepare=prepare, publish=publish)
        with patch("ai_value_scanner.reporting.session.datetime", wraps=datetime) as clock:
            clock.now.return_value = asof + timedelta(seconds=5)
            first = run_session_operation(**options)
            self.assertEqual(first["status"], "published")
            target = self.reports / first["last_published"]["snapshot"]
            page = read_session_report(target).decode()
            self.assertIn("本交易日上时段异动记录", page)
            self.assertIn("LEAD · 夜盘首次", page)
            manifest = json.loads((target / "run_manifest.json").read_bytes())
            evidence = json.loads((target / "phase_handoff.json").read_bytes())
            self.assertEqual(manifest["phase_handoff_sha256"], handoff_sha256(evidence))
            self.assertEqual(first["phase_handoff"]["prior_phases"], ["overnight"])
            (old / "trigger_history.json").unlink()
            again = run_session_operation(**options)
            self.assertEqual(again["last_published"], first["last_published"])
            self.assertTrue(again["reused_publication"])
            self.assertEqual(len(calls), 1)
