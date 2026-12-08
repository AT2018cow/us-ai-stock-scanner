import fcntl
import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from ai_value_scanner.config import load_config
from ai_value_scanner.reporting.session import (
    _advance_research_pointer, read_session_pointer, read_session_publication_receipt, write_session_report,
)
from ai_value_scanner.research.session_economics import SCENARIOS, capture_requirements, freeze_session_portfolios
from ai_value_scanner.session_capture import SLICE_VERSION, assemble_market_slices, load_market_archive
from ai_value_scanner.session_enrichment import cache_policy
from ai_value_scanner.session_enrichment_cache import ENRICHMENT_CACHE_VERSION
from ai_value_scanner.session_operations import run_session_operation, session_operation_status
from ai_value_scanner.session_replay import _series
from ai_value_scanner.session_selection import SESSION_SELECTION_VERSION, build_session_selection
from scripts.prepare_session_research import quote_backed_names
from scripts.intraday_watch import main as intraday_watch
from test_session_selection import CONFIG, write_inputs


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class SessionOperationTests(unittest.TestCase):
    cutoff = datetime(2026, 12, 1, 13, 30, tzinfo=timezone.utc)
    config_hash = "d" * 64

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "operations-root"
        self.reports = self.root / "reports"
        self.settings = dict(root=self.root, report_root=self.reports, feed="sip",
                             asof=self.cutoff + timedelta(minutes=20), config_sha256=self.config_hash)
        self.stage = Mock(side_effect=self.prepare)
        self.render = Mock(side_effect=self.publish)

    def capture(self, folder, end=None):
        end = (end or self.cutoff).isoformat()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (end.replace(":", "") + ".json")
        path.write_text(json.dumps({"history": {"feed": "sip", "phase_at_start": "pre_market", "end": end}}))
        path.with_suffix(".sha256.json").write_text(json.dumps({"sha256": digest(path.read_bytes())}))
        return {"status": "ready", "archive": str(path), "phase": "pre_market", "target_cutoff_utc": end}

    @staticmethod
    def prepare(archive, output):
        output.write_text(json.dumps({"market_archive_sha256": digest(archive.read_bytes())}))

    def publish(self, archive, enrichment, reason=None, config_hash=None):
        market = json.loads(archive.read_bytes())["history"]
        identity = {"config_sha256": config_hash or self.config_hash, "contract": SESSION_SELECTION_VERSION,
                    "market_sha256": digest(archive.read_bytes()), "cross_section_sha256": digest(enrichment.read_bytes()),
                    "feed": "sip", "phase": market["phase_at_start"], "trade_date": "2026-12-01",
                    "cutoff_utc": market["end"], "clock_mode": "recorded_capture", "shortlist": ["AAA"]}
        if reason:
            identity["revision_reason"] = reason
        destination = self.reports / "2026-12-01" / identity["phase"] / digest(json.dumps(identity).encode())
        destination.mkdir(parents=True, exist_ok=True)
        page = destination / "daily.html"
        page.write_bytes(b"<main>session evidence</main>")
        (destination / "run_manifest.json").write_text(json.dumps({
            **identity, "files_sha256": {"daily.html": digest(page.read_bytes())},
        }))
        _advance_research_pointer(self.reports, destination, identity)
        return destination

    def run_op(self, capture=None, **kwargs):
        return run_session_operation(**{**self.settings, **kwargs}, capture=capture or self.capture,
                                     prepare=self.stage, publish=self.render)

    def test_retry_keeps_input_after_render_failure_and_is_idempotent(self):
        self.render.side_effect = OSError("simulated render failure")
        failed = self.run_op()
        self.assertEqual((failed["status"], failed["stage"], self.stage.call_count), ("failed", "publication", 1))
        self.assertGreaterEqual(failed["publication_wall_seconds"], 0)
        self.assertGreaterEqual(failed["enrichment_wall_seconds"], 0)
        self.assertNotIn("cutoff_to_verified_seconds", failed)
        self.render.side_effect = self.publish
        recovered = self.run_op()
        self.assertEqual(recovered["status"], "published")
        self.assertTrue(recovered["reused_enrichment"])
        repeated = self.run_op()
        self.assertTrue(repeated["reused_publication"])
        self.assertEqual(recovered["last_published"], repeated["last_published"])
        self.assertEqual((self.stage.call_count, self.render.call_count), (1, 2))
        status = session_operation_status(self.root, self.reports, "sip")
        self.assertEqual(status["last_published"]["cutoff_utc"], self.cutoff.isoformat())

    def test_explicit_revision_renders_with_exact_same_frozen_inputs_and_preserves_readback(self):
        first = self.run_op()
        original = self.reports / first["last_published"]["snapshot"]
        proof = read_session_publication_receipt(self.reports, original)
        reason = "corrected renderer"
        self.render.side_effect = lambda a, b: self.publish(a, b, reason=reason)
        revised = self.run_op(revision_reason="  " + reason + " ")
        self.assertEqual(revised["status"], "published")
        self.assertTrue(revised["reused_enrichment"])
        self.assertFalse(revised.get("reused_publication", False))
        self.assertEqual(self.render.call_count, 2)
        new, manifest = read_session_pointer(self.reports, self.reports / "latest_sip_pre_market_capture.json")
        self.assertNotEqual(new, original)
        self.assertEqual(manifest["revision_reason"], reason)
        self.assertEqual(read_session_publication_receipt(self.reports, original), proof)
        repeated = self.run_op(revision_reason=reason)
        self.assertEqual(repeated["last_published"], revised["last_published"])
        self.assertEqual(len(list((self.reports / "publication_history").glob("*.json"))), 2)
        routine = self.run_op()
        self.assertTrue(routine["reused_publication"])
        self.assertEqual(self.stage.call_count, 1)

    def test_discovery_skips_bad_phase_pointer_without_writing_or_killing_poll(self):
        self.run_op()
        good = self.reports / "latest_sip_pre_market_capture.json"
        before = good.read_bytes()
        bad = self.reports / "latest_sip_regular_capture.json"
        bad.write_text("[]")
        args = ["--scope", "discovery", "--session-root", str(self.reports)]
        for more in ([], ["--poll", "1"]):
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(poll=bool(more)), redirect_stdout(out), redirect_stderr(err):
                if more:
                    with patch("scripts.intraday_watch.time.sleep", side_effect=KeyboardInterrupt):
                        with self.assertRaises(KeyboardInterrupt):
                            intraday_watch([*args, *more])
                else:
                    self.assertEqual(intraday_watch(args), 0)
            self.assertIn("pre_market", out.getvalue())
            self.assertIn(bad.name, err.getvalue())
        self.assertEqual(good.read_bytes(), before)
        self.assertEqual(bad.read_text(), "[]")
        good.unlink()
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(intraday_watch(args), 1)
        self.assertIn("no published session research", out.getvalue())
        self.assertIn(bad.name, err.getvalue())

    def test_required_feed_failure_and_backlog_keep_last_success(self):
        previous = self.run_op()["last_published"]
        def interrupted(_folder):
            raise ConnectionError("provider details must not be copied")
        metrics = {"services": {"alpaca": {"requests_started": 1, "responses": 0, "exceptions_connection": 1}}}
        state = self.run_op(interrupted, asof=self.cutoff + timedelta(minutes=25), capture_network=lambda: metrics)
        self.assertEqual((state["status"], state["last_published"]), ("failed", previous))
        self.assertEqual(state["capture_network"], metrics)
        self.assertGreaterEqual(state["capture_wall_seconds"], 0)
        self.assertEqual(session_operation_status(self.root, self.reports, "sip")["last_attempt"]["capture_network"],
                         metrics)
        self.assertNotIn("provider details", json.dumps(state))
        def lagged(folder):
            return {**self.capture(folder), "target_cutoff_utc": (self.cutoff + timedelta(minutes=5)).isoformat()}
        state = self.run_op(lagged, asof=self.cutoff + timedelta(minutes=25))
        self.assertEqual((state["status"], state["last_published"]), ("catching_up", previous))
        self.assertEqual(self.run_op()["status"], "superseded")
        self.assertEqual((self.stage.call_count, self.render.call_count), (1, 1))

    def test_running_attempt_is_distinct_from_a_dead_worker_and_can_resume(self):
        previous = self.run_op()["last_published"]
        newer_cutoff = self.cutoff + timedelta(minutes=5)
        now = newer_cutoff + timedelta(minutes=20)

        def abruptly_stopped(_archive, _inputs):
            state = session_operation_status(self.root, self.reports, "sip")
            self.assertEqual(state["status"], "running")
            self.assertEqual(state["last_attempt"]["stage"], "publication")
            self.assertEqual(state["last_published"], previous)
            raise KeyboardInterrupt

        self.render.side_effect = abruptly_stopped
        with self.assertRaises(KeyboardInterrupt):
            self.run_op(lambda folder: self.capture(folder, newer_cutoff), asof=now)
        self.assertEqual(session_operation_status(self.root, self.reports, "sip")["status"], "interrupted")
        self.render.side_effect = self.publish
        recovered = self.run_op(lambda folder: self.capture(folder, newer_cutoff), asof=now)
        self.assertTrue(recovered["reused_enrichment"])
        self.assertEqual(recovered["status"], "published")
        self.assertEqual(recovered["last_published"]["cutoff_utc"], newer_cutoff.isoformat())

    def test_concurrent_lock_and_changed_config_do_not_advance_same_cutoff(self):
        first = self.run_op()
        first_snapshot = self.reports / first["last_published"]["snapshot"]
        first_readback = read_session_publication_receipt(self.reports, first_snapshot)
        with (self.root / "operations" / ".sip.lock").open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            self.assertEqual(self.run_op()["status"], "busy")
        new_config = "a" * 64
        self.render.side_effect = lambda a, b: self.publish(a, b, config_hash=new_config)
        no_revision = self.run_op(config_sha256=new_config)
        self.assertEqual(no_revision["status"], "archived_without_advancing")
        self.assertEqual(no_revision["last_published"], first["last_published"])
        self.assertEqual(len(list((self.reports / "publication_history").glob("*.json"))), 1)
        self.render.side_effect = lambda a, b: self.publish(a, b, "corrected scope", config_hash=new_config)
        revised = self.run_op(config_sha256=new_config)
        self.assertEqual(revised["status"], "published")
        pointer = self.reports / "latest_sip_pre_market_capture.json"
        _, current = read_session_pointer(self.reports, pointer)
        self.assertEqual(current["revision_reason"], "corrected scope")
        self.assertEqual(current["superseded_snapshots"], [first["last_published"]["snapshot"]])
        self.assertEqual(read_session_publication_receipt(self.reports, first_snapshot), first_readback)
        self.assertNotEqual(revised["publication_receipt_sha256"], first["publication_receipt_sha256"])
        self.render.side_effect = self.publish
        self.assertEqual(self.run_op()["status"], "archived_without_advancing")
        self.assertEqual(read_session_pointer(self.reports, pointer)[1]["revision_reason"], "corrected scope")
        newer_cutoff = self.cutoff + timedelta(minutes=5)
        newer = self.run_op(lambda folder: self.capture(folder, newer_cutoff), asof=newer_cutoff + timedelta(minutes=20))
        self.assertEqual(newer["status"], "published")
        self.assertEqual(read_session_publication_receipt(self.reports, first_snapshot), first_readback)
        self.assertEqual(len(list((self.reports / "publication_history").glob("*.json"))), 3)

    def test_interrupted_readback_resumes_without_backdating_or_rerendering(self):
        committed_at = self.cutoff + timedelta(minutes=21)
        recovered_at = committed_at + timedelta(seconds=30)
        link = os.link

        def fail_only_receipt(src, dst):
            if Path(dst).parent.name == "publication_history":
                raise OSError("simulated journal write failure")
            return link(src, dst)

        with patch("ai_value_scanner.reporting.session.datetime", wraps=datetime) as clock:
            clock.now.return_value = committed_at
            with patch.object(os, "link", side_effect=fail_only_receipt):
                broken = self.run_op()
            self.assertEqual((broken["status"], broken["stage"]), ("failed", "publication"))
            live = session_operation_status(self.root, self.reports, "sip")["last_published"]
            self.assertEqual(live["first_readable_at_utc"], committed_at.isoformat())
            self.assertIsNone(live["verified_readable_at_utc"])
            clock.now.return_value = recovered_at
            result = self.run_op(publication_timing={})
        record = read_session_publication_receipt(self.reports, self.reports / live["snapshot"])
        self.assertEqual(result["status"], "published")
        self.assertTrue(result["reused_publication"])
        self.assertEqual(self.render.call_count, 1)
        self.assertEqual(record["readback_kind"], "recovered_current_pointer")
        self.assertEqual(record["verified_readable_at_utc"], recovered_at.isoformat())
        self.assertEqual(result["cutoff_to_verified_seconds"], 1290)
        self.assertGreaterEqual(result["operation_wall_seconds"], result["publication_wall_seconds"])
        self.assertNotIn("publication_timing", result)

    def test_recent_two_sided_quote_is_required_before_enrichment(self):
        market = {"history": {"end": "2026-12-07T03:55:00Z"}, "quotes": {}}
        proper = {"t": "2026-12-07T03:54:00Z", "bp": 10, "ap": 10.01, "bs": 5, "as": 4}
        market["quotes"] = {"QQQ": [proper], "OK": [proper],
                            "STALE": [{**proper, "t": "2026-12-07T03:51:59Z"}],
                            "CROSSED": [proper, {**proper, "t": "2026-12-07T03:54:03Z", "bp": 20}]}
        self.assertEqual(quote_backed_names(market), {"QQQ", "OK"})
        market["quotes"].pop("QQQ")
        with self.assertRaisesRegex(ValueError, "benchmark"):
            quote_backed_names(market)

    def test_historical_price_basis_keeps_a_name_missing_from_the_final_window(self):
        final = {"t": "2026-12-07T03:54:00Z", "bp": 10, "ap": 10.01, "bs": 5, "as": 4}
        early = {**final, "t": "2026-12-07T03:49:00Z"}
        market = {"history": {"end": "2026-12-07T03:55:00Z"},
                  "quotes": {"QQQ": [early, final], "EARLY": [early], "NOW": [final]}}
        self.assertEqual(quote_backed_names(market), {"QQQ", "NOW"})
        self.assertEqual(quote_backed_names(market, all_windows=True), {"QQQ", "NOW", "EARLY"})

    def test_scheduled_cycle_publishes_actual_canonical_report_from_simulated_sealed_inputs(self):
        self.root.mkdir(parents=True)
        frozen_market, frozen_financial = write_inputs(self.root)
        base = json.loads(frozen_market.read_bytes())
        first = datetime.fromisoformat(base["history"]["start"])
        cutoff = datetime.fromisoformat(base["history"]["end"])
        universe_sha = digest(b"synthetic universe before opening")
        financial = json.loads(frozen_financial.read_bytes())
        ids = {s: item["security_id"] for s, item in financial["universe"]["symbols"].items()}
        config = load_config(str(CONFIG))
        official = self.root.parent / "decisions"
        official.mkdir()
        formal = official / "latest_production.json"
        formal.write_text("untouched fixture")
        enrichment = {
            "contract": ENRICHMENT_CACHE_VERSION,
            "market_receive_cutoff_utc": (cutoff + timedelta(minutes=15)).isoformat(),
            "ttl_seconds": cache_policy(), "cache": {"daily": {"hits": 3}},
            "http_responses": {"sec_200": 2}, "wall_seconds": 1.05,
        }

        def capture(folder):
            folder.mkdir()
            pieces = []
            for n in range(2):
                start = first + timedelta(minutes=5 * n)
                finish = start + timedelta(minutes=5)
                arrival = start + timedelta(minutes=20)
                fragment = {
                    "version": SLICE_VERSION, "feed": "sip", "trade_date": base["history"]["start"][:10],
                    "phase": "overnight", "start": start.isoformat(), "end": finish.isoformat(),
                    "requested_at_utc": arrival.isoformat(), "received_at_utc": arrival.isoformat(),
                    "universe_sha256": universe_sha, "security_ids": ids,
                }
                for kind in ("quotes", "trades"):
                    fragment[kind] = {s: [event for event in events if start.isoformat() <= event["t"] < finish.isoformat()]
                                      for s, events in base[kind].items()}
                part = folder / f"part-{n}.json"
                part.write_text(json.dumps(fragment))
                pieces.append(part)
            archive = folder / "sealed.json"
            raw = json.dumps(assemble_market_slices(pieces, indexed=True)).encode()
            archive.write_bytes(raw)
            archive.with_suffix(".sha256.json").write_text(json.dumps({"sha256": digest(raw)}))
            return {"status": "ready", "archive": str(archive), "phase": "overnight", "target_cutoff_utc": cutoff.isoformat()}

        def prepare(archive, target):
            data = json.loads(frozen_financial.read_bytes())
            data["market_archive_sha256"] = digest(archive.read_bytes())
            data["universe_source_sha256"] = universe_sha
            data["enrichment_receipt"] = enrichment
            data["volume_history"]["security_ids"] = {
                s: dict.fromkeys(days, ids[s]) for s, days in data["volume_history"]["symbols"].items() if s in ids
            }
            target.write_text(json.dumps(data))

        def render(archive, inputs):
            with patch("ai_value_scanner.session_selection.load_market_archive", wraps=load_market_archive) as load, patch(
                "ai_value_scanner.session_replay._series", wraps=_series,
            ) as normalize, patch("ai_value_scanner.session_trigger_history._series", wraps=_series) as repeat:
                selection = build_session_selection(archive, inputs, config, delay_seconds=900, capture_clock=True)
            load.assert_called_once_with(archive)
            self.assertEqual(normalize.call_count, len(base["quotes"]))
            repeat.assert_not_called()
            self.assertEqual(selection.trigger_history["status"], "ready")
            self.assertEqual(selection.market["mode"], "recorded_capture")
            return write_session_report(self.reports, selection, config_sha256=self.config_hash)

        published_at = cutoff + timedelta(minutes=21)
        verified_at = published_at + timedelta(seconds=3)
        with patch("ai_value_scanner.reporting.session.datetime", wraps=datetime) as clock:
            clock.now.side_effect = [published_at, verified_at]
            result = run_session_operation(
                **{**self.settings, "asof": published_at}, capture=capture, prepare=prepare, publish=render,
            )
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["last_published"]["first_readable_at_utc"], published_at.isoformat())
        self.assertEqual(result["verified_readable_at_utc"], verified_at.isoformat())
        snapshot = self.reports / result["last_published"]["snapshot"]
        self.assertEqual(result["enrichment"], enrichment)
        self.assertEqual(json.loads((snapshot / "run_manifest.json").read_bytes())["enrichment_receipt"], enrichment)
        page = (snapshot / "daily.html").read_text()
        self.assertIn("LEAD — Detailed Report", page)
        self.assertIn('data-theme="dark"', page)
        self.assertEqual(formal.read_text(), "untouched fixture")
        with self.assertRaisesRegex(ValueError, "no simulated report clock"):
            freeze_session_portfolios([snapshot], smoke=True)
        kwargs = {"smoke": True, "recorded_report_root": self.reports}
        cohort = json.loads(freeze_session_portfolios([snapshot], **kwargs))
        case = cohort["cases"][0]
        self.assertEqual(cohort["scope"], "observed_capture_smoke")
        self.assertEqual(case["report_clock_mode"], "observed_readback")
        self.assertEqual(case["report_available_at"], verified_at.isoformat())
        self.assertEqual(case["publication_receipt_sha256"], result["publication_receipt_sha256"])
        entry, _ = capture_requirements(case, SCENARIOS["primary"])
        self.assertEqual(entry.start, verified_at + timedelta(minutes=5))
        path, = (self.reports / "publication_history").glob("*.json")
        original = json.loads(path.read_bytes())
        path.unlink()
        with self.assertRaisesRegex(ValueError, "no verified publication receipt"):
            freeze_session_portfolios([snapshot], **kwargs)
        path.write_text("[]")
        with self.assertRaisesRegex(ValueError, "invalid session publication receipt"):
            freeze_session_portfolios([snapshot], **kwargs)
        path.write_text(json.dumps({**original, "verified_readable_at_utc": (cutoff + timedelta(days=1)).isoformat()}))
        with self.assertRaisesRegex(ValueError, "too late"):
            freeze_session_portfolios([snapshot], **kwargs)
        early = (cutoff + timedelta(seconds=1)).isoformat()
        path.write_text(json.dumps({**original, "pointer": {**original["pointer"], "first_readable_at_utc": early},
                                    "verified_readable_at_utc": early}))
        with self.assertRaisesRegex(ValueError, "precedes receipt"):
            freeze_session_portfolios([snapshot], **kwargs)
