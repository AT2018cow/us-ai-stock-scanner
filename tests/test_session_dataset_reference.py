import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ai_value_scanner.research.session_baseline import FROZEN_DATASET_SCOPES
from ai_value_scanner.research.session_dataset_reference import read_frozen_sip_dataset
from scripts.freeze_session_comparison_scope import plan_scope
from test_session_selection import CONFIG


class SessionDatasetReferenceTests(unittest.TestCase):
    def test_daily_reference_drops_future_columns_and_unverified_same_day_filings(self):
        asof = datetime(2026, 10, 1, 12, 45, tzinfo=timezone.utc)
        signal = "2026-09-30"
        root_fields = {
            "signal_date": signal, "watchlist_source": "snapshot:recorded.csv@2026-09-29", "market_asof": signal,
            "market_data_feed": "sip", "price": 90, "dollar_volume": 5_000_000, "ps": 3, "pe": 20, "sic": "1234",
            "qqq_price_to_sma200": 1.1, "qqq_trailing_return_60d": 0.1, "label_end_120": "poison",
            "fwd_ret_120": "poison", "qqq_return_120": "poison",
        }
        data = [{**root_fields, "symbol": s, "cik": i, "fundamental_data_asof": filed} for s, i, filed in (
            ("GOOD", "001", "2026-09-29"), ("LATE", "002", signal), ("FUTURE", "003", "2026-10-01"),
        )]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dataset = root / "dataset.csv"
            with dataset.open("w") as file:
                writer = csv.DictWriter(file, fieldnames=data[0].keys())
                writer.writeheader()
                writer.writerows(data)
            metadata = root / "dataset.meta.json"
            metadata.write_text(json.dumps({"market_data_feed": "sip", "official_market_mode": "sip_eod",
                                            "pre_strategy_cross_section": True}))
            marker = {"sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
                      "metadata_sha256": hashlib.sha256(metadata.read_bytes()).hexdigest()}
            (root / "success.json").write_text(json.dumps(marker))
            with patch("ai_value_scanner.research.session_dataset_reference.build_stock_decisions") as build, patch(
                "ai_value_scanner.research.session_dataset_reference.select_weekly_attention",
            ) as select:
                build.return_value = select.return_value = [SimpleNamespace(
                    symbol="GOOD", priority=1, provenance={"cik": "1"},
                )]
                result = read_frozen_sip_dataset(dataset, signal, CONFIG, asof=asof)
            frame = build.call_args.args[0]
            self.assertEqual(frame["symbol"].tolist(), ["GOOD"])
            self.assertFalse({"label_end_120", "fwd_ret_120", "qqq_return_120"}.intersection(frame.columns))
            self.assertEqual(result["daily_symbols"], ["GOOD"])
            self.assertEqual(result["scope"], FROZEN_DATASET_SCOPES["pit_watchlist"])
            self.assertIsNone(result["baseline_evidence"]["first_readable_at_utc"])
            self.assertEqual(result["baseline_evidence"]["baseline_regime"], "up")
            self.assertEqual(result["baseline_evidence"]["point_in_time_rows"], 1)
            with self.assertRaisesRegex(ValueError, "cannot certify outside-pool"):
                plan_scope(root, cutoff=asof, feed="sip", delay_seconds=900, outside=["OUT"], pool_count=0,
                           frozen_dataset=dataset, frozen_session=signal)
            dataset.write_bytes(dataset.read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                read_frozen_sip_dataset(dataset, signal, CONFIG, asof=asof)
            with self.assertRaisesRegex(ValueError, "predate the decision cutoff"):
                read_frozen_sip_dataset(dataset, signal, CONFIG, asof=asof.replace(day=30, month=9))
