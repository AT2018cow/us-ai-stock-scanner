"""Check equal reading slots and retrospective signal persistence against independent archived decisions."""
import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
import json
from pathlib import Path

from ai_value_scanner.market_calendar import latest_completed_session, session_open_utc


def risk_signature(row):
    return (
        {item["code"] for item in row["quality"]["risks"]},
        {item["code"] for item in row["quality"]["missing"]},
        {item["code"] for item in row["entry"]["risks"]},
        {(g["gate_key"],g["status"]) for g in row["entry"]["gate_results"] if g["blocking"]},
    )


def verify(root, start, end):
    history = root / "reports" / "history"
    folders = sorted(p for p in history.iterdir() if start <= p.name <= end and p.is_dir())
    counts = Counter()
    outcomes, events, rows = {}, [], []
    prior_day, prior_digest, prior, prior_daily = None, None, {}, set()
    for folder in folders:
        day = folder.name
        archive = root / "decisions" / day / "production"
        raw = (archive / "run_manifest.json").read_bytes()
        manifest = json.loads(raw)
        ledger = (archive / "decisions.jsonl").read_bytes()
        decisions_sha = sha256(ledger).hexdigest()
        if "decisions_sha256" in manifest:
            assert decisions_sha == manifest["decisions_sha256"], day
            counts["manifest_pins_decisions"] += 1
        stocks = {r["symbol"]: r for r in map(json.loads, ledger.splitlines())}
        outcomes[day] = {s: (r["provenance"].get("cik"), r["action_state"]) for s, r in stocks.items()}
        script = (folder / "review-data.js").read_text(encoding="utf-8")
        prefix, suffix = "window.receiveResearchDay(", ");\n"
        assert script.startswith(prefix) and script.endswith(suffix), day
        data = json.loads(script[len(prefix):-len(suffix)])
        exc_path = archive / "universe_exclusions.jsonl"
        exclusion_hash = sha256(exc_path.read_bytes() if exc_path.exists() else b"").hexdigest()
        manifest_sha = sha256(raw).hexdigest()
        expected_id = sha256(f"{manifest_sha}:{decisions_sha}:{exclusion_hash}".encode("ascii")).hexdigest()
        assert data["digest"] == expected_id and data["day"] == day
        assert data["manifestDigest"] == manifest_sha and data["decisionsDigest"] == decisions_sha
        original, discovery = data["daily"], data["discovery"]
        assert original == manifest["daily_symbols"] and data["weekly"] == manifest["weekly_symbols"]
        assert len(original) == len(set(discovery)) == len(discovery)
        assert set(original) - set(discovery) == set(data["moved"])
        assert set(discovery) - set(original) == set(data["added"])
        assert len(data["added"]) <= 3 and set(stocks) == {r["symbol"] for r in data["records"]}
        if prior_day is not None:
            prior_session = latest_completed_session(session_open_utc(date.fromisoformat(day))).isoformat()
            assert prior_day == prior_session == data["previousDay"] and data["previousDigest"] == prior_digest, day
            upgrades = set()
            stable = set()
            for row in data["records"]:
                sym = row["symbol"]
                current, old = stocks[sym], prior.get(sym)
                identity = current["provenance"].get("cik")
                if not identity or old is None or str(old["provenance"].get("cik")).zfill(10) != str(identity).zfill(10):
                    assert not row["change"]["comparable"]
                    continue
                if current["action_state"] == "PRIORITY_REVIEW" and old["action_state"] != current["action_state"]:
                    upgrades.add(sym)
                    events.append((day, sym, identity, sym in original, sym in discovery))
                same_filing = current["provenance"].get("fundamental_latest_periodic_accession")
                assert row["change"]["action"] == [old["action_state"], current["action_state"]], (day, sym)
                assert row["change"]["entry"] == [old["entry"]["state"], current["entry"]["state"]], (day, sym)
                if same_filing and same_filing == old["provenance"].get("fundamental_latest_periodic_accession"):
                    counts["same_filing"] += 1
                    if (sym in original and sym in prior_daily and old["action_state"] == current["action_state"]
                            and old["quality"]["grade"] == current["quality"]["grade"]
                            and old["entry"]["state"] == current["entry"]["state"]
                            and risk_signature(old) == risk_signature(current)):
                        stable.add(sym)
                    if current["quality"]["grade"] != old["quality"]["grade"]:
                        counts["grade_changes"] += 1
                        old_parts, parts = old["quality"]["component_scores"], current["quality"]["component_scores"]
                        diff = {k for k in parts.keys() | old_parts.keys() if parts.get(k) != old_parts.get(k)}
                        assert diff == set(row["change"]["parts"])
                        if diff == {"valuation_context"} and current["quality"]["confidence"] == old["quality"]["confidence"]:
                            counts["valuation_only"] += 1
            assert upgrades == set(data["upgrades"]), day
            def order(s):
                return stocks[s]["priority"], s

            added = sorted(upgrades - set(original), key=order)[:min(3, len(stable))]
            moved = sorted(stable, key=order, reverse=True)[:len(added)]
            assert added == data["added"] and moved == data["moved"], day
            counts["slots"] += len(original)
            counts["upgrades"] += len(upgrades)
            counts["tracking"] += len(upgrades.intersection(original))
            counts["discovery"] += len(upgrades.intersection(discovery))
            counts["original_daily_changes_visible"] += sum(
                r["change"]["comparable"] and r["change"]["action"][0] != r["change"]["action"][1]
                for r in data["records"] if r["symbol"] in original)
            rows.append([day,len(original),len(upgrades),len(upgrades.intersection(original)),len(upgrades.intersection(discovery))])
        if data["scenarios"]:
            base = data["scenarios"][0]
            assert base["before"] == base["after"] == original and base["rankChanged"] == 0
            counts["scenario_sessions"] += 1
            counts["scenarios_with_member_changes"] += sum(bool(s["added"] or s["removed"]) for s in data["scenarios"][1:])
        prior_day, prior_digest, prior, prior_daily = day, data["digest"], stocks, set(original)

    dates = list(outcomes)
    for day, symbol, identity, tracked, discovered in events:
        i = dates.index(day)
        future = [outcomes[d].get(symbol) for d in dates[i+1:i+4]]
        if len(future) < 3 or any(r is None or r[0] != identity for r in future):
            counts["future_incomplete"] += 1
            continue
        counts["future_complete"] += 1
        persisted = all(r[1] == "PRIORITY_REVIEW" for r in future)
        counts["sustained"] += persisted
        counts["tracking_sustained"] += tracked and persisted
        counts["discovery_sustained"] += discovered and persisted
        if discovered and not tracked:
            counts["extra_complete"] += 1
            counts["extra_sustained"] += persisted
    if not rows:
        raise ValueError("Two or more comparable, exported sessions are required")
    return {"dates":len(dates), "comparisons":len(rows), "counts":dict(counts), "daily_rows":rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=Path("outputs"))
    parser.add_argument("--start", default="2026-11-06")
    parser.add_argument("--end", default="2026-12-01")
    args = parser.parse_args()
    print(json.dumps(verify(args.output_root, args.start, args.end), indent=2))
