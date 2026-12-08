import json
import hashlib
import tempfile
import unittest
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ai_value_scanner.session_calendar import Venue, session_clock
from ai_value_scanner.session_discovery import DEFAULT_THRESHOLDS, GapReference, Quote
from ai_value_scanner.session_replay import _replay_loaded_discovery, comparable_dates, replay_discovery
from ai_value_scanner.session_trigger_history import _replay_loaded_first_triggers, replay_first_triggers


class SessionTriggerHistoryTests(unittest.TestCase):
    def test_first_price_window_and_sensitivity_keep_the_same_event_set_and_baseline(self):
        start = datetime(2027, 2, 2, 2, tzinfo=timezone.utc)

        def stamp(offset):
            return (start + timedelta(seconds=offset)).isoformat()

        def quotes(values):
            return [{"t": stamp(t), "bp": p - .01, "ap": p + .01, "bs": 100, "as": 100} for t, p in values]

        archive = {
            "schema_version": 1, "checked_at_utc": stamp(3600),
            "history": {"feed": "sip", "start": stamp(0), "end": stamp(900)},
            "quotes": {"QQQ": quotes([(1, 100), (290, 100), (590, 100), (890, 100)]),
                       "FIRST": quotes([(1, 100), (290, 104), (590, 100), (890, 100)]),
                       "GAP": quotes([(1, 101), (290, 101.8), (590, 101.9), (890, 101.9)])},
            "trades": {symbol: [{"t": stamp(t), "p": 100, "s": 300, "z": "C", "x": "D", "i": t}
                                for t in (120, 420, 720)] for symbol in ("QQQ", "FIRST", "GAP")},
        }
        basis = {"trade_date": "2027-02-02", "symbols": {
            name: {"source": "fixture", "verified_at_utc": stamp(-3600)} for name in archive["quotes"]
        }}
        raw = json.dumps(archive).encode()
        past = start - timedelta(minutes=65)
        reference = GapReference(Quote(past, past, 99.7, 100.3, 100, 100),
                                 Quote(past, past, 100, 100, 100, 100), "adjacent_phase_end", "a" * 64)

        def replay(rules):
            inputs = deepcopy(archive)
            gaps, diagnostics = {}, {}
            with patch("ai_value_scanner.session_gap.load_gap_references", return_value=("a" * 64, {"GAP": reference})):
                market, normalized = _replay_loaded_discovery(
                    raw, inputs, delay_seconds=900, input_basis=basis, discovery_version="v2",
                    prior_market_path=Path("tail.json"), thresholds=rules, opening=gaps, diagnostic_opening=diagnostics,
                )
            trace = _replay_loaded_first_triggers(
                raw, inputs, input_basis=basis, normalized=normalized, opening=gaps, diagnostic_opening=diagnostics,
                discovery_version="v2", thresholds=rules, include_observations=True,
            )
            return trace["observations"], market

        fixed, _ = replay(DEFAULT_THRESHOLDS)
        spread, relaxed = replay(replace(DEFAULT_THRESHOLDS, max_spread=.0075))
        strength, _ = replay(replace(DEFAULT_THRESHOLDS, min_excess=.0075))
        self.assertTrue(next(row for row in relaxed["rows"] if row["symbol"] == "GAP")["opening_gap"])
        for variant in (spread, strength):
            self.assertEqual([(r["v1"], r["price_intervals"]) for r in fixed],
                             [(r["v1"], r["price_intervals"]) for r in variant])
        opening = next(row for row in fixed if row["symbol"] == "FIRST")
        self.assertEqual(opening["cutoff_utc"], stamp(300))
        self.assertAlmostEqual(opening["price_intervals"]["within_phase"]["excess"], .04)
        self.assertEqual(opening["v2"], ["unavailable", None])
        from ai_value_scanner.research.session_gap_study import outside_discovery
        self.assertEqual(outside_discovery(fixed, {"FIRST": "outside_official_pool"})["event_denominator"], 1)

    def test_standalone_cross_section_recovers_auction_when_the_prior_quote_is_too_wide(self):
        start = datetime(2026, 12, 7, 21, tzinfo=timezone.utc)

        def stamp(n):
            return (start + timedelta(seconds=n)).isoformat()

        def quotes(price):
            return [{"t": stamp(t), "bp": price - .01, "ap": price + .01, "bs": 50, "as": 50}
                    for t in (1, 290, 590)]

        archive = {"schema_version": 1, "checked_at_utc": stamp(2400),
                   "history": {"feed": "sip", "start": stamp(0), "end": stamp(600), "security_ids": {"X": "X-1"}},
                   "quotes": {"X": quotes(108), "QQQ": quotes(100)},
                   "trades": {symbol: [{"t": stamp(t), "p": 100, "s": 300, "x": "Q", "z": "C", "i": t,
                                        "c": ["6"] if t == 0 else ["@"]} for t in (0, 120, 420)]
                              for symbol in ("X", "QQQ")}}
        raw = json.dumps(archive).encode()
        section = {"schema_version": 1, "market_archive_sha256": hashlib.sha256(raw).hexdigest(),
                   "price_basis": {"trade_date": "2026-12-07", "symbols": {
                       name: {"source": "fixture", "verified_at_utc": stamp(-3600)} for name in ("X", "QQQ")
                   }}, "universe": {"symbols": {"X": {"security_id": "X-1", "exchange": "NASDAQ"}}}}
        past = start - timedelta(seconds=10)
        bad = GapReference(Quote(past, past, 95, 105, 100, 100), Quote(past, past, 100, 100, 100, 100),
                           "adjacent_phase_end", "a" * 64)
        with tempfile.TemporaryDirectory() as folder:
            market, inputs = Path(folder) / "market.json", Path(folder) / "inputs.json"
            market.write_bytes(raw)
            inputs.write_text(json.dumps(section), encoding="utf-8")
            with patch("ai_value_scanner.session_gap.load_gap_references", return_value=("a" * 64, {"X": bad})):
                result = replay_first_triggers(market, cross_section_path=inputs, discovery_version="v2",
                                               prior_market_path=Path("prior.json"))
            hit, = result["first_by_state"]
            self.assertEqual((hit["symbol"], hit["cutoff_utc"], hit["direction"]), ("X", stamp(600), "up"))

    def test_incremental_first_triggers_match_independent_cutoffs_under_both_clocks(self):
        start = datetime(2027, 2, 2, 2, tzinfo=timezone.utc)

        def stamp(n):
            return (start + timedelta(seconds=n)).isoformat()

        def quotes(values):
            return [{"t": stamp(t), "bp": p - 0.01, "ap": p + 0.01, "bs": 100, "as": 100} for t, p in values]

        archive = {
            "schema_version": 1, "checked_at_utc": stamp(3600),
            "history": {"feed": "sip", "start": stamp(0), "end": stamp(1500), "capture_slices": []},
            "quotes": {
                "QQQ": quotes([(2, 100), (292, 100), (592, 100), (725, 100), (892, 100), (1192, 100), (1492, 100)]),
                "RISE": quotes([(1, 100), (291, 100.2), (591, 101.5), (891, 102.0), (1191, 102.4), (1491, 100.2)]),
                "LATE": quotes([(721, 100), (891, 103), (1191, 105)]),
            },
            "trades": {
                symbol: [{"t": stamp(t), "p": 100, "s": 300, "z": "C", "x": "D", "i": t}
                         for t in (120, 420, 780, 1020, 1320)]
                for symbol in ("QQQ", "RISE", "LATE")
            },
        }
        symbols = set(archive["quotes"])
        for offset, known in zip((0, 300, 600, 900, 1200), (1200, 3000, 2400, 3300, 3550)):
            archive["history"]["capture_slices"].append({
                "start": stamp(offset), "received_by_symbol": {s: stamp(known) for s in symbols},
            })
        basis = {"trade_date": "2027-02-02", "symbols": {
            s: {"source": "fixture security identity", "verified_at_utc": stamp(0), "reference_close": 100} for s in symbols
        }}
        window = session_clock(start, Venue.NYSE_ARCA).window
        volume = {
            "source": "fixture past windows", "feed": "sip", "phase": "overnight", "clock_et": "21:20:00",
            "available_at_utc": stamp(0), "symbols": {
                s: {d: 10000 for d in comparable_dates(window, start + timedelta(minutes=20))} for s in symbols
            },
        }
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            file, price, volume_file, prefix = (root / p for p in ("archive", "price", "volume", "prefix"))
            for path, payload in ((file, archive), (price, basis), (volume_file, volume)):
                path.write_text(json.dumps(payload))
            for observed in (False, True):
                actual = replay_first_triggers(file, price, volume_paths=(volume_file,), capture_clock=observed,
                                               include_lifecycle=True)
                for item, seconds in zip(actual["windows"], (600, 900, 1200, 1500)):
                    limit = stamp(seconds)
                    payload = {**archive, "history": {
                        **archive["history"], "end": limit, "capture_slices": archive["history"]["capture_slices"][:seconds//300],
                    }}
                    for kind in ("quotes", "trades"):
                        payload[kind] = {s: [event for event in rows if event["t"] < limit]
                                         for s, rows in archive[kind].items()}
                    prefix.write_text(json.dumps(payload))
                    snapshot = replay_discovery(prefix, delay_seconds=900, input_basis=basis, capture_clock=observed,
                                                volume_history=volume if seconds == 1200 else None)
                    self.assertEqual(item["counts"], Counter(r["state"] for r in snapshot["rows"]))
                    self.assertEqual(item["available_at_utc"], snapshot["available_at_utc"])
                rise = [(r["state"], r["cutoff_utc"]) for r in actual["first_by_state"] if r["symbol"] == "RISE"]
                self.assertEqual(rise, [("research_lead", stamp(900)), ("confirmed", stamp(1200))])
                transitions = actual["lifecycle"]["transitions"]
                self.assertEqual([x["change"] for x in transitions if x["symbol"] == "RISE"],
                                 ["first_seen", "confirmed", "withdrawn"])
                self.assertFalse(actual["lifecycle"]["tracked"]["RISE"]["active"])
                self.assertEqual(actual["lifecycle"]["tracked"]["LATE"]["last"]["change"], "evidence_lost")
                self.assertFalse(actual["phase_completed"])

    def test_sparse_fixed_cutoff_is_not_continuous_coverage(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "archive.json"
            path.write_text(json.dumps({"schema_version": 1, "history": {
                "feed": "sip", "start": "2026-12-07T02:00:00+00:00", "end": "2026-12-07T04:00:00+00:00",
                "sampling_mode": "fixed_clock_anchor_and_tail",
            }}))
            with self.assertRaisesRegex(ValueError, "continuous phase coverage"):
                replay_first_triggers(path, path)
