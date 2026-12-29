"""Report Goal 1 daily exposure and returns from the frozen replay ledgers."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import pandas as pd

from ai_value_scanner.decision.model import stock_decisions_from_jsonl
from ai_value_scanner.decision.momentum_watch import screen, persistent, industries
from ai_value_scanner.decision.research_workflow import ResearchArchive, comparable_archives
from ai_value_scanner.reporting.momentum_watch import displayed_symbols
from ai_value_scanner.reporting.publication import validate_publication_reports
from ai_value_scanner.research.provenance import sha256_file
from evaluate_momentum_watch import checked_inputs, SETS, HORIZONS


def coverage(root, out):
    hashes, daily, details, events = {}, [], [], []
    previous = None
    days = []
    period = 0
    for path in sorted(root.glob("*/production/run_manifest.json")):
        m = json.loads(path.read_text())
        if m.get("input_provenance", {}).get("market_data_mode") != "sip_eod":
            print("excluding non SIP", path.parent.parent.name)
            continue
        md, data = path.parent/"action_list.md", path.parent/"decisions.jsonl"
        validate_publication_reports(path.parent, m, require_sip=True)
        hashes.update({str(p): sha256_file(p) for p in (path,md,data)})
        archive = ResearchArchive(m, stock_decisions_from_jsonl(data.read_text()), hashes[str(path)])
        if not comparable_archives(archive, previous):
            days = []
            period += 1
        previous = archive
        d = screen(archive.day, archive.decisions, archive.daily, displayed_symbols(md.read_text()))
        days.insert(0,d)
        for variant, attr in [('B','original'), ('C','watch')]:
            members = getattr(d,attr)
            new = [s for s in members[:10] if s not in getattr(days[1],attr)[:10]
                   and d.identities[s] and d.identities[s] == days[1].identities.get(s)] if len(days)>1 else []
            ref = d.reference
            daily.append(dict(day=d.day, variant=variant, reference=len(ref), baseline=len(ref & d.visible),
                              main=len(ref & d.daily), extra=len(ref & d.extra), total=len(members),
                              first10=len(ref.intersection(members[:10])), added10=len(ref.intersection(members[:10])-d.visible), all_hits=len(ref.intersection(members)),
                              new10=len(new) if len(days)>1 else None,
                              independent=len(set(members)-d.visible),
                              added=len(ref.intersection(members)-d.visible),
                              missed=len(ref-d.visible-set(members)),
                              persistent_old=len(persistent(days)) if len(days)>=5 else None,
                              persistent_new=len(persistent(days,attr)) if len(days)>=5 else None))
        for s,cik in d.identities.items():
            r = d.rows.get(s)
            details.append(dict(day=d.day,period=period,i=len(days)-1,symbol=s,cik=cik,ref=s in ref,old=s in d.visible,
                                B=s in d.original,C=s in d.watch,C10=s in d.watch[:10],sic=r.industry if r else None,
                                r20=r.r20 if r else None,shape=r.shape if r else None))
        print(d.day, len(ref), len(d.watch), industries(days)[0][:1],flush=True)
    pd.DataFrame(daily).to_csv(out/"daily.csv", index=False)
    pd.DataFrame(details).to_csv(out/"details.csv", index=False)
    (out/"daily_inputs.json").write_text(json.dumps(hashes,indent=2))
    # Only follow comparable contiguous issuer runs. First reference per run.
    f = pd.DataFrame(details)
    for (period,s,cik),g in f.groupby(["period","symbol","cik"]):
        for _,run in g.groupby(g.i.diff().ne(1).cumsum()):
            if not run.ref.any():
                continue
            start = run.loc[run.ref,"i"].min()
            for col in ("old","B","C","C10"):
                hit = run.loc[(run.i>=start) & (run.old | run[col]), "i"]
                events.append(dict(period=period, symbol=s, variant=col, start=start, delay=hit.min()-start))
    pd.DataFrame(events).to_csv(out/"delay.csv",index=False)


def summarize(source,out):
    files = json.loads((source/"complete.json").read_text())
    if files.keys() != SETS.keys() or json.loads((source/"inputs.json").read_text()) != checked_inputs():
        raise ValueError("study identity mismatch")
    frames = []
    for name, digest in files.items():
        path = source/f"{name}.csv"
        if sha256_file(path) != digest:
            raise ValueError("member ledger changed")
        frames.append(pd.read_csv(path))
    all_rows = pd.concat(frames, ignore_index=True)
    summary, paired = [], []
    for scope,group in all_rows.groupby("scope"):
        # Preserve intervening dates on which all three lists were empty.
        raw_dates = set()
        for name, kind in SETS.items():
            if kind == scope:
                raw_dates.update(pd.read_csv(Path("outputs/review_followup_20261106/datasets") /
                                             name / "dataset.csv", usecols=["signal_date"]).signal_date)
        dates = {day:i for i,day in enumerate(sorted(raw_dates))}
        g = group.sort_values("day").copy()
        g["i"] = g.day.map(dates)
        g["year"] = g.day.str[:4]
        # Use a common date axis, even when a variant has no members.
        g["unique"] = ~g.duplicated(["day","symbol"],keep=False)
        top = g[g["rank"]<=10].copy()
        top["exclusive"] = ~top.duplicated(["day","symbol"],keep=False)
        top["first"] = top.groupby(["variant","symbol","cik"]).i.diff().ne(1) & top.cik.notna()
        for h in HORIZONS:
            series = {}
            for label,t in (("list",g[(g.variant=="A") | (g["rank"]<=10)]),
                            ("first",top[top["first"] & (top.variant!="A")]),
                            ("exclusive10",top[top.exclusive & (top.variant!="A")]),
                            ("full",g[g.variant!="A"]),
                            ("unique",g[g.unique & (g.variant!="A")])):
                for key,v in t.groupby("variant"):
                    splits = [("all",v)]
                    if label=="list":
                        splits += list(v.groupby("market")) + list(v.groupby("year"))
                    for segment,part in splits:
                        valid = part.dropna(subset=[f"net{h}"])
                        returns = valid.groupby("day")[f"net{h}"].mean()
                        excess = valid.groupby("day")[f"excess{h}"].mean()
                        summary.append(dict(scope=scope, horizon=h, view=label, variant=key, segment=segment,
                                            dates=len(returns), available=len(valid), selected=len(part),
                                            mean=returns.mean(), median=returns.median(),
                                            positive=(returns>0).mean(), excess=excess.mean(),
                                            largest_share=valid.symbol.value_counts(normalize=True).max()))
                        if segment=="all" and label=="list":
                            series[key] = returns
            for a,b in (("C","B"),("C","A"),("B","A")):
                diff = (series[a]-series[b]).dropna()
                paired.append(dict(scope=scope,horizon=h,pair=a+"-"+b,dates=len(diff),mean=diff.mean()))
    pd.DataFrame(summary).to_csv(out/"summary.csv", index=False)
    pd.DataFrame(paired).to_csv(out/"paired.csv", index=False)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--source",type=Path)
    args = p.parse_args()
    if args.output.resolve().is_relative_to(Path("outputs/decisions").resolve()):
        p.error("production archive forbidden")
    args.output.mkdir(parents=True)
    if args.source:
        summarize(args.source,args.output)
    else:
        coverage(Path("outputs/decisions"),args.output)
