"""Goal 2. Offline one-factor comparisons on the pinned Goal 1 SIP inputs."""
from dataclasses import replace
from pathlib import Path
import json

import pandas as pd

from ai_value_scanner.decision.action import assign_action_priorities_v2, map_action_state_v2
from ai_value_scanner.decision.entry import _Bands, _entry_v2
from ai_value_scanner.decision.integrated import build_stock_decisions, select_weekly_attention
from ai_value_scanner.decision.universe import apply_price_liquidity_prefilter
from ai_value_scanner.evaluation.backtest import holding_session_dates
from ai_value_scanner.research.provenance import sha256_file
from ai_value_scanner.research.top15_backtest import validate_inputs, number

VARIANTS = {
    "recovery": (_Bands(recovery=True), "ret60_trend"),
    "sma": (_Bands(sma=1.10), "sma50_band"),
    "ret": (_Bands(ret=.15), "ret20_band"),
    "high": (_Bands(high=.12), "overextension"),
}
HORIZONS = (20, 60, 120)


def affected(row):
    sma = number(row["price_to_sma50"])
    ret = number(row["return_20d"])
    trend = number(row["return_60d"])
    high = number(row["range_position_52w"])
    if VARIANTS["recovery"][0].waive(sma, ret, trend):
        yield "recovery"
    if sma is not None and 1.08 < sma <= 1.10:
        yield "sma"
    if ret is not None and .12 < ret <= .15:
        yield "ret"
    if high is not None and high >= .95 and ret is not None and .08 < ret <= .12:
        yield "high"


def shadow(d, row, key):
    bands, target = VARIANTS[key]
    entry = _entry_v2(row, decision_date=d.decision_date, market_asof=d.entry.market_asof,
                      runtime_reference_date=None, bands=bands)
    before = {g.gate_key:g for g in d.entry.gate_results}
    after = {g.gate_key:g for g in entry.gate_results}
    if not before[target].blocking or not all(before[k].blocking == after[k].blocking
                                               for k in before if k != target):
        raise ValueError(f"unregistered gate change: {key} {d.symbol}")
    if key == "recovery" and after[target].status != "WARN":
        raise ValueError("recovery warning missing")
    action, _ = map_action_state_v2(d.quality, entry)
    return replace(d, entry=entry, action_state=action), not after[target].blocking


def fixed_return(day, horizon, positions, lookup, benchmark_exit):
    expected = holding_session_dates(day, horizon)[1].date().isoformat()
    if expected != benchmark_exit:
        return None
    total = 0.
    for s in sorted(positions):
        row = lookup[s]
        value = number(row[f"fwd_ret_{horizon}"])
        if (value is None or row[f"label_end_{horizon}"] != expected
                or row[f"qqq_label_end_{horizon}"] != expected
                or number(row[f"qqq_return_{horizon}"]) is None):
            return None
        total += value/15
    return total


def run_day(day, group, minimums):
    qualified, _ = apply_price_liquidity_prefilter(
        group, min_price=minimums[0], min_dollar_volume=minimums[1], market_data_feed="sip")
    features = qualified.drop(columns=[c for c in qualified if c.startswith(
        ("fwd_ret_", "qqq_return_", "label_end_", "qqq_label_end_"))])
    decisions = build_stock_decisions(features, decision_date=day,
                                      generated_at_utc=day+"T23:59:59Z",policy_version="v2")
    changes = {k:{} for k in VARIANTS}
    metrics = {k:dict(affected=0, cleared=0, states=0, ready=0) for k in VARIANTS}
    inputs = features.set_index("symbol").to_dict("index")
    for d in decisions:
        row = inputs[d.symbol]
        for key in affected(row):
            new, cleared = shadow(d,row,key)
            changes[key][d.symbol] = new
            counts = metrics[key]
            counts["affected"] += 1
            counts["cleared"] += int(cleared)
            counts["states"] += int(new.entry.state != d.entry.state)
            counts["ready"] += int(new.entry.state.value == "ENTRY_READY")
    lists = {"base":select_weekly_attention(decisions)}
    for key, patch in changes.items():
        ranked = assign_action_priorities_v2(patch.get(d.symbol,d) for d in decisions)
        lists[key] = select_weekly_attention(ranked)
    lookup = group.set_index("symbol").to_dict("index")
    exits = {}
    for h in HORIZONS:
        labels = group[f"qqq_label_end_{h}"].dropna().unique()
        if len(labels)>1 or group[f"qqq_return_{h}"].nunique()>1:
            raise ValueError("mixed QQQ evidence")
        exits[h] = labels[0] if len(labels) else None
    result = []
    for key, top in lists.items():
        symbols = [d.symbol for d in top]
        held = {d.symbol for d in top if d.entry.state.value=="ENTRY_READY"
                and d.action_state.value=="PRIORITY_REVIEW"}
        result.append(dict(day=day, variant=key, pool=len(decisions), symbols=" ".join(symbols),
                           held=" ".join(sorted(held)), **metrics.get(key,{}),
                           **{f"net{h}":fixed_return(day,h,held,lookup,exits[h]) for h in HORIZONS}))
    return result


def run_file(root, name, identity, minimums, smoke):
    p = Path(root)/"datasets"/name/"dataset.csv"
    meta = p.with_suffix(".meta.json")
    for f in (p,meta):
        if sha256_file(f) != identity[f"outputs/review_followup_20261106/datasets/{name}/{f.name}"]:
            raise ValueError(f"input mismatch {name}")
    m = json.loads(meta.read_text())
    if (m["market_data_feed"],m["entry_price_mode"],m["exit_price_mode"],m["roundtrip_cost"]) != (
            "sip","next_open","close",.003):
        raise ValueError("label contract mismatch")
    frame = pd.read_csv(p,low_memory=False)
    validate_inputs(frame)
    if not frame.market_data_feed.eq("sip").all():
        raise ValueError("unexpected feed")
    rows = []
    for i,(day,g) in enumerate(frame.groupby("signal_date")):
        if smoke and i:
            break
        rows.extend(run_day(day,g,minimums))
        if i%10==0:
            print(name,day,len(rows)//5,flush=True)
    return rows
