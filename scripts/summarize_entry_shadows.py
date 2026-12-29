"""Verify replay identity, recompute paired net outcomes and attribute changes."""
from collections import Counter
from pathlib import Path
import argparse
import json

import pandas as pd
import numpy as np

from ai_value_scanner.research.provenance import sha256_file
if __package__:
    from .evaluate_entry_shadows import VARIANTS
else:
    from evaluate_entry_shadows import VARIANTS

GOAL1 = Path("docs/momentum_watch_20261229/manifest.json")
SETTLEMENT = Path("scripts/evaluate_momentum_watch.py")
PARITY = Path("docs/value_pullback_optimization_20261106/baseline_parity.json")
PARITY_SHA256 = "5768db8258d02bb04a31e6af17b7f86d799a971f5d15d5e1b05db40b731b8e73"


def verify_file(inputs, path, expected):
    if sha256_file(path) != expected:
        raise ValueError(f"frozen input mismatch: {path}")
    inputs[str(path)] = expected


def verify_baselines(inputs, root, scopes):
    verify_file(inputs, PARITY, PARITY_SHA256)
    parity = json.loads(PARITY.read_text())
    for scope in sorted(set(scopes)):
        pins = parity[scope.removesuffix("_weekly")]["inputs"]
        for filename in ("slots.csv", "cohorts.csv"):
            relative = Path("evaluations") / f"evaluation_sip_{scope}_v2" / filename
            verify_file(inputs, root / relative, pins[str(relative)])


def summarize(source, out):
    hashes = json.loads((source/"complete.json").read_text())
    inputs = json.loads((source/"sources.json").read_text())
    for path, digest in inputs.items():
        if sha256_file(path) != digest:
            raise ValueError("changed source: "+path)
    if str(GOAL1) not in inputs:
        raise ValueError("missing Goal 1 manifest identity")
    reference = json.loads(GOAL1.read_text())
    verify_file(inputs, SETTLEMENT, reference["sources_and_cross_inputs"][str(SETTLEMENT)])
    if __package__:
        from .evaluate_momentum_watch import ROOT, SETS, HORIZONS, settle
    else:
        from evaluate_momentum_watch import ROOT, SETS, HORIZONS, settle
    verify_baselines(inputs, ROOT, SETS.values())
    frames = []
    for name,scope in SETS.items():
        path = source/f"{name}.csv"
        if sha256_file(path)!=hashes[name]:
            raise ValueError("changed cohort file")
        d = pd.read_csv(path,keep_default_na=False)
        raw = ROOT/"datasets"/name/"dataset.csv"
        if sha256_file(raw)!=reference["sources_and_cross_inputs"][str(raw)]:
            raise ValueError("changed input")
        prices = pd.read_csv(raw, low_memory=False, usecols=lambda c: c in ("signal_date","symbol") or
                             c.startswith(("fwd_ret_","label_end_","qqq_label_end_","qqq_return_")))
        lookup = prices.set_index(["signal_date","symbol"]).to_dict("index")
        if not all(set(g.variant)=={"base",*VARIANTS} and len(g)==5 for _,g in d.groupby("day")):
            raise ValueError("missing variant or duplicate")
        for h in HORIZONS:
            d[f"net{h}"] = pd.to_numeric(d[f"net{h}"])
        d["scope"] = scope
        d["contributions"] = [{} for _ in d.index]
        for i,r in d.iterrows():
            positions = r.held.split()
            if not set(positions)<=set(r.symbols.split()) or len(positions)>15:
                raise ValueError("position error")
            for h in HORIZONS:
                if pd.isna(r[f"net{h}"]):
                    continue
                values = {s:settle(lookup[r.day,s],r.day,h)[0]/15 for s in positions}
                if abs(sum(values.values())-r[f"net{h}"])>1e-10:
                    raise ValueError("fixed-weight mismatch")
                if h==60:
                    d.at[i,"contributions"] = values
        frames.append(d)
    results, differences = [], []
    for scope,g in pd.concat(frames).groupby("scope"):
        folder = ROOT/"evaluations"/f"evaluation_sip_{scope}_v2"
        slots = pd.read_csv(folder/"slots.csv")
        slots = slots[(slots.variant=="baseline") & (slots.horizon==20) & (slots["view"]=="list")]
        expected = slots.groupby("signal_date").symbol.agg(" ".join)
        b = g[g.variant=="base"].set_index("day").sort_index()
        if not b.symbols.eq(expected.reindex(b.index,fill_value="")).all():
            raise ValueError("archived order mismatch")
        cohorts = pd.read_csv(folder/"cohorts.csv")
        ref = cohorts[(cohorts.variant=="baseline") & (cohorts["view"]=="usage")]
        for h in HORIZONS:
            check = ref[ref.horizon==h].set_index("signal_date").sort_index()
            if set(b.index)!=set(check.index):
                raise ValueError("date mismatch")
            valid = check.research_qualified & check.qqq_return.notna()
            np.testing.assert_allclose(b.loc[valid,f"net{h}"], check.loc[valid,"net_return"], atol=1e-10)
        qualified = check.index[check.research_qualified]
        for key in VARIANTS:
            v = g[g.variant==key].set_index("day").sort_index()
            def diff(day,field):
                a, c = set(b.at[day,field].split()), set(v.at[day,field].split())
                return " ".join(sorted(c-a)), " ".join(sorted(a-c))
            for day in qualified:
                added, lost = diff(day,"symbols")
                opened, closed = diff(day,"held")
                if added or lost or opened or closed:
                    differences.append(dict(scope=scope,day=day,variant=key,added=added,lost=lost,
                                            opened=opened,closed=closed,delta60=v.at[day,"net60"]-b.at[day,"net60"]))
            counts = {k:int(pd.to_numeric(v[k]).sum()) for k in ("pool","affected","cleared","states","ready")}
            for h in HORIZONS:
                col = f"net{h}"
                table = pd.concat([b[col],v[col]],axis=1,keys=["base","candidate"]).loc[qualified].dropna()
                delta = table.candidate-table.base
                concentration = {}
                if h==60:
                    effects = Counter()
                    for day in table.index:
                        effects.update(v.at[day,"contributions"])
                        effects.subtract(b.at[day,"contributions"])
                    best = max(effects,key=effects.get,default=None)
                    by_year = delta.groupby(delta.index.str[:4]).sum()
                    concentration = dict(best_symbol=best if best and effects[best]>0 else "",
                                         without_best_contribution=delta.mean()-max(0,effects[best])/len(delta),
                                         best_year=by_year.idxmax() if by_year.max()>0 else "",
                                         without_best_year=delta[delta.index.str[:4]!=by_year.idxmax()].mean()
                                         if len(by_year)>1 else None)
                results.append(dict(scope=scope,variant=key,horizon=h,**counts,
                                    changes=int((b.symbols!=v.symbols).sum()),
                                    additions=sum(len(diff(day,"symbols")[0].split()) for day in qualified),
                                    dates=len(delta),base=table.base.mean(),candidate=table.candidate.mean(),
                                    delta=delta.mean(),median_delta=delta.median(),
                                    worse=int((delta < -1e-10).sum()),better=int((delta > 1e-10).sum()),
                                    base_p10=table.base.quantile(.1),candidate_p10=table.candidate.quantile(.1),
                                    **concentration))
    out.mkdir(parents=True)
    pd.DataFrame(results).to_csv(out/"comparison.csv",index=False)
    pd.DataFrame(differences).to_csv(out/"changes.csv",index=False)
    inputs[str(Path(__file__).relative_to(Path.cwd()))] = sha256_file(__file__)
    (out/"identity.json").write_text(json.dumps(dict(inputs=inputs,ledgers=hashes),indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    args = p.parse_args()
    if args.output.resolve().is_relative_to(Path("outputs/decisions").resolve()):
        p.error("production output forbidden")
    summarize(args.source,args.output)
