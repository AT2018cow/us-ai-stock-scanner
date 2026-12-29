"""Historical Goal 1 study. Run from the repository root, with a fresh output path."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path

import pandas as pd

from ai_value_scanner.config import load_config
from ai_value_scanner.decision.integrated import build_stock_decisions, select_weekly_attention
from ai_value_scanner.decision.momentum_watch import screen
from ai_value_scanner.decision.universe import apply_price_liquidity_prefilter
from ai_value_scanner.evaluation.backtest import holding_session_dates
from ai_value_scanner.research.provenance import sha256_file
from ai_value_scanner.research.top15_backtest import market_group, number, validate_inputs

ROOT = Path("outputs/review_followup_20261106")
CONFIG = Path("configs/config.production.json")
SETS = {"sip_2016_2020_v1": "monthly", "sip_2021_2026_v1": "monthly",
        "sip_covid_weekly_v1": "covid_weekly", "sip_bear_weekly_v1": "bear_weekly"}
HORIZONS = (20, 60, 120)


def checked_inputs():
    paths = [CONFIG, Path(__file__), *Path("src/ai_value_scanner").rglob("*.py")]
    for name, scope in SETS.items():
        ledger = ROOT / "evaluations" / f"evaluation_sip_{scope}_v2" / "manifest.json"
        inputs = json.loads(ledger.read_text())["inputs"]
        for filename in ("dataset.csv", "dataset.meta.json"):
            p = ROOT / "datasets" / name / filename
            if sha256_file(p) != inputs[f"research/review_followup_20261106_v1/datasets/{name}/{filename}"]:
                raise ValueError(f"frozen input mismatch: {p}")
            paths.append(p)
        m = json.loads(p.read_text())
        if (m["market_data_feed"], m["roundtrip_cost"], m["entry_price_mode"], m["exit_price_mode"]) != (
                "sip", .003, "next_open", "close"):
            raise ValueError("unexpected label contract")
    return {str(p): sha256_file(p) for p in paths}


def settle(row, day, h):
    exit_day = holding_session_dates(day, h)[1].date().isoformat()
    if row[f"label_end_{h}"] == row[f"qqq_label_end_{h}"] == exit_day:
        stock, qqq = number(row[f"fwd_ret_{h}"]), number(row[f"qqq_return_{h}"])
        if stock is not None and qqq is not None:
            return stock, stock - qqq
    return None, None


def evaluate(args):
    name, smoke = args
    df = pd.read_csv(ROOT / "datasets" / name / "dataset.csv", low_memory=False)
    validate_inputs(df)
    if not df.market_data_feed.eq("sip").all():
        raise ValueError("unexpected market feed")
    cfg = load_config(CONFIG)
    out = []
    for i, (day, g) in enumerate(df.groupby("signal_date")):
        if smoke and i:
            break
        for col in ("qqq_price_to_sma200", "qqq_trailing_return_60d"):
            if g[col].nunique(dropna=False) != 1:
                raise ValueError(f"mixed {col} on {day}")
        regime = market_group(g.qqq_price_to_sma200.iloc[0], g.qqq_trailing_return_60d.iloc[0])
        eligible, _ = apply_price_liquidity_prefilter(
            g, min_price=cfg.min_price, min_dollar_volume=cfg.min_dollar_volume, market_data_feed="sip")
        features = eligible.drop(columns=[c for c in eligible if c.startswith(
            ("fwd_ret_", "qqq_return_", "label_end_", "qqq_label_end_"))])
        ds = build_stock_decisions(features, decision_date=day, generated_at_utc=day+"T23:59:59Z", policy_version="v2")
        top = [d.symbol for d in select_weekly_attention(ds, cap=15)]
        view = screen(day, ds, top, frozen=True)
        groups = {"A": top, "B": view.original, "C": view.watch}
        lookup = g.set_index("symbol").to_dict("index")
        if i % 10 == 0:
            print(name, day, len(ds), {k: len(v) for k,v in groups.items()}, flush=True)
        for key, members in groups.items():
            for rank, s in enumerate(members, 1):
                row = lookup[s]
                record = dict(scope=SETS[name], day=day, market=regime, variant=key,
                              symbol=s, cik=row["cik"], rank=rank)
                for h in HORIZONS:
                    record[f"net{h}"], record[f"excess{h}"] = settle(row, day, h)
                out.append(record)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    out = args.output.resolve()
    if out.is_relative_to(Path("outputs/decisions").resolve()):
        parser.error("production archive forbidden")
    identity = checked_inputs()
    out.mkdir(parents=True)
    (out/"inputs.json").write_text(json.dumps(identity, sort_keys=True, indent=2))
    names = ["sip_2021_2026_v1", "sip_bear_weekly_v1"] if args.smoke else list(SETS)
    with ProcessPoolExecutor(max_workers=2) as pool:
        for name, rows in zip(names, pool.map(evaluate, [(n,args.smoke) for n in names])):
            pd.DataFrame(rows).to_csv(out/f"{name}.csv", index=False)
    if checked_inputs() != identity:
        raise ValueError("input changed during study")
    (out/"complete.json").write_text(json.dumps({n: sha256_file(out/f"{n}.csv") for n in names}))


if __name__ == "__main__":
    main()
