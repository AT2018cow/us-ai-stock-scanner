"""Human-readable conclusions for the list and the offline research workspace."""
from __future__ import annotations

import re
from dataclasses import replace

from ai_value_scanner.decision.model import ActionState, EntryState, StockDecision
from ai_value_scanner.decision.research_workflow import entry_explanation
from ai_value_scanner.decision.review import issuer_cik

from .revisions import ISSUER_ACTION_RENDERER_REVISIONS

ACTION_LABELS = {
    "PRIORITY_REVIEW": "优先复核", "WATCH_PULLBACK": "等待回调", "WATCH_BREAKOUT": "等待确认",
    "HOLD_MONITOR": "继续观察", "AVOID": "降低关注",
}


def report_decision(d: StockDecision, renderer_revision: str | None) -> StockDecision:
    """Use archived issuer evidence for the current renderer's history fields."""
    if renderer_revision in ISSUER_ACTION_RENDERER_REVISIONS and d.previous_action_state is not None:
        cik = issuer_cik(d.provenance.get("cik"))
        if cik is None or cik != d.provenance.get("previous_action_cik"):
            return replace(d, previous_action_state=None, state_change_reason=None)
    return d


def judgment(d: StockDecision, *, prior_action: ActionState | None = None) -> str:
    state = ACTION_LABELS[d.action_state.value]
    if prior_action is not None and prior_action != d.action_state:
        state = ACTION_LABELS[prior_action.value] + " → " + state
    blockers, legs = entry_explanation(d)
    clues = []
    price_label = "时段中间价" if d.provenance.get("market_data_mode") == "session_research" else "收盘价"
    for g in blockers:
        observed = g["observed"]
        if g["key"] == "sma50_band" and isinstance(observed, (float, int)):
            band = re.fullmatch(r"([\d.]+)x-([\d.]+)x", g["target"])
            if band:
                low, high = (float(v) for v in band.groups())
                clues.append(f"{price_label}偏离 50 日均线 {observed - 1:+.3%}，就绪区间 {low - 1:+.1%} 至 {high - 1:+.1%}")
                continue
        if g["key"] == "market_regime" and legs:
            for leg in legs:
                if leg["status"] != "PASS":
                    label = "相对 QQQ 的 60 日收益差" if leg["metric"] == "relative_strength_60d_qqq" else "20 日收益"
                    value = "待核验" if leg["observed"] is None else f"{leg['observed']:+.3%}"
                    if leg["status"] == "UNKNOWN" and leg["observed"] is not None:
                        value += "（归档精度不足以判断）"
                    clues.append(f"防御行情下{label} {value}，要求 {leg['target']}")
            continue
        value = "数据待核验" if observed is None else str(observed)
        clues.append(f"{g['label']} {value}（要求 {g['target']}）")
    if not clues:
        if d.action_state is ActionState.PRIORITY_REVIEW and d.entry.state is EntryState.ENTRY_READY:
            clues.append(f"公司质量 {d.quality.grade.value}，入场条件已确认")
        else:
            clues.append(f"公司质量 {d.quality.grade.value}，入场状态 {d.entry.state.value}")
    return state + " · " + "，".join(clues[:2])
