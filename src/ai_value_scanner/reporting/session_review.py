"""Project immutable session evidence into the existing offline workbench."""

import hashlib
import json
from pathlib import Path
import re

from ..decision.discovery import TICKER_PATTERN
from ..decision.model import stock_decisions_from_jsonl
from ..decision.research_workflow import _record
from ..fundamentals.accounting import finite_number
from ..market_calendar import latest_completed_session
from ..market_data import SIP_PUBLICATION_DELAY
from ..research.session_baseline import DATASET_CLOCK, FROZEN_DATASET_SCOPES, RECONSTRUCTED_CLOCK, RECONSTRUCTED_SCOPE
from ..session_replay import _time
from .review_brief import judgment

PHASE_LABELS = {"overnight": "夜盘", "pre_market": "盘前", "regular": "常规盘", "post_market": "盘后"}
DIGEST = re.compile(r"[a-f0-9]{64}")
SECURITY_ID = re.compile(r"[A-Za-z0-9:._-]{1,160}")


def review_option(raw: dict, digest: str) -> dict:
    if (not DIGEST.fullmatch(digest) or raw["digest"] != digest or raw["phase"] not in PHASE_LABELS
            or raw["feed"] not in {"sip", "boats"} or raw["clockMode"] not in {"recorded_capture", "historical_research"}
            or not DIGEST.fullmatch(raw["configDigest"])):
        raise ValueError("invalid session review option")
    _time(raw["cutoff"])
    return {key: raw[key] for key in ("digest", "phase", "feed", "clockMode", "cutoff", "configDigest")}


def _read_bound(snapshot: Path, manifest: dict, path: str) -> bytes:
    file = snapshot / path
    if file.is_symlink() or not file.resolve().is_relative_to(snapshot.resolve()):
        raise ValueError("session review file outside snapshot")
    raw = file.read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest["files_sha256"].get(path):
        raise ValueError(f"session review checksum mismatch: {path}")
    return raw


def load_session_review(root: Path, snapshot: Path, published: dict) -> tuple[dict, dict[str, bytes]]:
    """Read projection inputs only if each matches the same selected manifest."""
    from .session import read_session_publication_receipt

    raw = (snapshot / "run_manifest.json").read_bytes()
    manifest = json.loads(raw)
    if not isinstance(manifest, dict) or any(published.get(k) != v for k, v in manifest.items()):
        raise ValueError("session review manifest changed after pointer validation")
    digest = hashlib.sha256(raw).hexdigest()
    cap = manifest["attention_cap"]
    day = manifest["trade_date"]
    phase = manifest["phase"]
    mode = manifest["clock_mode"]
    option = review_option({"digest": digest, "phase": phase, "feed": manifest["feed"], "clockMode": mode,
                            "cutoff": manifest["cutoff_utc"], "configDigest": manifest["config_sha256"]}, digest)
    decisions_raw = _read_bound(snapshot, manifest, "decisions.jsonl")
    market = json.loads(_read_bound(snapshot, manifest, "market.json"))
    if any(market[key] != val for key, val in (("cutoff_utc", option["cutoff"]), ("trade_date", day),
                                             ("feed", option["feed"]), ("phase", phase), ("mode", mode),
                                             ("input_sha256", manifest["market_sha256"]))):
        raise ValueError("session review market identity mismatch")
    available = market.get("available_at_utc", market.get("simulated_available_at_utc") if mode == "historical_research" else None)
    cutoff = _time(option["cutoff"])
    if _time(available) < cutoff:
        raise ValueError("session review availability precedes its market cutoff")
    closed = latest_completed_session(min(cutoff, _time(available) - SIP_PUBLICATION_DELAY))
    decisions = stock_decisions_from_jsonl(decisions_raw.decode(), session_completed_day=closed.isoformat())
    state = json.loads(_read_bound(snapshot, manifest, "coverage.json"))
    names = set(state["coverage"])
    by_symbol = {decision.symbol: decision for decision in decisions}
    if (len(by_symbol) != len(decisions) or not by_symbol.keys() <= names
            or any(not TICKER_PATTERN.fullmatch(s) for s in names)
            or any(d.decision_date != day for d in decisions)):
        raise ValueError("session review symbol identity mismatch")
    daily = manifest["shortlist"]
    if type(cap) is not int or not 0 < cap or not isinstance(daily, list) or len(daily) > cap or len(set(daily)) != len(daily):
        raise ValueError("invalid archived session attention list")
    origin = state["origins"]
    admission = state["admission"]
    if any(s not in by_symbol or admission.get(s) != "selected" for s in daily):
        raise ValueError("session review membership is not bound to canonical decisions")

    # Early real SIP replays did not yet archive the trigger lifecycle.
    # Current-market clues still exist in market.json, but their first cutoff
    # cannot be inferred from the cutoff of the published report.
    triggers = (json.loads(_read_bound(snapshot, manifest, "trigger_history.json"))
                if "trigger_history.json" in manifest["files_sha256"] else {})
    tracked = triggers.get("tracked", {})
    leads, quote_map = [], {}
    for observation in market["rows"]:
        symbol = observation["symbol"]
        if not TICKER_PATTERN.fullmatch(symbol) or symbol in quote_map:
            raise ValueError("session review market scope mismatch")
        q = observation.get("current_quote") or {}
        quote_map[symbol] = q
        if (observation["state"] in {"confirmed", "research_lead"}
                and origin.get(symbol) != "official_shortlist"):
            first = tracked.get(symbol, {}).get("first", {})
            leads.append({"symbol": symbol, "state": observation["state"], "direction": observation["direction"],
                          "excess": finite_number(observation.get("excess")), "dollars": finite_number(observation.get("dollars")),
                          "spread": finite_number(observation.get("spread")), "firstCutoff": first.get("cutoff_utc"),
                          "reason": observation.get("reason")})
    leads.sort(key=lambda r: (r["state"] != "confirmed", -abs(r["excess"] or 0), -(r["dollars"] or 0),
                              r["spread"] if r["spread"] is not None else float("inf"), r["symbol"]))
    universe = {}
    for symbol in sorted(names | quote_map.keys()):
        coverage = state["coverage"].get(symbol, "market_only")
        reason = admission.get(symbol)
        item = {"coverage": coverage, "origin": origin.get(symbol), "admission": reason}
        if coverage == "session_quote_unavailable" and symbol not in quote_map:
            # Earlier archives labelled every uncaptured name as missing a
            # quote. The hashed observation rows distinguish the two cases.
            item.update(coverage="not_in_session_scope", archivedCoverage=coverage)
            if reason == coverage:
                item["admission"] = item["coverage"]
        universe[symbol] = item
    artifacts, records = {}, []
    for decision in sorted(decisions, key=lambda d: (d.priority, d.symbol)):
        symbol = decision.symbol
        row = _record(decision, None, admission.get(symbol, "unknown"))
        p = decision.provenance
        identity = p.get("security_id")
        q = quote_map.get(symbol, {})
        row.update(judgment=judgment(decision), securityId=identity if isinstance(identity, str) and SECURITY_ID.fullmatch(identity) else None,
                   quote=finite_number(q.get("price")), quoteAt=q.get("event_at_utc"),
                   financialDigest=p.get("fundamental_effective_sha256"), riskCodes=sorted(
                       {i.code for i in (*decision.quality.risks, *decision.entry.risks)}))
        records.append(row)
        detail = f"detailed/{symbol}.html"
        if detail in manifest["files_sha256"]:
            try:
                artifacts[detail] = _read_bound(snapshot, manifest, detail)
            except (OSError, ValueError):
                # Do not hide usable decisions or install a corrupt detail.
                pass
    readable = None
    if mode == "recorded_capture":
        try:
            readable = read_session_publication_receipt(root, snapshot)["verified_readable_at_utc"]
        except (KeyError, OSError, ValueError, TypeError):
            pass
    policy = sorted({"/".join(str(d.provenance.get(key) or "") for key in
                             ("decision_policy_version", "quality_policy_version", "entry_policy_version"))
                     for d in decisions})
    baseline_day = manifest.get("baseline_trade_date")
    baseline_evidence = manifest.get("baseline_evidence")
    baseline_clock = baseline_evidence.get("clock") if isinstance(baseline_evidence, dict) else None
    universe_mode = manifest.get("universe_mode")
    if baseline_clock == DATASET_CLOCK or universe_mode in FROZEN_DATASET_SCOPES.values():
        baseline_kind = "frozen_daily"
    elif baseline_clock == RECONSTRUCTED_CLOCK or universe_mode == RECONSTRUCTED_SCOPE:
        baseline_kind = "reconstructed_sip"
    elif baseline_day and isinstance(manifest.get("official_comparison_members"), list) and baseline_evidence is None:
        baseline_kind = "published"
    else:
        baseline_kind = "unverified"
    comparisons = {"A": manifest.get("official_comparison_members"), "B": manifest.get("repriced_comparison_members")}
    if baseline_kind != "frozen_daily":
        comparisons["C"] = daily
    return {
        "schemaVersion": 1, "day": day, "digest": digest, "session": option,
        "readable": readable,
        "available": available,
        "observedDelay": manifest.get("observed_delay_seconds"),
        "modeledDelay": manifest.get("clock_delay_seconds"), "regularCloseDay": market.get("regular_close_date"),
        "baselineDay": baseline_day, "baselineKind": baseline_kind, "cap": cap,
        "samplingMode": manifest.get("sampling_mode"), "universeMode": universe_mode,
        "weeklyAvailable": "weekly.html" in manifest["files_sha256"],
        "manifestDigest": digest, "decisionsDigest": hashlib.sha256(decisions_raw).hexdigest(),
        "policy": policy, "calendarVersion": manifest["calendar_version"], "discoveryVersion": manifest["discovery_version"],
        "daily": daily, "leads": leads, "records": records,
        "comparisons": comparisons,
        "universe": universe,
        "detailSymbols": sorted(Path(name).stem for name in artifacts),
    }, artifacts
