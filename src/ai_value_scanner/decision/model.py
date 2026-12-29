from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
import json
from typing import Any, Iterable, Literal, Mapping


DECISION_SCHEMA_VERSION = "1"
EvidencePolarity = Literal["positive", "negative", "neutral", "missing"]


class QualityGrade(str, Enum):
    A = "A"
    B = "B"
    C = "C"
    UNRATED = "UNRATED"


class EntryState(str, Enum):
    ENTRY_READY = "ENTRY_READY"
    WATCH_PULLBACK = "WATCH_PULLBACK"
    WATCH_BREAKOUT = "WATCH_BREAKOUT"
    TREND_DAMAGED = "TREND_DAMAGED"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


class ActionState(str, Enum):
    PRIORITY_REVIEW = "PRIORITY_REVIEW"
    WATCH_PULLBACK = "WATCH_PULLBACK"
    WATCH_BREAKOUT = "WATCH_BREAKOUT"
    HOLD_MONITOR = "HOLD_MONITOR"
    AVOID = "AVOID"


@dataclass(frozen=True)
class EvidenceItem:
    code: str
    label: str
    polarity: EvidencePolarity
    metric: str | None
    value: float | str | None
    threshold: float | str | None
    message: str

    def __post_init__(self) -> None:
        if self.polarity not in {"positive", "negative", "neutral", "missing"}:
            raise ValueError(f"unsupported evidence polarity: {self.polarity!r}")


@dataclass(frozen=True)
class QualityDecision:
    grade: QualityGrade
    score: float | None
    confidence: float
    component_scores: dict[str, float | None]
    positives: tuple[EvidenceItem, ...]
    risks: tuple[EvidenceItem, ...]
    missing: tuple[EvidenceItem, ...]
    data_asof: str | None


@dataclass(frozen=True)
class EntryGateResult:
    """Canonical readiness-gate outcome produced by the entry decision layer.

    R06: the decision layer owns threshold evaluation; renderers only format
    these results. ``status`` is one of PASS / BLOCK / WARN / UNKNOWN /
    NOT_APPLICABLE, and ``blocking`` marks whether the outcome blocks the
    ENTRY_READY state (WARN and NOT_APPLICABLE never do).
    """

    gate_key: str
    gate_label: str
    status: str
    blocking: bool
    metric: str | None
    observed: float | str | None
    target: str
    reason: str
    policy_version: str
    components: tuple[EntryGateResult, ...] = ()
    raw_observed: float | None = None

    def __post_init__(self) -> None:
        if self.status not in {
            "PASS",
            "BLOCK",
            "WARN",
            "UNKNOWN",
            "NOT_APPLICABLE",
        }:
            raise ValueError(f"unsupported gate status: {self.status!r}")


@dataclass(frozen=True)
class EntryDecision:
    state: EntryState
    score: float | None
    confidence: float
    positives: tuple[EvidenceItem, ...]
    risks: tuple[EvidenceItem, ...]
    market_asof: str | None
    gate_results: tuple[EntryGateResult, ...] = ()


@dataclass(frozen=True)
class ReviewCondition:
    route: str
    direction: str
    metric: str
    label: str
    observed: float | str | None
    comparison: str | None
    target: str
    margin: float | None
    status: str
    data_asof: str | None
    reason: str
    blocking: bool = False

    def __post_init__(self) -> None:
        if self.direction not in {"qualify", "maintain", "invalidate"}:
            raise ValueError(f"unsupported review direction: {self.direction!r}")
        if self.status not in {"PASS", "BLOCK", "WARN", "UNKNOWN", "NOT_APPLICABLE"}:
            raise ValueError(f"unsupported review status: {self.status!r}")


@dataclass(frozen=True)
class ReadyAge:
    sessions: int
    observed_since: str | None
    first_ready_session: str | None
    reason: str

    def __post_init__(self) -> None:
        if type(self.sessions) is not int or self.sessions < 0:
            raise ValueError("Ready age must be a nonnegative session count")
        if bool(self.sessions) != bool(self.observed_since) or (
            self.first_ready_session is not None and self.first_ready_session != self.observed_since
        ):
            raise ValueError("Ready age has inconsistent observation dates")
        if (self.first_ready_session is not None) != (self.reason == "observed_transition"):
            raise ValueError("an exact Ready age requires an observed transition")


@dataclass(frozen=True)
class StockDecision:
    schema_version: str
    symbol: str
    company_name: str | None
    decision_date: str
    generated_at_utc: str
    quality: QualityDecision
    entry: EntryDecision
    action_state: ActionState
    priority: int
    rationale: tuple[EvidenceItem, ...]
    review_trigger: str | None
    source_lists: tuple[str, ...]
    provenance: dict[str, str | int | float | bool | None]
    previous_action_state: ActionState | None = None
    state_change_reason: str | None = None
    review_conditions: tuple[ReviewCondition, ...] = ()
    ready_age: ReadyAge | None = None
    swing_review: dict[str, Any] | None = None
    medium_review: dict[str, Any] | None = None
    financial_review: dict[str, Any] | None = None


def _evidence_to_dict(item: EvidenceItem) -> dict[str, Any]:
    return {
        "code": item.code,
        "label": item.label,
        "polarity": item.polarity,
        "metric": item.metric,
        "value": item.value,
        "threshold": item.threshold,
        "message": item.message,
    }


def _gate_result_to_dict(item: EntryGateResult) -> dict[str, Any]:
    return {
        "gate_key": item.gate_key,
        "gate_label": item.gate_label,
        "status": item.status,
        "blocking": item.blocking,
        "metric": item.metric,
        "observed": item.observed,
        **({"raw_observed": item.raw_observed} if item.raw_observed is not None else {}),
        "target": item.target,
        "reason": item.reason,
        "policy_version": item.policy_version,
        **({"components": [_gate_result_to_dict(leg) for leg in item.components]} if item.components else {}),
    }


def _gate_result_from_dict(payload: Mapping[str, Any]) -> EntryGateResult:
    return EntryGateResult(
        gate_key=str(payload["gate_key"]),
        gate_label=str(payload["gate_label"]),
        status=str(payload["status"]),
        blocking=bool(payload.get("blocking", False)),
        metric=None if payload.get("metric") is None else str(payload["metric"]),
        observed=payload.get("observed"),
        raw_observed=payload.get("raw_observed"),
        target=str(payload.get("target") or ""),
        reason=str(payload.get("reason") or ""),
        policy_version=str(payload.get("policy_version") or ""),
        components=tuple(_gate_result_from_dict(leg) for leg in payload.get("components", ())),
    )


def _evidence_from_dict(payload: Mapping[str, Any]) -> EvidenceItem:
    return EvidenceItem(
        code=str(payload["code"]),
        label=str(payload["label"]),
        polarity=payload["polarity"],
        metric=None if payload.get("metric") is None else str(payload["metric"]),
        value=payload.get("value"),
        threshold=payload.get("threshold"),
        message=str(payload["message"]),
    )


def stock_decision_to_dict(decision: StockDecision) -> dict[str, Any]:
    entry_payload: dict[str, Any] = {
        "state": decision.entry.state.value,
        "score": decision.entry.score,
        "confidence": decision.entry.confidence,
        "positives": [_evidence_to_dict(item) for item in decision.entry.positives],
        "risks": [_evidence_to_dict(item) for item in decision.entry.risks],
        "market_asof": decision.entry.market_asof,
    }
    if decision.entry.gate_results:
        entry_payload["gate_results"] = [
            _gate_result_to_dict(item) for item in decision.entry.gate_results
        ]
    return {
        "schema_version": decision.schema_version,
        "symbol": decision.symbol,
        "company_name": decision.company_name,
        "decision_date": decision.decision_date,
        "generated_at_utc": decision.generated_at_utc,
        "quality": {
            "grade": decision.quality.grade.value,
            "score": decision.quality.score,
            "confidence": decision.quality.confidence,
            "component_scores": dict(decision.quality.component_scores),
            "positives": [_evidence_to_dict(item) for item in decision.quality.positives],
            "risks": [_evidence_to_dict(item) for item in decision.quality.risks],
            "missing": [_evidence_to_dict(item) for item in decision.quality.missing],
            "data_asof": decision.quality.data_asof,
        },
        "entry": entry_payload,
        "action_state": decision.action_state.value,
        "priority": decision.priority,
        "rationale": [_evidence_to_dict(item) for item in decision.rationale],
        "review_trigger": decision.review_trigger,
        "source_lists": list(decision.source_lists),
        "provenance": dict(decision.provenance),
        "previous_action_state": (
            None
            if decision.previous_action_state is None
            else decision.previous_action_state.value
        ),
        "state_change_reason": decision.state_change_reason,
        **(
            {"review_conditions": [asdict(condition) for condition in decision.review_conditions]}
            if decision.review_conditions else {}
        ),
        **({"ready_age": asdict(decision.ready_age)} if decision.ready_age is not None else {}),
        **({"swing_review": decision.swing_review} if decision.swing_review is not None else {}),
        **({"medium_review": decision.medium_review} if decision.medium_review is not None else {}),
        **({"financial_review": decision.financial_review} if decision.financial_review is not None else {}),
    }


def stock_decision_from_dict(payload: Mapping[str, Any], *, session_completed_day: str | None = None) -> StockDecision:
    schema_version = str(payload["schema_version"])
    if schema_version != DECISION_SCHEMA_VERSION:
        raise ValueError(
            f"unsupported StockDecision schema_version={schema_version!r}; "
            f"expected {DECISION_SCHEMA_VERSION!r}"
        )

    quality_payload = payload["quality"]
    entry_payload = payload["entry"]
    if not isinstance(quality_payload, Mapping):
        raise TypeError("quality must be an object")
    if not isinstance(entry_payload, Mapping):
        raise TypeError("entry must be an object")

    previous_action = payload.get("previous_action_state")
    swing_review = payload.get("swing_review")
    review_day = str(payload["decision_date"])
    if session_completed_day is not None:
        # Only the caller with verified session market/availability evidence
        # supplies this anchor. Default readers still enforce the formal day.
        provenance = payload.get("provenance")
        if (not isinstance(provenance, Mapping) or provenance.get("market_data_mode") != "session_research"
                or provenance.get("regular_history_through") != session_completed_day or session_completed_day > review_day):
            raise ValueError("session decision does not match its completed regular-session anchor")
        review_day = session_completed_day
    if swing_review is not None:
        from ai_value_scanner.swing.setups import validate_close_context

        validate_close_context(swing_review, review_day)
    medium_review = payload.get("medium_review")
    if medium_review is not None:
        from .medium_term import validate_medium_review

        validate_medium_review(medium_review, review_day)
    return StockDecision(
        schema_version=schema_version,
        symbol=str(payload["symbol"]),
        company_name=(
            None if payload.get("company_name") is None else str(payload["company_name"])
        ),
        decision_date=str(payload["decision_date"]),
        generated_at_utc=str(payload["generated_at_utc"]),
        quality=QualityDecision(
            grade=QualityGrade(quality_payload["grade"]),
            score=quality_payload.get("score"),
            confidence=float(quality_payload["confidence"]),
            component_scores=dict(quality_payload.get("component_scores", {})),
            positives=tuple(
                _evidence_from_dict(item)
                for item in quality_payload.get("positives", [])
            ),
            risks=tuple(
                _evidence_from_dict(item) for item in quality_payload.get("risks", [])
            ),
            missing=tuple(
                _evidence_from_dict(item) for item in quality_payload.get("missing", [])
            ),
            data_asof=(
                None
                if quality_payload.get("data_asof") is None
                else str(quality_payload["data_asof"])
            ),
        ),
        entry=EntryDecision(
            state=EntryState(entry_payload["state"]),
            score=entry_payload.get("score"),
            confidence=float(entry_payload["confidence"]),
            positives=tuple(
                _evidence_from_dict(item) for item in entry_payload.get("positives", [])
            ),
            risks=tuple(
                _evidence_from_dict(item) for item in entry_payload.get("risks", [])
            ),
            market_asof=(
                None
                if entry_payload.get("market_asof") is None
                else str(entry_payload["market_asof"])
            ),
            gate_results=tuple(
                _gate_result_from_dict(item)
                for item in entry_payload.get("gate_results", [])
            ),
        ),
        action_state=ActionState(payload["action_state"]),
        priority=int(payload["priority"]),
        rationale=tuple(
            _evidence_from_dict(item) for item in payload.get("rationale", [])
        ),
        review_trigger=(
            None
            if payload.get("review_trigger") is None
            else str(payload["review_trigger"])
        ),
        source_lists=tuple(str(item) for item in payload.get("source_lists", [])),
        provenance=dict(payload.get("provenance", {})),
        previous_action_state=(
            None if previous_action is None else ActionState(previous_action)
        ),
        state_change_reason=(
            None
            if payload.get("state_change_reason") is None
            else str(payload["state_change_reason"])
        ),
        review_conditions=tuple(ReviewCondition(**item) for item in payload.get("review_conditions", [])),
        ready_age=ReadyAge(**payload["ready_age"]) if payload.get("ready_age") is not None else None,
        swing_review=swing_review,
        medium_review=medium_review,
        financial_review=payload.get("financial_review"),
    )


def stock_decision_to_json(decision: StockDecision, *, indent: int | None = None) -> str:
    return json.dumps(
        stock_decision_to_dict(decision),
        ensure_ascii=False,
        indent=indent,
        sort_keys=True,
        separators=None if indent is not None else (",", ":"),
    )


def stock_decision_from_json(payload: str, *, session_completed_day: str | None = None) -> StockDecision:
    decoded = json.loads(payload)
    if not isinstance(decoded, Mapping):
        raise TypeError("StockDecision JSON must decode to an object")
    return stock_decision_from_dict(decoded, session_completed_day=session_completed_day)


def stock_decisions_to_jsonl(decisions: Iterable[StockDecision]) -> str:
    lines = [stock_decision_to_json(decision) for decision in decisions]
    return "\n".join(lines) + ("\n" if lines else "")


def stock_decisions_from_jsonl(payload: str, *, session_completed_day: str | None = None) -> tuple[StockDecision, ...]:
    decisions: list[StockDecision] = []
    for line_number, raw_line in enumerate(payload.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            decisions.append(stock_decision_from_json(line, session_completed_day=session_completed_day))
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid StockDecision JSONL line {line_number}: {exc}") from exc
    return tuple(decisions)
