"""Typed contracts for ALFRED's controlled Evolution Engine.

The contracts in this module describe research state, not market actions.  They
are deliberately independent from Streamlit and the live/paper decision path.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from typing import Mapping


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime | None, name: str, *, optional: bool = False) -> datetime | None:
    if value is None:
        if optional:
            return None
        raise ValueError(f"{name} is required.")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _required(value: str, name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{name} cannot be empty.")
    return normalized


class ChangeLevel(str, Enum):
    LEVEL_A_RESEARCH = "LEVEL_A_RESEARCH"
    LEVEL_B_SANDBOX_EXPERIMENT = "LEVEL_B_SANDBOX_EXPERIMENT"
    LEVEL_C_SHADOW_CHALLENGER = "LEVEL_C_SHADOW_CHALLENGER"
    LEVEL_D_MODEL_PROMOTION = "LEVEL_D_MODEL_PROMOTION"
    LEVEL_E_PROTECTED_CHANGE = "LEVEL_E_PROTECTED_CHANGE"


class Severity(str, Enum):
    INFO = "INFO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class RecordStatus(str, Enum):
    OPEN = "OPEN"
    REVIEWED = "REVIEWED"
    RESOLVED = "RESOLVED"
    ARCHIVED = "ARCHIVED"


@dataclass(frozen=True)
class Observation:
    observation_id: str
    created_at: datetime
    source: str
    component: str
    category: str
    severity: Severity
    summary: str
    metrics: Mapping[str, object] = field(default_factory=dict)
    affected_symbols: tuple[str, ...] = ()
    affected_regimes: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    status: RecordStatus = RecordStatus.OPEN

    def __post_init__(self) -> None:
        for name in ("observation_id", "source", "component", "category", "summary"):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        object.__setattr__(self, "created_at", _utc(self.created_at, "created_at"))


class ResearchReliability(str, Enum):
    OFFICIAL = "OFFICIAL"
    ACADEMIC_HIGH = "ACADEMIC_HIGH"
    INSTITUTIONAL = "INSTITUTIONAL"
    REPUTABLE_TECHNICAL = "REPUTABLE_TECHNICAL"
    COMMUNITY = "COMMUNITY"
    UNVERIFIED = "UNVERIFIED"


@dataclass(frozen=True)
class ResearchItem:
    research_id: str
    created_at: datetime
    title: str
    topic: str
    source_type: str
    source_reference: str
    publisher: str
    publication_date: datetime | None
    retrieved_at: datetime
    reliability_grade: ResearchReliability
    claim: str
    summary: str
    affected_modules: tuple[str, ...] = ()
    status: RecordStatus = RecordStatus.OPEN
    notes: str = ""

    def __post_init__(self) -> None:
        for name in (
            "research_id", "title", "topic", "source_type", "source_reference",
            "claim", "summary",
        ):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        object.__setattr__(self, "created_at", _utc(self.created_at, "created_at"))
        object.__setattr__(self, "retrieved_at", _utc(self.retrieved_at, "retrieved_at"))
        object.__setattr__(
            self, "publication_date", _utc(self.publication_date, "publication_date", optional=True)
        )


class HypothesisStatus(str, Enum):
    PROPOSED = "PROPOSED"
    PLANNED = "PLANNED"
    TESTING = "TESTING"
    SUPPORTED = "SUPPORTED"
    REJECTED = "REJECTED"
    INCONCLUSIVE = "INCONCLUSIVE"
    ARCHIVED = "ARCHIVED"


@dataclass(frozen=True)
class Hypothesis:
    hypothesis_id: str
    created_at: datetime
    statement: str
    motivation: str
    source_observation_ids: tuple[str, ...]
    source_research_ids: tuple[str, ...]
    target_component: str
    expected_effect: str
    risk: str
    primary_metrics: tuple[str, ...]
    secondary_metrics: tuple[str, ...] = ()
    status: HypothesisStatus = HypothesisStatus.PROPOSED
    retry_of_hypothesis_id: str | None = None
    retry_reason: str | None = None
    priority_score: float | None = None

    def __post_init__(self) -> None:
        for name in (
            "hypothesis_id", "statement", "motivation", "target_component",
            "expected_effect", "risk",
        ):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        object.__setattr__(self, "created_at", _utc(self.created_at, "created_at"))
        if not self.source_observation_ids and not self.source_research_ids:
            raise ValueError("A hypothesis must link at least one observation or research item.")
        if not self.primary_metrics:
            raise ValueError("A hypothesis requires at least one primary metric.")
        if self.retry_of_hypothesis_id and not (self.retry_reason or "").strip():
            raise ValueError("A retried hypothesis requires a material retry reason.")
        if self.priority_score is not None and not 0 <= self.priority_score <= 100:
            raise ValueError("priority_score must be within [0, 100].")


class ExperimentStatus(str, Enum):
    IDEA = "IDEA"
    PLANNED = "PLANNED"
    BUILDING = "BUILDING"
    READY = "READY"
    RUNNING = "RUNNING"
    VALIDATING = "VALIDATING"
    REJECTED = "REJECTED"
    CHALLENGER = "CHALLENGER"
    SHADOW = "SHADOW"
    PROMOTION_ELIGIBLE = "PROMOTION_ELIGIBLE"
    CHAMPION = "CHAMPION"
    ARCHIVED = "ARCHIVED"
    FAILED = "FAILED"


EXPERIMENT_TRANSITIONS: Mapping[ExperimentStatus, frozenset[ExperimentStatus]] = {
    ExperimentStatus.IDEA: frozenset({ExperimentStatus.PLANNED, ExperimentStatus.ARCHIVED}),
    ExperimentStatus.PLANNED: frozenset({ExperimentStatus.BUILDING, ExperimentStatus.READY, ExperimentStatus.ARCHIVED, ExperimentStatus.FAILED}),
    ExperimentStatus.BUILDING: frozenset({ExperimentStatus.READY, ExperimentStatus.FAILED, ExperimentStatus.ARCHIVED}),
    ExperimentStatus.READY: frozenset({ExperimentStatus.RUNNING, ExperimentStatus.FAILED, ExperimentStatus.ARCHIVED}),
    ExperimentStatus.RUNNING: frozenset({ExperimentStatus.VALIDATING, ExperimentStatus.FAILED}),
    ExperimentStatus.VALIDATING: frozenset({ExperimentStatus.REJECTED, ExperimentStatus.CHALLENGER, ExperimentStatus.PROMOTION_ELIGIBLE, ExperimentStatus.FAILED}),
    ExperimentStatus.CHALLENGER: frozenset({ExperimentStatus.SHADOW, ExperimentStatus.PROMOTION_ELIGIBLE, ExperimentStatus.REJECTED, ExperimentStatus.ARCHIVED}),
    ExperimentStatus.SHADOW: frozenset({ExperimentStatus.PROMOTION_ELIGIBLE, ExperimentStatus.REJECTED, ExperimentStatus.FAILED, ExperimentStatus.ARCHIVED}),
    ExperimentStatus.PROMOTION_ELIGIBLE: frozenset({ExperimentStatus.CHAMPION, ExperimentStatus.REJECTED, ExperimentStatus.ARCHIVED}),
    ExperimentStatus.CHAMPION: frozenset({ExperimentStatus.ARCHIVED}),
    ExperimentStatus.REJECTED: frozenset({ExperimentStatus.ARCHIVED}),
    ExperimentStatus.FAILED: frozenset({ExperimentStatus.ARCHIVED}),
    ExperimentStatus.ARCHIVED: frozenset(),
}


def validate_experiment_transition(current: ExperimentStatus, new: ExperimentStatus) -> None:
    if new not in EXPERIMENT_TRANSITIONS[current]:
        raise ValueError(f"Invalid experiment transition: {current.value} -> {new.value}.")


def _json_ready(value: object) -> object:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_ready(item) for item in value]
    return value


@dataclass(frozen=True)
class ExperimentManifest:
    hypothesis_id: str
    candidate_concept: str
    baseline_version: str
    data_periods: Mapping[str, str]
    symbols: tuple[str, ...]
    timeframes: tuple[str, ...]
    feature_version: str
    label_version: str
    model_configuration: Mapping[str, object]
    execution_cost_assumptions: Mapping[str, object]
    risk_engine_configuration_reference: str
    primary_metrics: tuple[str, ...]
    promotion_gate_set_id: str
    random_seed: int
    dataset_fingerprints: Mapping[str, str] = field(default_factory=dict)
    code_version: str = "unknown"
    created_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        for name in (
            "hypothesis_id", "candidate_concept", "baseline_version", "feature_version",
            "label_version", "risk_engine_configuration_reference", "promotion_gate_set_id",
        ):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        object.__setattr__(self, "created_at", _utc(self.created_at, "created_at"))
        if not self.symbols or not self.timeframes or not self.primary_metrics:
            raise ValueError("Manifest requires symbols, timeframes, and primary metrics.")

    @property
    def fingerprint(self) -> str:
        payload = json.dumps(_json_ready(asdict(self)), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Experiment:
    experiment_id: str
    hypothesis_id: str
    created_at: datetime
    target_component: str
    baseline_version: str
    candidate_version: str
    status: ExperimentStatus
    symbols: tuple[str, ...]
    timeframes: tuple[str, ...]
    train_period: str
    calibration_period: str
    validation_period: str
    untouched_test_period: str
    feature_version: str
    label_version: str
    model_version: str
    configuration: Mapping[str, object]
    primary_metrics: tuple[str, ...]
    secondary_metrics: tuple[str, ...]
    promotion_gate_set_id: str
    created_by: str
    change_level: ChangeLevel = ChangeLevel.LEVEL_B_SANDBOX_EXPERIMENT
    manifest: ExperimentManifest | None = None
    manifest_frozen_at: datetime | None = None
    untouched_test_opened_at: datetime | None = None
    untouched_candidate_id: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    demonstration_only: bool = False

    def __post_init__(self) -> None:
        for name in (
            "experiment_id", "hypothesis_id", "target_component", "baseline_version",
            "candidate_version", "feature_version", "label_version", "model_version",
            "promotion_gate_set_id", "created_by",
        ):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        for name in ("created_at", "manifest_frozen_at", "untouched_test_opened_at", "started_at", "completed_at"):
            object.__setattr__(self, name, _utc(getattr(self, name), name, optional=name != "created_at"))
        if self.untouched_candidate_id is not None:
            object.__setattr__(
                self,
                "untouched_candidate_id",
                _required(self.untouched_candidate_id, "untouched_candidate_id"),
            )
        if not self.symbols or not self.timeframes or not self.primary_metrics:
            raise ValueError("Experiment requires symbols, timeframes, and primary metrics.")
        if self.change_level is ChangeLevel.LEVEL_E_PROTECTED_CHANGE:
            raise ValueError("Protected Constitution changes are not executable experiments.")
        if self.manifest_frozen_at is not None and self.manifest is None:
            raise ValueError("A frozen experiment requires a manifest.")
        if self.untouched_test_opened_at is not None and self.manifest_frozen_at is None:
            raise ValueError("Untouched evaluation cannot open before the manifest is frozen.")
        if (self.untouched_test_opened_at is None) != (
            self.untouched_candidate_id is None
        ):
            raise ValueError(
                "An opened untouched test must be bound to exactly one candidate."
            )

    def transition(self, new_status: ExperimentStatus, *, at: datetime | None = None) -> "Experiment":
        validate_experiment_transition(self.status, new_status)
        moment = at or utc_now()
        updates: dict[str, object] = {"status": new_status}
        if new_status is ExperimentStatus.RUNNING and self.started_at is None:
            updates["started_at"] = moment
        if new_status in {ExperimentStatus.REJECTED, ExperimentStatus.CHAMPION, ExperimentStatus.FAILED, ExperimentStatus.ARCHIVED}:
            updates["completed_at"] = moment
        return replace(self, **updates)


@dataclass(frozen=True)
class ExperimentResult:
    result_id: str
    experiment_id: str
    created_at: datetime
    test_status: str
    net_return: float | None = None
    net_pnl: float | None = None
    trade_count: int | None = None
    win_rate: float | None = None
    profit_factor: float | None = None
    max_drawdown: float | None = None
    average_r: float | None = None
    expected_r: float | None = None
    sharpe: float | None = None
    sortino: float | None = None
    fees: float | None = None
    slippage: float | None = None
    funding: float | None = None
    turnover: float | None = None
    mfe_capture: float | None = None
    profit_giveback: float | None = None
    brier_score: float | None = None
    log_loss: float | None = None
    calibration_error: float | None = None
    symbol_results: Mapping[str, object] = field(default_factory=dict)
    regime_results: Mapping[str, object] = field(default_factory=dict)
    limitations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("result_id", "experiment_id", "test_status"):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        object.__setattr__(self, "created_at", _utc(self.created_at, "created_at"))
        if self.trade_count is not None and self.trade_count < 0:
            raise ValueError("trade_count cannot be negative.")

    def metric_values(self) -> dict[str, float | int | None]:
        return {
            "net_return": self.net_return, "net_pnl": self.net_pnl,
            "trade_count": self.trade_count, "win_rate": self.win_rate,
            "profit_factor": self.profit_factor, "max_drawdown": self.max_drawdown,
            "average_r": self.average_r, "expected_r": self.expected_r,
            "sharpe": self.sharpe, "sortino": self.sortino, "fees": self.fees,
            "slippage": self.slippage, "funding": self.funding, "turnover": self.turnover,
            "mfe_capture": self.mfe_capture, "profit_giveback": self.profit_giveback,
            "brier_score": self.brier_score, "log_loss": self.log_loss,
            "calibration_error": self.calibration_error,
        }


UNTOUCHED_TEST_COMPLETE = "UNTOUCHED_TEST_COMPLETE"


class CandidateArtifactType(str, Enum):
    ENTRY_MODEL = "ENTRY_MODEL"
    EXIT_MODEL = "EXIT_MODEL"
    REGIME_MODEL = "REGIME_MODEL"
    VOLATILITY_MODEL = "VOLATILITY_MODEL"
    FEATURE_SET = "FEATURE_SET"
    ENTRY_POLICY = "ENTRY_POLICY"
    EXIT_POLICY = "EXIT_POLICY"
    CALIBRATION_POLICY = "CALIBRATION_POLICY"
    MODEL_BUNDLE = "MODEL_BUNDLE"
    DERIVATIVES_FOUNDATION = "DERIVATIVES_FOUNDATION"
    DERIVATIVES_MODEL = "DERIVATIVES_MODEL"
    ORDER_FLOW_MODEL = "ORDER_FLOW_MODEL"
    NEWS_MODEL = "NEWS_MODEL"
    SOCIAL_MODEL = "SOCIAL_MODEL"
    MEME_MODEL = "MEME_MODEL"


class CandidateStatus(str, Enum):
    RESEARCH_BASELINE = "RESEARCH_BASELINE"
    CANDIDATE = "CANDIDATE"
    CHALLENGER = "CHALLENGER"
    SHADOW = "SHADOW"
    PROMOTION_ELIGIBLE = "PROMOTION_ELIGIBLE"
    CHAMPION = "CHAMPION"
    REJECTED = "REJECTED"
    ARCHIVED = "ARCHIVED"


@dataclass(frozen=True)
class CandidateArtifact:
    candidate_id: str
    component_type: CandidateArtifactType
    version: str
    parent_champion_version: str | None
    experiment_id: str
    artifact_location: str
    configuration: Mapping[str, object]
    created_at: datetime
    status: CandidateStatus = CandidateStatus.CANDIDATE
    demonstration_only: bool = False

    def __post_init__(self) -> None:
        for name in ("candidate_id", "version", "experiment_id", "artifact_location"):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        object.__setattr__(self, "created_at", _utc(self.created_at, "created_at"))


@dataclass(frozen=True)
class ComponentRegistration:
    candidate_id: str
    component_type: CandidateArtifactType
    status: CandidateStatus
    version: str
    updated_at: datetime
    active: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "candidate_id", _required(self.candidate_id, "candidate_id"))
        object.__setattr__(self, "version", _required(self.version, "version"))
        object.__setattr__(self, "updated_at", _utc(self.updated_at, "updated_at"))
        if self.active and self.status is not CandidateStatus.CHAMPION:
            raise ValueError("Only a CHAMPION may be the active component.")


class GateType(str, Enum):
    MUST_PASS = "MUST_PASS"
    MINIMUM = "MINIMUM"
    MAXIMUM = "MAXIMUM"
    RELATIVE_TO_BASELINE = "RELATIVE_TO_BASELINE"
    INFORMATIONAL = "INFORMATIONAL"


@dataclass(frozen=True)
class GateDefinition:
    gate_id: str
    name: str
    gate_type: GateType
    metric: str
    threshold: float | bool | None
    description: str

    def __post_init__(self) -> None:
        for name in ("gate_id", "name", "metric", "description"):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        if self.gate_type is not GateType.INFORMATIONAL and self.threshold is None:
            raise ValueError("Non-informational gates require a threshold.")


@dataclass(frozen=True)
class PromotionGateSet:
    gate_set_id: str
    experiment_id: str
    created_at: datetime
    gates: tuple[GateDefinition, ...]
    frozen_at: datetime | None = None
    untouched_test_opened_at: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "gate_set_id", _required(self.gate_set_id, "gate_set_id"))
        object.__setattr__(self, "experiment_id", _required(self.experiment_id, "experiment_id"))
        for name in ("created_at", "frozen_at", "untouched_test_opened_at"):
            object.__setattr__(self, name, _utc(getattr(self, name), name, optional=name != "created_at"))
        if not self.gates:
            raise ValueError("A promotion gate set cannot be empty.")
        if len({gate.gate_id for gate in self.gates}) != len(self.gates):
            raise ValueError("Gate IDs must be unique within a gate set.")
        if self.untouched_test_opened_at is not None and self.frozen_at is None:
            raise ValueError("Untouched test cannot open before gates are frozen.")


@dataclass(frozen=True)
class GateEvaluation:
    gate_id: str
    passed: bool
    observed_value: object
    baseline_value: object | None
    reason: str
    informational: bool = False


class PromotionDecisionType(str, Enum):
    REJECT = "REJECT"
    KEEP_AS_RESEARCH = "KEEP_AS_RESEARCH"
    ADVANCE_TO_CHALLENGER = "ADVANCE_TO_CHALLENGER"
    ADVANCE_TO_SHADOW = "ADVANCE_TO_SHADOW"
    PROMOTE = "PROMOTE"


@dataclass(frozen=True)
class PromotionDecision:
    decision_id: str
    candidate_id: str
    current_champion_id: str | None
    experiment_id: str
    evaluated_at: datetime
    eligible: bool
    decision: PromotionDecisionType
    passed_gates: tuple[str, ...]
    failed_gates: tuple[str, ...]
    reasons: tuple[str, ...]
    gate_evaluations: tuple[GateEvaluation, ...] = ()
    evidence_result_id: str | None = None
    manifest_fingerprint: str | None = None

    def __post_init__(self) -> None:
        for name in ("decision_id", "candidate_id", "experiment_id"):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        object.__setattr__(self, "evaluated_at", _utc(self.evaluated_at, "evaluated_at"))
        if self.decision is PromotionDecisionType.PROMOTE and not self.eligible:
            raise ValueError("An ineligible candidate cannot be promoted.")
        if self.decision is PromotionDecisionType.PROMOTE and (
            not (self.evidence_result_id or "").strip()
            or not (self.manifest_fingerprint or "").strip()
        ):
            raise ValueError(
                "A PROMOTE decision must bind an untouched result and manifest fingerprint."
            )
        if not self.reasons:
            raise ValueError("Promotion decisions require reasons.")


@dataclass(frozen=True)
class ChampionHistory:
    history_id: str
    component_type: CandidateArtifactType
    old_champion_id: str | None
    new_champion_id: str
    experiment_id: str
    timestamp: datetime
    reason: str
    metrics: Mapping[str, object]
    rollback_target: str | None
    rolled_back_from_history_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("history_id", "new_champion_id", "experiment_id", "reason"):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        object.__setattr__(self, "timestamp", _utc(self.timestamp, "timestamp"))


class DriftType(str, Enum):
    FEATURE_DRIFT = "FEATURE_DRIFT"
    PREDICTION_DRIFT = "PREDICTION_DRIFT"
    CALIBRATION_DRIFT = "CALIBRATION_DRIFT"
    PERFORMANCE_DRIFT = "PERFORMANCE_DRIFT"
    REGIME_DRIFT = "REGIME_DRIFT"
    EXECUTION_COST_DRIFT = "EXECUTION_COST_DRIFT"


class DriftAction(str, Enum):
    INVESTIGATE = "INVESTIGATE"
    RETRAIN = "RETRAIN"
    CREATE_CHALLENGER = "CREATE_CHALLENGER"
    RECALIBRATE = "RECALIBRATE"
    PAUSE_RESEARCH_COMPONENT = "PAUSE_RESEARCH_COMPONENT"


@dataclass(frozen=True)
class DriftEvent:
    drift_id: str
    detected_at: datetime
    drift_type: DriftType
    component: str
    metric: str
    reference_value: float
    current_value: float
    severity: Severity
    recommended_action: DriftAction
    status: RecordStatus = RecordStatus.OPEN
    resolved_at: datetime | None = None

    def __post_init__(self) -> None:
        for name in ("drift_id", "component", "metric"):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        object.__setattr__(self, "detected_at", _utc(self.detected_at, "detected_at"))
        object.__setattr__(self, "resolved_at", _utc(self.resolved_at, "resolved_at", optional=True))
        if not math.isfinite(self.reference_value) or not math.isfinite(self.current_value):
            raise ValueError("Drift comparison values must be finite.")


@dataclass(frozen=True)
class TrainingJob:
    job_id: str
    component: CandidateArtifactType
    data_cutoff: datetime
    feature_version: str
    label_version: str
    training_period: str
    calibration_period: str
    validation_period: str
    hyperparameters: Mapping[str, object]
    random_seed: int
    created_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        for name in ("job_id", "feature_version", "label_version", "training_period", "calibration_period", "validation_period"):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        object.__setattr__(self, "data_cutoff", _utc(self.data_cutoff, "data_cutoff"))
        object.__setattr__(self, "created_at", _utc(self.created_at, "created_at"))


@dataclass(frozen=True)
class TrainingResult:
    job_id: str
    candidate_id: str | None
    completed_at: datetime
    succeeded: bool
    metrics: Mapping[str, object] = field(default_factory=dict)
    errors: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "job_id", _required(self.job_id, "job_id"))
        object.__setattr__(self, "completed_at", _utc(self.completed_at, "completed_at"))
        if self.succeeded and not self.candidate_id:
            raise ValueError("Successful training must identify a candidate; it is not a promotion.")


@dataclass(frozen=True)
class ShadowComparison:
    comparison_id: str
    component: CandidateArtifactType
    champion_id: str
    challenger_id: str
    timestamp: datetime
    point_in_time_input_fingerprint: str
    champion_prediction: Mapping[str, object]
    challenger_prediction: Mapping[str, object]
    actual_later_outcome: Mapping[str, object] | None = None
    challenger_influenced_champion: bool = False

    def __post_init__(self) -> None:
        for name in ("comparison_id", "champion_id", "challenger_id", "point_in_time_input_fingerprint"):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        object.__setattr__(self, "timestamp", _utc(self.timestamp, "timestamp"))
        if self.challenger_influenced_champion:
            raise ValueError("A shadow challenger must not influence champion decisions.")


class AuditActor(str, Enum):
    HUMAN = "HUMAN"
    EVOLUTION_ENGINE = "EVOLUTION_ENGINE"
    TRAINING_PIPELINE = "TRAINING_PIPELINE"
    CODING_AGENT = "CODING_AGENT"
    SYSTEM = "SYSTEM"


class AuditEventType(str, Enum):
    OBSERVATION_CREATED = "OBSERVATION_CREATED"
    RESEARCH_ADDED = "RESEARCH_ADDED"
    HYPOTHESIS_CREATED = "HYPOTHESIS_CREATED"
    EXPERIMENT_CREATED = "EXPERIMENT_CREATED"
    EXPERIMENT_STATUS_CHANGED = "EXPERIMENT_STATUS_CHANGED"
    EXPERIMENT_STARTED = "EXPERIMENT_STARTED"
    EXPERIMENT_COMPLETED = "EXPERIMENT_COMPLETED"
    CANDIDATE_REGISTERED = "CANDIDATE_REGISTERED"
    GATES_FROZEN = "GATES_FROZEN"
    GATES_EVALUATED = "GATES_EVALUATED"
    CANDIDATE_REJECTED = "CANDIDATE_REJECTED"
    CHALLENGER_CREATED = "CHALLENGER_CREATED"
    SHADOW_STARTED = "SHADOW_STARTED"
    PROMOTION_APPROVED = "PROMOTION_APPROVED"
    CHAMPION_CHANGED = "CHAMPION_CHANGED"
    ROLLBACK = "ROLLBACK"
    DRIFT_DETECTED = "DRIFT_DETECTED"
    EVOLUTION_CYCLE_STARTED = "EVOLUTION_CYCLE_STARTED"
    EVOLUTION_CYCLE_COMPLETED = "EVOLUTION_CYCLE_COMPLETED"
    MANIFEST_FROZEN = "MANIFEST_FROZEN"
    UNTOUCHED_TEST_OPENED = "UNTOUCHED_TEST_OPENED"


@dataclass(frozen=True)
class AuditEvent:
    audit_id: str
    timestamp: datetime
    event_type: AuditEventType
    entity_id: str
    actor: AuditActor
    reason: str
    metadata: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("audit_id", "entity_id", "reason"):
            object.__setattr__(self, name, _required(str(getattr(self, name)), name))
        object.__setattr__(self, "timestamp", _utc(self.timestamp, "timestamp"))


class EvolutionCycleStatus(str, Enum):
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_ERRORS = "COMPLETED_WITH_ERRORS"
    FAILED_SAFE = "FAILED_SAFE"


@dataclass(frozen=True)
class EvolutionCycle:
    cycle_id: str
    started_at: datetime
    ended_at: datetime | None = None
    observations_created: int = 0
    hypotheses_created: int = 0
    experiments_created: int = 0
    candidates_rejected: int = 0
    challengers_created: int = 0
    candidates_promoted: int = 0
    errors: tuple[str, ...] = ()
    status: EvolutionCycleStatus = EvolutionCycleStatus.RUNNING

    def __post_init__(self) -> None:
        object.__setattr__(self, "cycle_id", _required(self.cycle_id, "cycle_id"))
        object.__setattr__(self, "started_at", _utc(self.started_at, "started_at"))
        object.__setattr__(self, "ended_at", _utc(self.ended_at, "ended_at", optional=True))
        counts = (self.observations_created, self.hypotheses_created, self.experiments_created, self.candidates_rejected, self.challengers_created, self.candidates_promoted)
        if any(value < 0 for value in counts):
            raise ValueError("Evolution cycle counters cannot be negative.")
        if self.status is not EvolutionCycleStatus.RUNNING and self.ended_at is None:
            raise ValueError("A finished Evolution Cycle requires ended_at.")
