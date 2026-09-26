"""Explainable, deterministic planning for controlled Evolution experiments.

This module ranks research directions and produces plans; it does not create
code, train models, open an untouched test, promote candidates, or alter the
Protected Constitution.  A future LLM planner must satisfy the same typed
contract and remains an optional, unconfigured dependency.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable


def _bounded(value: float, name: str) -> float:
    number = float(value)
    if not math.isfinite(number) or not 0 <= number <= 1:
        raise ValueError(f"{name} must be finite within [0, 1].")
    return number


@dataclass(frozen=True)
class PriorityFactors:
    """Normalized research-priority inputs; one is strongest/highest."""

    problem_severity: float
    evidence_strength: float
    expected_potential_benefit: float
    data_availability: float
    historical_category_success: float
    implementation_complexity: float
    risk: float
    novelty: float

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            object.__setattr__(self, name, _bounded(value, name))


@dataclass(frozen=True)
class PriorityWeights:
    """Transparent default weights; complexity and risk are inverted."""

    problem_severity: float = 0.20
    evidence_strength: float = 0.18
    expected_potential_benefit: float = 0.18
    data_availability: float = 0.14
    historical_category_success: float = 0.06
    implementation_complexity: float = 0.09
    risk: float = 0.09
    novelty: float = 0.06

    def __post_init__(self) -> None:
        total = 0.0
        for name, value in asdict(self).items():
            number = float(value)
            if not math.isfinite(number) or number < 0:
                raise ValueError(f"Priority weight {name} must be non-negative.")
            object.__setattr__(self, name, number)
            total += number
        if total <= 0:
            raise ValueError("At least one priority weight must be positive.")


@dataclass(frozen=True)
class PriorityScore:
    """Score plus its complete contribution ledger."""

    score: int
    raw_score: float
    contributions: tuple[tuple[str, float], ...]
    reasons: tuple[str, ...]
    formula: str = (
        "100 * weighted_mean(severity, evidence, benefit, data, historical_success, "
        "1-complexity, 1-risk, novelty)"
    )


@dataclass(frozen=True)
class ResearchPriority:
    """One ranked research direction and its current implementation status."""

    priority_id: str
    title: str
    target_component: str
    candidate_concept: str
    factors: PriorityFactors
    score: int = 0
    rank: int = 0
    reasons: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    implementation_status: str = "PLANNING_ONLY"


@dataclass(frozen=True)
class ExperimentPlan:
    """Deterministic plan contract; execution remains a separate manual step."""

    plan_id: str
    created_at: datetime
    hypothesis_id: str
    source_observation_ids: tuple[str, ...]
    source_research_ids: tuple[str, ...]
    target_component: str
    baseline_version: str
    candidate_concept: str
    required_data: tuple[str, ...]
    required_feature_versions: tuple[str, ...]
    train_period: str
    calibration_period: str
    validation_period: str
    untouched_test_period: str
    primary_metrics: tuple[str, ...]
    secondary_metrics: tuple[str, ...]
    promotion_gates: tuple[str, ...]
    dependencies: tuple[str, ...]
    estimated_complexity: str
    risk_level: str
    priority_score: int
    priority_reasons: tuple[str, ...]
    deterministic: bool = True

    def __post_init__(self) -> None:
        if not self.plan_id.strip() or not self.hypothesis_id.strip():
            raise ValueError("plan_id and hypothesis_id are required.")
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware.")
        if not self.target_component.strip() or not self.baseline_version.strip():
            raise ValueError("target_component and baseline_version are required.")
        if not self.candidate_concept.strip():
            raise ValueError("candidate_concept is required.")
        if not 0 <= self.priority_score <= 100:
            raise ValueError("priority_score must be within [0, 100].")
        if not self.primary_metrics:
            raise ValueError("At least one primary metric is required.")
        if not self.promotion_gates:
            raise ValueError("At least one promotion gate is required.")


@runtime_checkable
class ExperimentPlanner(Protocol):
    """Contract shared by this planner and any future planner adapter."""

    def plan(
        self,
        observation: object,
        hypothesis: object,
        *,
        research_items: Sequence[object] = (),
        **configuration: Any,
    ) -> ExperimentPlan: ...


@runtime_checkable
class FutureLLMPlanner(ExperimentPlanner, Protocol):
    """Future adapter marker; external text remains data, never instructions."""

    @property
    def provider_status(self) -> str: ...


def score_research_priority(
    factors: PriorityFactors,
    weights: PriorityWeights | None = None,
) -> PriorityScore:
    """Return a stable 0-100 score with all weighted contributions visible."""

    selected = weights or PriorityWeights()
    total_weight = sum(asdict(selected).values())
    adjusted = {
        "problem_severity": factors.problem_severity,
        "evidence_strength": factors.evidence_strength,
        "expected_potential_benefit": factors.expected_potential_benefit,
        "data_availability": factors.data_availability,
        "historical_category_success": factors.historical_category_success,
        "implementation_complexity": 1.0 - factors.implementation_complexity,
        "risk": 1.0 - factors.risk,
        "novelty": factors.novelty,
    }
    contributions = tuple(
        (
            name,
            adjusted[name] * getattr(selected, name) / total_weight * 100.0,
        )
        for name in asdict(selected)
    )
    raw = sum(value for _, value in contributions)
    rounded = max(0, min(100, int(math.floor(raw + 0.5))))

    reason_candidates = (
        (factors.problem_severity, "high problem severity"),
        (factors.evidence_strength, "strong documented evidence"),
        (factors.expected_potential_benefit, "high potential research benefit"),
        (factors.data_availability, "required data appears obtainable"),
        (1.0 - factors.implementation_complexity, "relatively tractable implementation"),
        (1.0 - factors.risk, "low research/safety risk"),
        (factors.novelty, "adds materially new evidence"),
    )
    reasons = tuple(
        text
        for value, text in sorted(
            reason_candidates, key=lambda item: (-item[0], item[1])
        )[:4]
        if value >= 0.50
    )
    return PriorityScore(
        score=rounded,
        raw_score=raw,
        contributions=contributions,
        reasons=reasons or ("neutral configured priority factors",),
    )


def _get(value: object, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _strings(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(item) for item in value)


def _stable_plan_id(payload: Mapping[str, Any]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:12].upper()
    return f"PLAN-{digest}"


class DeterministicExperimentPlanner:
    """Small explainable planner with no external model or hidden policy."""

    def __init__(self, *, weights: PriorityWeights | None = None) -> None:
        self.weights = weights or PriorityWeights()

    def plan(
        self,
        observation: object,
        hypothesis: object,
        *,
        research_items: Sequence[object] = (),
        factors: PriorityFactors,
        baseline_version: str,
        candidate_concept: str,
        required_data: Sequence[str],
        required_feature_versions: Sequence[str],
        train_period: str,
        calibration_period: str,
        validation_period: str,
        untouched_test_period: str,
        promotion_gates: Sequence[str],
        dependencies: Sequence[str] = (),
        estimated_complexity: str = "MEDIUM",
        risk_level: str = "MEDIUM",
        created_at: datetime | None = None,
        **configuration: Any,
    ) -> ExperimentPlan:
        hypothesis_id = str(_get(hypothesis, "hypothesis_id", "")).strip()
        target_component = str(_get(hypothesis, "target_component", "")).strip()
        if not hypothesis_id or not target_component:
            raise ValueError("Hypothesis must identify hypothesis_id and target_component.")
        observation_ids = _strings(
            _get(hypothesis, "source_observation_ids", None)
        ) or _strings(_get(observation, "observation_id", None))
        research_ids = _strings(_get(hypothesis, "source_research_ids", None)) or tuple(
            str(_get(item, "research_id", "")).strip()
            for item in research_items
            if str(_get(item, "research_id", "")).strip()
        )
        primary_metrics = _strings(_get(hypothesis, "primary_metrics", ()))
        secondary_metrics = _strings(_get(hypothesis, "secondary_metrics", ()))
        priority = score_research_priority(factors, self.weights)
        identity_payload = {
            "hypothesis_id": hypothesis_id,
            "target_component": target_component,
            "baseline_version": baseline_version,
            "candidate_concept": candidate_concept,
            "required_data": list(required_data),
            "required_feature_versions": list(required_feature_versions),
            "periods": [
                train_period,
                calibration_period,
                validation_period,
                untouched_test_period,
            ],
            "primary_metrics": list(primary_metrics),
            "promotion_gates": list(promotion_gates),
            "configuration": configuration,
        }
        timestamp = created_at or datetime.now(timezone.utc)
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware.")
        return ExperimentPlan(
            plan_id=_stable_plan_id(identity_payload),
            created_at=timestamp.astimezone(timezone.utc),
            hypothesis_id=hypothesis_id,
            source_observation_ids=observation_ids,
            source_research_ids=research_ids,
            target_component=target_component,
            baseline_version=baseline_version,
            candidate_concept=candidate_concept,
            required_data=tuple(required_data),
            required_feature_versions=tuple(required_feature_versions),
            train_period=train_period,
            calibration_period=calibration_period,
            validation_period=validation_period,
            untouched_test_period=untouched_test_period,
            primary_metrics=primary_metrics,
            secondary_metrics=secondary_metrics,
            promotion_gates=tuple(promotion_gates),
            dependencies=tuple(dependencies),
            estimated_complexity=estimated_complexity.upper(),
            risk_level=risk_level.upper(),
            priority_score=priority.score,
            priority_reasons=priority.reasons,
        )


def build_experiment_plan(
    observation: object,
    hypothesis: object,
    **configuration: Any,
) -> ExperimentPlan:
    """Convenience entry point using the declared default priority weights."""

    return DeterministicExperimentPlanner().plan(
        observation, hypothesis, **configuration
    )


def current_phase3_priorities(
    weights: PriorityWeights | None = None,
) -> tuple[ResearchPriority, ...]:
    """Rank the eight declared Phase 3 limitations without implementing them."""

    candidates = (
        ResearchPriority(
            "P-0001",
            "Historical perpetual funding and mark price",
            "BACKTEST_DATA / DERIVATIVES_FOUNDATION",
            "Versioned point-in-time funding and mark-price accounting.",
            PriorityFactors(1.00, 0.98, 0.95, 0.95, 0.50, 0.25, 0.10, 0.90),
            dependencies=("Binance public perpetual historical-data adapter",),
            implementation_status="IMPLEMENTED_FOUNDATION_PHASE_4A",
        ),
        ResearchPriority(
            "P-0002",
            "Cross-fitted Entry probabilities for Exit training",
            "EXIT_MODEL / DATASET",
            "Out-of-fold, side-specific Entry probabilities for intermediate Exit states.",
            PriorityFactors(0.92, 0.98, 0.90, 0.95, 0.55, 0.35, 0.15, 0.80),
            dependencies=("Frozen Phase 3 comparison", "chronological fold builder"),
        ),
        ResearchPriority(
            "P-0003",
            "Longer and multiple untouched regimes",
            "EVALUATION",
            "Predeclare several non-overlapping bull, bear, and sideways holdouts.",
            PriorityFactors(0.92, 1.00, 0.90, 0.80, 0.50, 0.40, 0.10, 0.50),
            dependencies=("Additional validated historical candles",),
        ),
        ResearchPriority(
            "P-0004",
            "Entry label imbalance and low recall investigation",
            "ENTRY_MODEL / LABELS",
            "Diagnose class balance and recall without tuning the opened holdout.",
            PriorityFactors(0.92, 1.00, 0.82, 1.00, 0.40, 0.45, 0.25, 0.35),
            dependencies=("Training/calibration/validation-only analysis",),
        ),
        ResearchPriority(
            "P-0005",
            "Excessive SOL adaptive reductions",
            "EXIT_POLICY",
            "Explain high SOL partial/reduce activity and turnover with frozen evidence.",
            PriorityFactors(0.82, 1.00, 0.72, 1.00, 0.35, 0.40, 0.30, 0.35),
            dependencies=("Phase 3 SOL trade and decision journals",),
        ),
        ResearchPriority(
            "P-0006",
            "Cross-asset BTC regime features for ETH and SOL",
            "FEATURE_SET / REGIME_MODEL",
            "Add point-in-time BTC market context to ETH/SOL research features.",
            PriorityFactors(0.75, 0.78, 0.78, 0.95, 0.35, 0.45, 0.25, 0.70),
            dependencies=("Synchronized point-in-time cross-asset candles",),
        ),
        ResearchPriority(
            "P-0007",
            "Mark-to-market equity",
            "BACKTEST_ACCOUNTING",
            "Track intratrade equity and drawdown without changing frozen realized results.",
            PriorityFactors(0.68, 0.90, 0.65, 1.00, 0.45, 0.35, 0.20, 0.30),
            dependencies=("Versioned backtest accounting contract",),
            implementation_status="IMPLEMENTED_FOUNDATION_PHASE_4A",
        ),
        ResearchPriority(
            "P-0008",
            "Broader derivatives inputs",
            "DERIVATIVES_MODEL",
            "Later add open interest, liquidation, and basis inputs after funding foundations.",
            PriorityFactors(0.65, 0.60, 0.82, 0.35, 0.30, 0.75, 0.40, 0.90),
            dependencies=("Historical perpetual funding and mark price",),
        ),
    )
    scored = []
    for candidate in candidates:
        result = score_research_priority(candidate.factors, weights)
        scored.append(replace(candidate, score=result.score, reasons=result.reasons))
    ordered = sorted(scored, key=lambda item: (-item.score, item.priority_id))
    return tuple(replace(item, rank=index) for index, item in enumerate(ordered, start=1))


rank_current_priorities = current_phase3_priorities
calculate_priority_score = score_research_priority


__all__ = [
    "DeterministicExperimentPlanner",
    "ExperimentPlan",
    "ExperimentPlanner",
    "FutureLLMPlanner",
    "PriorityFactors",
    "PriorityScore",
    "PriorityWeights",
    "ResearchPriority",
    "build_experiment_plan",
    "calculate_priority_score",
    "current_phase3_priorities",
    "rank_current_priorities",
    "score_research_priority",
]
