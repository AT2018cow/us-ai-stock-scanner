import json
import tempfile
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from ai_value_scanner.config import load_config
from ai_value_scanner.reporting.session import write_session_report
from ai_value_scanner.session_auction import auction_prints
from ai_value_scanner.session_replay import _time
from ai_value_scanner.session_selection import build_session_selection
from test_session_selection import CONFIG, write_inputs


def inputs(*, post=False):
    day = "2026-12-07"
    anchor = _time(f"{day}T{'21:00' if post else '14:30'}:00Z")
    cutoff = anchor + timedelta(minutes=10)
    received = cutoff + timedelta(minutes=20)
    ids = {"AAPL": "listing:1"}
    securities = {"AAPL": {"security_id": ids["AAPL"], "exchange": "NASDAQ"}}
    market = {"feed": "sip", "phase": "post_market" if post else "regular", "mode": "recorded_capture",
              "trade_date": day, "cutoff_utc": cutoff.isoformat(), "available_at_utc": received.isoformat(),
              "rows": [{"symbol": "AAPL", "current_quote": {"event_at_utc": (cutoff - timedelta(seconds=2)).isoformat()}}]}
    archive = {"history": {"start": anchor.isoformat(), "security_ids": ids, "capture_slices": [
        {"start": anchor.isoformat(), "received_by_symbol": {"AAPL": (received - timedelta(minutes=5)).isoformat()}}]},
        "trades": {"AAPL": []}}
    return anchor, archive, market, securities


def row(anchor, seconds=1, **other):
    return {"t": (anchor + timedelta(seconds=seconds)).isoformat(), "x": "Q", "z": "C", "i": seconds,
            "p": 100, "s": 16_000, "c": ["@", "O", "X"], **other}


class SessionAuctionTests(unittest.TestCase):
    def test_open_needs_matching_early_transaction_identity_and_clock(self):
        anchor, archive, market, securities = inputs()
        tape = archive["trades"]["AAPL"]
        tape.extend([row(anchor, 0, c=["Q"]), row(anchor, 3, c=["X"]), row(anchor, 4, x="T", z="A"),
                     row(anchor, 5, c=["5"]), row(anchor, 6, c=["O", "Z"]), row(anchor, 7, s=0), row(anchor, 301)])
        self.assertEqual(auction_prints(archive, market, securities, ["AAPL"]), {})
        print_row = row(anchor, 2)
        tape.append(print_row)
        verified = auction_prints(archive, market, securities, ["AAPL"])["AAPL"]
        self.assertEqual((verified["kind"], verified["event_at_utc"], verified["price"]), (
            "opening_trade", print_row["t"], 100,
        ))
        self.assertEqual(verified["available_at_utc"], (anchor + timedelta(minutes=25)).isoformat())
        self.assertEqual(auction_prints(archive, market, {"AAPL": {"security_id": "reuse", "exchange": "NASDAQ"}},
                                        ["AAPL"]), {})
        tape.append(row(anchor, 8, p=102))
        self.assertEqual(auction_prints(archive, market, securities, ["AAPL"]), {})

    def test_close_is_a_separate_auction_and_sparse_sample_does_not_supply_it(self):
        anchor, archive, market, securities = inputs(post=True)
        tape = archive["trades"]["AAPL"]
        tape.extend([row(anchor, 0, c=["M"]), row(anchor, 1, c=["@", "6", "X"], p=101),
                     row(anchor, 2, c=["9"]), row(anchor, 305, c=["6"], p=102)])
        verified = auction_prints(archive, market, securities, ["AAPL"])["AAPL"]
        self.assertEqual((verified["kind"], verified["price"]), ("closing_trade", 101))
        archive["history"]["sampling_mode"] = "fixed_clock_anchor_and_tail"
        self.assertEqual(auction_prints(archive, market, securities, ["AAPL"]), {})

    def test_frozen_regular_decision_report_gets_open_from_the_same_tape(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            tape, source = write_inputs(folder)
            market, dataset = json.loads(tape.read_bytes()), json.loads(source.read_bytes())
            dataset.pop("volume_history")
            symbols = dataset["universe"]["symbols"]
            for item in symbols.values():
                item["exchange"] = "NASDAQ"
            shift = timedelta(hours=12, minutes=30)
            market["checked_at_utc"] = (_time(market["checked_at_utc"]) + shift).isoformat()
            for key in ("start", "end"):
                market["history"][key] = (_time(market["history"][key]) + shift).isoformat()
            market["history"]["security_ids"] = {s: item["security_id"] for s, item in symbols.items()}
            for key in ("quotes", "trades"):
                for events in market[key].values():
                    for event in events:
                        event["t"] = (_time(event["t"]) + shift).isoformat()
            opening = row(_time(market["history"]["start"]), p=99.5)
            market["trades"]["LEAD"].insert(0, opening)
            tape.write_text(json.dumps(market))
            source.write_text(json.dumps(dataset))
            config = replace(load_config(str(CONFIG)), enable_swing_review=True)
            decision = build_session_selection(tape, source, config, delay_seconds=900)
            diagnostic = decision.risk_cards["LEAD"]
            self.assertEqual(diagnostic["regular_open_price"], 99.5)
            self.assertEqual(diagnostic["regular_open_evidence"]["event_at_utc"], opening["t"])
            self.assertEqual(diagnostic["regular_open_evidence"]["availability_basis"], "historical_research")
            report = write_session_report(folder / "output", decision, config_sha256="d" * 64)
            detail = (report / "detailed/LEAD.html").read_text()
            self.assertIn("当日常规开盘 99.50", detail)
            self.assertIn("挂牌交易所开盘成交 · SIP Q/C", detail)
