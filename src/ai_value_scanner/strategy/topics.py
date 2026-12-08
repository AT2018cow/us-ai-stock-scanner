"""Shared membership operations for the legacy thematic research lists."""

import numpy as np
import pandas as pd

from .research import apply_low_value_research_gate, apply_research_assessment
from .scoring import score_and_rank
from .selection import apply_group_caps, dedupe_symbol_by_best_channel, drop_symbols

TOPIC_ORDER = ("low_value", "industry_trend", "momentum")


def resolve_topic_top_n(value, fallback=10) -> int:
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return max(1, int(fallback))


def rank_topic_channel(frame, weights, config, *, topic, channel, limit):
    """Rank one already-prefiltered channel without changing the input frame."""
    if topic not in TOPIC_ORDER:
        raise ValueError("unknown thematic list")
    picked = score_and_rank(
        frame, weights, config.score_winsor_lower_q, config.score_winsor_upper_q,
        config.score_penalty_overvaluation, config.score_penalty_deterioration, config.pe_cash_backing_haircut,
    )
    before = after = None
    if topic == "low_value":
        picked = apply_research_assessment(picked, topic)
        before = len(picked)
        picked = apply_low_value_research_gate(picked, config)
        after = len(picked)
    picked = apply_group_caps(picked, config.max_per_sector_per_list, config.max_per_watchlist_etf_source_per_list)
    picked = picked.head(limit).copy()
    picked["channel"] = channel
    return picked, before, after


def merge_topic_channels(frames, columns, config, *, previous_symbols=()):
    nonempty = [frame for frame in frames if not frame.empty]
    out = (pd.concat(nonempty, ignore_index=True) if nonempty
           else pd.DataFrame(columns=list(columns) + ["channel", "composite_score"]))
    removed = cross_removed = 0
    if config.enforce_unique_symbol_per_list:
        out, removed = dedupe_symbol_by_best_channel(out)
    if config.enforce_unique_symbol_across_lists and previous_symbols:
        out, cross_removed = drop_symbols(out, set(previous_symbols))
    return out, removed, cross_removed


def rank_research_pool(frame, config, channel_profiles):
    """This broader watchlist is independent of the three trend-gated themes."""
    out = frame.copy()
    if "channel" not in out.columns:
        out["channel"] = ""
    if out.empty:
        return out

    def research_channel(row):
        bucket = str(row.get("watchlist_bucket", "") or "")
        return next((channel for channel in channel_profiles if channel in bucket), str(row.get("channel", "") or ""))

    out["channel"] = out.apply(research_channel, axis=1)
    out["triage_label"] = "research_pool"
    out = apply_research_assessment(out, "research_pool")
    out["composite_score"] = pd.to_numeric(out["research_score"], errors="coerce")
    out = out[(pd.to_numeric(out["research_score"], errors="coerce").fillna(-np.inf) >= config.research_pool_min_score)
              & (out["research_priority"].astype(str) != "avoid_for_now")].copy()
    out = apply_group_caps(out, config.max_per_sector_per_list, config.max_per_watchlist_etf_source_per_list)
    order = {"research_now": 0, "watch_for_pullback": 1, "left_side_watch": 2, "theme_only": 3, "avoid_for_now": 4}
    out["_research_priority_rank"] = out["research_priority"].map(order).fillna(9).astype(int)
    return out.sort_values(["_research_priority_rank", "research_score", "ai_link_score"],
                           ascending=[True, False, False]).head(max(1, int(config.research_pool_top_n))).drop(
                               columns=["_research_priority_rank"], errors="ignore")
