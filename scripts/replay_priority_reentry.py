"""P1-2. Replay only consecutive, pinned production SIP archives."""
from __future__ import annotations

import argparse
from collections import deque
import json
from pathlib import Path

import pandas as pd

from ai_value_scanner.decision.integrated import select_daily_attention
from ai_value_scanner.decision.model import stock_decisions_from_jsonl
from ai_value_scanner.decision.research_workflow import ResearchArchive, comparable_archives
from ai_value_scanner.decision.review import issuer_cik
from ai_value_scanner.reporting.publication import validate_publication_reports
from ai_value_scanner.research.provenance import sha256_file


def issuer(d):
    return issuer_cik(d.provenance.get("cik"))


def reentry(decisions, yesterday, history):
    reasons = {}
    ordinary = select_daily_attention(decisions, previous_daily_symbols=history[-1], reasons=reasons)
    selected = [d.symbol for d in ordinary]
    if len(history) < 10:
        return selected, [], None
    recent = {cik for day in history for cik in day.values() if cik}
    prior = {d.symbol: d for d in yesterday}
    candidates = [d for d in decisions if d.symbol not in selected and
                  d.quality.grade.value == "A" and d.entry.state.value == "ENTRY_READY"
                  and d.action_state.value == "PRIORITY_REVIEW" and issuer(d) in recent
                  and issuer(d) not in history[-1].values() and d.symbol in prior
                  and issuer(prior[d.symbol]) == issuer(d)
                  and prior[d.symbol].entry.state.value != "ENTRY_READY"]
    candidates.sort(key=lambda d: (d.priority,d.symbol))
    grace = [s for s in selected if reasons[s] == "grace"]
    removed = None
    if candidates and grace:
        removed = grace[-1]
        names = set(selected) - {removed} | {candidates[0].symbol}
        selected = [d.symbol for d in sorted(decisions,key=lambda d: (
            d.action_state.value != "PRIORITY_REVIEW", d.priority, d.symbol)) if d.symbol in names]
    return selected, [d.symbol for d in candidates], removed


def replay(archives):
    previous = None
    history = deque(maxlen=10)
    base = []
    for current in archives:
        ds = current.decisions
        if not comparable_archives(current, previous):
            history.clear()
            base = current.daily
            selected, candidates, removed = base, [], None
            changes = (None,None)
        else:
            normal = [d.symbol for d in select_daily_attention(ds, previous_daily_symbols=base)]
            if normal != current.daily:
                raise ValueError(f"daily baseline mismatch {current.day}")
            selected, candidates, removed = reentry(ds, previous.decisions, history)
            changes = (len(set(normal)-set(base)), len(set(selected)-set(history[-1])))
            base = normal
        yield dict(day=current.day, warmup=len(history)<10, eligible=" ".join(candidates),
                   replaced=removed, baseline_new=changes[0], shadow_new=changes[1],
                   added=" ".join(sorted(set(selected)-set(base))),
                   lost=" ".join(sorted(set(base)-set(selected))))
        history.append({d.symbol:issuer(d) for d in ds if d.symbol in selected})
        previous = current


def archives():
    hashes = json.loads(Path("docs/momentum_watch_20261229/manifest.json").read_text())["publication_inputs"]
    for path, digest in sorted(hashes.items()):
        if not path.endswith("run_manifest.json"):
            continue
        folder = Path(path).parent
        data = folder/"decisions.jsonl"
        if sha256_file(path)!=digest or sha256_file(data)!=hashes[str(data)]:
            raise ValueError("daily study input mismatch")
        m = json.loads(Path(path).read_text())
        validate_publication_reports(folder,m,require_sip=True)
        yield ResearchArchive(m, stock_decisions_from_jsonl(data.read_text()),digest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    dest = parser.parse_args().output.resolve()
    if dest.is_relative_to(Path("outputs/decisions").resolve()):
        parser.error("production archive forbidden")
    table = pd.DataFrame(replay(archives()))
    print(table.to_string(index=False))
    table.to_csv(dest,index=False,mode="x")
