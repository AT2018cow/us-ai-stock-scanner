"""Render a provisional intraday report with the daily Top-15 stability policy.

Reads the latest official production snapshot (or ``--snapshot-dir``), replaces
Entry Quality with a provisional estimate built from the current intraday price,
re-applies Action/Priority v2, then selects the daily and weekly lists through
the same canonical selectors used by production (including
``S2_confirm_1_2_safe``).

The output is explicitly provisional and read-only with respect to decision
snapshots: it never writes under ``outputs/decisions/`` and never updates
``latest_production.json``.

Example:
    python scripts/render_intraday_preview.py
    python scripts/render_intraday_preview.py --output-dir outputs/preview_intraday_1105
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from ai_value_scanner.config import load_config  # noqa: E402
from ai_value_scanner.decision.action import (  # noqa: E402
    assign_action_priorities_v2,
    map_action_state_v2,
)
from ai_value_scanner.decision.attention import (  # noqa: E402
    DAILY_ATTENTION_STABILITY_POLICY_VERSION,
)
from ai_value_scanner.intraday_market import (  # noqa: E402
    INTRADAY_DATA_VERSION,
    IntradayBenchmark,
    IntradayObservation,
    IntradayPolicy,
    build_benchmark,
    build_provisional_entry,
    fetch_observations,
)
from ai_value_scanner.decision.integrated import (  # noqa: E402
    select_daily_attention,
    select_weekly_attention,
)
from ai_value_scanner.decision.model import (  # noqa: E402
    ActionState,
    EntryState,
    StockDecision,
    stock_decisions_from_jsonl,
)
from ai_value_scanner.reporting.decision import (  # noqa: E402
    render_action_list,
    render_detailed_report,
)
from ai_value_scanner.reporting.snapshot import (  # noqa: E402
    REPORT_RENDERER_REVISION,
    compute_in_list_streaks,
    load_previous_daily_symbols,
)
from ai_value_scanner.reporting.publication import read_latest_publication  # noqa: E402
from intraday_watch import (  # noqa: E402
    LOOKBACK_DAYS,
    build_alpaca_client,
    snapshot_market_source,
)

DEFAULT_CONFIG = str(REPO_ROOT / "configs" / "config.production.json")
DEFAULT_SNAPSHOT_ROOT = REPO_ROOT / "outputs" / "decisions"
DEFAULT_OUTPUT_ROOT = REPO_ROOT / "outputs"
DETAILED_LINK_RE = re.compile(r"\./detailed_v2/([A-Za-z0-9][A-Za-z0-9.\-]*)\.md")


def display_path(path: Path) -> str:
    """Repository-relative path for manifests; never leak an absolute path."""
    try:
        return str(path.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return os.path.relpath(path.resolve(), REPO_ROOT)
PROVISIONAL_NOTE = (
    "> **PROVISIONAL INTRADAY PREVIEW** — generated {generated} UTC\n"
    "> from `{source}` (baseline: **{baseline}**) with current **IEX intraday** prices.\n"
    "> This is not an official decision snapshot and does not update "
    "`latest_production.json`.\n\n"
)


def resolve_latest_snapshot(snapshot_root: Path) -> Path:
    """Resolve the production snapshot referenced by the latest pointer."""
    publication = read_latest_publication(snapshot_root, "production")
    return snapshot_root / publication["snapshot_dir"]


def candidate_symbols(
    decisions: Sequence[StockDecision],
    incumbents: Iterable[str],
    *,
    top_n: int = 40,
) -> list[str]:
    """Symbols that can plausibly enter or leave the next daily list.

    Incumbents are always included (they need a provisional Entry to decide
    grace vs hard exit). New entrants come from canonical PRIORITY_REVIEW,
    every ENTRY_READY name, and the top ``top_n`` canonical priorities.
    """
    symbols = {str(symbol).strip().upper() for symbol in incumbents if str(symbol).strip()}
    symbols.update(
        decision.symbol
        for decision in decisions
        if decision.action_state is ActionState.PRIORITY_REVIEW
    )
    symbols.update(
        decision.symbol
        for decision in decisions
        if decision.entry.state is EntryState.ENTRY_READY
    )
    symbols.update(
        decision.symbol for decision in sorted(decisions, key=lambda d: d.priority)[:top_n]
    )
    return sorted(symbols)


def build_provisional_decisions(
    decisions: Sequence[StockDecision],
    symbols: Iterable[str],
    observations: Mapping[str, IntradayObservation],
    benchmark: IntradayBenchmark,
    policy: IntradayPolicy,
) -> tuple[dict[str, StockDecision], list[str]]:
    """Overlay Entry for symbols whose IEX observations pass the shared gates."""
    wanted = set(symbols)
    provisional: dict[str, StockDecision] = {}
    skipped: list[str] = []
    for decision in decisions:
        if decision.symbol not in wanted:
            continue
        try:
            entry, reason = build_provisional_entry(observations[decision.symbol], benchmark, policy)
            if entry is None:
                skipped.append(f"{decision.symbol}:{reason}")
                continue
            action, _ = map_action_state_v2(decision.quality, entry)
        except (TypeError, ValueError, OverflowError) as exc:
            skipped.append(f"{decision.symbol}:{type(exc).__name__}")
            continue
        # The provisional observation starts no official Ready spell.
        provisional[decision.symbol] = replace(
            decision, entry=entry, action_state=action,
            review_conditions=(), ready_age=None, swing_review=None, medium_review=None,
            review_trigger=None,
            provenance={**decision.provenance, "market_data_feed": "iex", "market_data_mode": "intraday_preview"},
        )
    return provisional, skipped


def with_provisional_context(
    decisions: Sequence[StockDecision],
    provisional: Mapping[str, StockDecision],
    decision_date: str,
) -> list[StockDecision]:
    """Overlay provisional entries and stamp the provisional decision date.

    The source snapshot's canonical ``action_state`` is yesterday's official
    state for the preview session, so it becomes ``previous_action_state``
    (production derives the same field from the previous snapshot). Without
    this, S2 grace would be denied to names that entered the list on the
    source day, and stale state-change text would leak into the preview.
    """
    overlayed: list[StockDecision] = []
    for decision in decisions:
        current = provisional.get(decision.symbol)
        if current is None:
            overlayed.append(replace(decision, decision_date=decision_date, swing_review=None, medium_review=None))
            continue
        overlayed.append(
            replace(
                current,
                decision_date=decision_date,
                previous_action_state=decision.action_state,
                state_change_reason=None,
            )
        )
    return overlayed


def previous_daily_symbols(
    snapshot_root: Path,
    decision_date: str,
    strategy_style: str,
    fallback: Iterable[str],
) -> tuple[str, ...]:
    """Prior same-style list, falling back to the source snapshot's own list."""
    prior = load_previous_daily_symbols(
        snapshot_root, decision_date, strategy_style=strategy_style
    )
    if prior is None:
        return tuple(str(symbol) for symbol in fallback)
    return prior


def render_preview(
    *,
    snapshot_dir: Path,
    output_dir: Path,
    config_path: str = DEFAULT_CONFIG,
    snapshot_root: Path = DEFAULT_SNAPSHOT_ROOT,
    client: Any | None = None,
    cap: int = 15,
    top_candidates: int = 40,
    policy: IntradayPolicy = IntradayPolicy(),
) -> dict[str, Any]:
    """Build and write the provisional intraday report; return its metadata."""
    if any(output_dir.resolve().is_relative_to(path.resolve()) for path in (snapshot_root, snapshot_dir)):
        raise ValueError("preview output must be outside official snapshot directories")
    manifest = json.loads((snapshot_dir / "run_manifest.json").read_text(encoding="utf-8"))
    decisions = stock_decisions_from_jsonl(
        (snapshot_dir / "decisions.jsonl").read_text(encoding="utf-8")
    )
    baseline_source = snapshot_market_source(
        [{"provenance": dict(decision.provenance)} for decision in decisions]
    )
    incumbents = tuple(str(s) for s in (manifest.get("daily_symbols") or []))
    symbols = candidate_symbols(decisions, incumbents, top_n=top_candidates)

    config = load_config(config_path)
    if client is None:
        client = build_alpaca_client(config)
    observations = fetch_observations(
        client, [*symbols, "QQQ"], config.chunk_size, LOOKBACK_DAYS, policy
    )
    benchmark = build_benchmark(observations["QQQ"], config.benchmark_trend_filter_sma_days)
    qqq = benchmark.observation.quote
    if benchmark.observation.issue or qqq is None:
        raise RuntimeError(f"QQQ unavailable for preview: {benchmark.observation.issue}")
    decision_date = qqq.session.isoformat()

    provisional, skipped = build_provisional_decisions(decisions, symbols, observations, benchmark, policy)
    if not provisional:
        raise RuntimeError(f"no provisional entries were built: {', '.join(skipped[:10])}")
    ranked = assign_action_priorities_v2(
        with_provisional_context(decisions, provisional, decision_date)
    )
    prior = previous_daily_symbols(
        snapshot_root, decision_date, snapshot_dir.name, incumbents
    )
    daily = select_daily_attention(
        ranked, cap=cap, previous_daily_symbols=prior
    )
    weekly = select_weekly_attention(ranked, cap=cap)
    streaks = compute_in_list_streaks(
        snapshot_root,
        decision_date,
        snapshot_dir.name,
        [decision.symbol for decision in daily],
    )

    generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    source = f"{snapshot_dir.parent.name}/{snapshot_dir.name}"
    output_dir.mkdir(parents=True, exist_ok=True)
    note = PROVISIONAL_NOTE.format(
        generated=generated, source=source, baseline=baseline_source
    )
    note += (
        f"> {len(provisional)} candidates updated from IEX. "
        f"{len(skipped)} unavailable candidates retain their frozen values. "
        "See the preview manifest for quote evidence and reasons.\n\n"
    )

    action_body = render_action_list(
        daily,
        title="Daily Action List — PROVISIONAL INTRADAY",
        cadence="daily",
        layout_version="v2",
        all_decisions=ranked,
        detailed_subdir="detailed_v2",
        streaks_by_symbol=streaks,
    )
    (output_dir / "action_list_v2.md").write_text(
        note + action_body, encoding="utf-8"
    )

    weekly_body = render_action_list(
        weekly,
        title="Weekly Review — PROVISIONAL INTRADAY",
        cadence="weekly",
        layout_version="v2",
        all_decisions=ranked,
        detailed_subdir="detailed_v2",
        streaks_by_symbol=streaks,
    )
    (output_dir / "weekly_review_v2.md").write_text(
        note + weekly_body, encoding="utf-8"
    )

    by_symbol = {decision.symbol: decision for decision in ranked}
    linked = set(DETAILED_LINK_RE.findall(action_body)) | set(
        DETAILED_LINK_RE.findall(weekly_body)
    )
    detailed_dir = output_dir / "detailed_v2"
    detailed_dir.mkdir(parents=True, exist_ok=True)
    for symbol in sorted(linked):
        decision = by_symbol.get(symbol)
        if decision is None:
            continue
        (detailed_dir / f"{symbol}.md").write_text(
            ("> **Provisional IEX preview.** Entry uses an intraday observation.\n\n"
             if symbol in provisional
             else "> **Archived baseline.** Entry retains the source snapshot evidence.\n\n")
            + render_detailed_report(
                decision,
                layout_version="v2",
                back_link="../action_list_v2.md",
            ),
            encoding="utf-8",
        )

    metadata = {
        "preview_kind": "provisional_intraday",
        "source_snapshot": source,
        "output_dir": display_path(output_dir),
        "decision_date": decision_date,
        "generated_at_utc": generated,
        "provisional_market_data_feed": "iex",
        "baseline_market_data_source": baseline_source,
        "intraday_data_version": INTRADAY_DATA_VERSION,
        "max_quote_age_sec": policy.max_age_seconds,
        "max_quote_skew_sec": policy.max_skew_seconds,
        "updated_count": len(provisional),
        "quotes": {
            symbol: {
                "price": obs.quote.price if obs.quote else None,
                "session": obs.quote.session.isoformat() if obs.quote else None,
                "source": obs.quote.source if obs.quote else None,
                "timestamp": obs.quote.timestamp.isoformat() if obs.quote and obs.quote.timestamp else None,
                "received_at": obs.quote.received_at.isoformat() if obs.quote else None,
                "asof": obs.asof.isoformat(),
                "price_basis": obs.quote.price_basis if obs.quote else None,
                "status": obs.issue or "fresh",
            }
            for symbol, obs in observations.items()
        },
        "stability_policy_version": DAILY_ATTENTION_STABILITY_POLICY_VERSION,
        "report_renderer_revision": REPORT_RENDERER_REVISION,
        "candidate_count": len(symbols),
        "ranked_count": len(ranked),
        "daily_symbols": [decision.symbol for decision in daily],
        "weekly_symbols": [decision.symbol for decision in weekly],
        "previous_daily_symbols": list(prior),
        "skipped": skipped,
        "is_official": False,
    }
    (output_dir / "preview_manifest.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return metadata


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Render a provisional intraday report from the latest production "
            "snapshot, using current prices and the S2 Top-15 stability policy."
        )
    )
    parser.add_argument(
        "--snapshot-dir",
        default=None,
        help="Frozen snapshot directory; defaults to latest_production.json.",
    )
    parser.add_argument("--session-snapshot", type=Path, help="Read a validated session research report")
    parser.add_argument(
        "--snapshot-root",
        default=str(DEFAULT_SNAPSHOT_ROOT),
        help="Root containing dated production snapshots.",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Preview output directory; defaults to outputs/preview_intraday_<date>.",
    )
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--cap", type=int, default=15)
    parser.add_argument(
        "--top-candidates",
        type=int,
        default=40,
        help="Also fetch the top N canonical priorities as possible entrants.",
    )
    defaults = IntradayPolicy()
    parser.add_argument("--max-quote-age-sec", type=int, default=defaults.max_age_seconds)
    parser.add_argument("--max-quote-skew-sec", type=int, default=defaults.max_skew_seconds)
    args = parser.parse_args(argv)
    if args.max_quote_age_sec <= 0 or args.max_quote_skew_sec <= 0:
        parser.error("quote limits must be positive")
    if args.session_snapshot and args.snapshot_dir:
        parser.error("select one snapshot source")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.session_snapshot:
        from ai_value_scanner.reporting.session import read_session_report
        result = read_session_report(args.session_snapshot)
        if args.output_dir:
            output = Path(args.output_dir)
            output.mkdir(parents=True, exist_ok=True)
            with (output / "daily.html").open("xb") as file:
                file.write(result)
            print(output / "daily.html")
        else:
            print(args.session_snapshot / "daily.html")
        return 0
    load_dotenv(REPO_ROOT / ".env")
    snapshot_root = Path(args.snapshot_root)
    snapshot_dir = (
        Path(args.snapshot_dir)
        if args.snapshot_dir
        else resolve_latest_snapshot(snapshot_root)
    )
    default_output = args.output_dir is None
    pending_dir = DEFAULT_OUTPUT_ROOT / "preview_intraday_pending"
    if default_output and pending_dir.exists():
        shutil.rmtree(pending_dir)
    metadata = render_preview(
        snapshot_dir=snapshot_dir,
        output_dir=pending_dir if default_output else Path(args.output_dir),
        config_path=args.config,
        snapshot_root=snapshot_root,
        cap=args.cap,
        top_candidates=args.top_candidates,
        policy=IntradayPolicy(args.max_quote_age_sec, args.max_quote_skew_sec),
    )
    # Rename the default pending directory once the session date is known.
    if default_output:
        final_dir = DEFAULT_OUTPUT_ROOT / f"preview_intraday_{metadata['decision_date']}"
        if pending_dir != final_dir and pending_dir.is_dir():
            if final_dir.exists():
                shutil.rmtree(final_dir)
            pending_dir.rename(final_dir)
        metadata["output_dir"] = display_path(final_dir)
        (final_dir / "preview_manifest.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(f"wrote {metadata['output_dir']}")
    print(
        f"source={metadata['source_snapshot']} date={metadata['decision_date']} "
        f"daily={len(metadata['daily_symbols'])} "
        f"policy={metadata['stability_policy_version']}"
    )
    print("daily:", ", ".join(metadata["daily_symbols"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
