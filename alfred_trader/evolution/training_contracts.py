"""Immutable proof-only contracts; deliberately no authorization/execution states."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum

from .outcome_contracts import digest, utc
from .plan_contracts import HypothesisBinding, ManualExperimentPlan


class TrainingSafetyStatus(str, Enum):
    NOT_READY = "NOT_READY"
    READY_FOR_AUTHORIZATION = "READY_FOR_AUTHORIZATION"


@dataclass(frozen=True)
class SafetyArtifact:
    artifact_id: str
    path: str
    sha256: str
    kind: str


@dataclass(frozen=True)
class FeatureLineageNode:
    node_id: str
    origin: str  # MARKET, TRANSFORM, LABEL, OUTCOME. Only market-derived DAGs allowed.
    dependencies: tuple[str, ...]
    artifact_id: str
    transform_artifact_id: str | None
    transform_version: str
    event_time: datetime
    available_at: datetime
    value: float | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "dependencies", tuple(self.dependencies))
        object.__setattr__(self, "event_time", utc(self.event_time))
        object.__setattr__(self, "available_at", utc(self.available_at))

    @property
    def fingerprint(self) -> str:
        return digest(asdict(self))


@dataclass(frozen=True)
class TrainingProofRow:
    outcome_id: str
    outcome_fingerprint: str
    receipt_fingerprint: str
    role: str
    decision_at: datetime
    feature_nodes: tuple[FeatureLineageNode, ...]
    features: tuple[tuple[str, str], ...]  # Ordered feature name -> lineage node ID.
    label_value: float | None
    label_available_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "decision_at", utc(self.decision_at))
        object.__setattr__(self, "label_available_at", utc(self.label_available_at))
        object.__setattr__(self, "feature_nodes", tuple(self.feature_nodes))
        object.__setattr__(self, "features", tuple(tuple(pair) for pair in self.features))


def dataset_fingerprint(rows: tuple[TrainingProofRow, ...], role: str) -> str:
    return digest([asdict(row) for row in sorted(rows, key=lambda row: row.outcome_id) if row.role == role])


@dataclass(frozen=True)
class TrainingSafetyManifest:
    manifest_id: str
    plan: ManualExperimentPlan
    hypothesis: HypothesisBinding
    experiment_manifest_fingerprint: str
    hypothesis_record_fingerprint: str
    policy_fingerprint: str
    gate_fingerprint: str
    feature_schema_version: str
    feature_names: tuple[str, ...]
    label_field: str  # Minimal supported target: persisted net_pnl or r_multiple.
    label_definition_artifact_id: str
    component: str
    code_artifact_id: str
    config_artifact_id: str
    environment_artifact_id: str
    hyperparameters: tuple[tuple[str, float | int | str | bool], ...]
    search_trials: tuple[tuple[tuple[str, float | int | str | bool], ...], ...]
    rows: tuple[TrainingProofRow, ...]
    dataset_fingerprints: tuple[tuple[str, str], ...]
    artifacts: tuple[SafetyArtifact, ...]
    holdout_exposure_references: tuple[tuple[str, str], ...]
    version: str = "training-safety-manifest-v1"

    def __post_init__(self) -> None:
        if not self.manifest_id.strip():
            raise ValueError("Safety manifest ID is required.")
        for name in ("feature_names", "rows", "artifacts"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        for name in ("hyperparameters", "dataset_fingerprints", "holdout_exposure_references"):
            object.__setattr__(self, name, tuple(tuple(pair) for pair in getattr(self, name)))
        object.__setattr__(self, "search_trials", tuple(tuple(tuple(pair) for pair in trial) for trial in self.search_trials))
        if any(isinstance(value, (dict, list, set)) for trial in (self.hyperparameters, *self.search_trials) for _, value in trial):
            raise ValueError("Hyperparameter proof values must be immutable scalars.")

    @property
    def fingerprint(self) -> str:
        return digest(asdict(self))


@dataclass(frozen=True)
class TrainingReadinessReport:
    report_id: str
    manifest_id: str
    manifest_fingerprint: str
    status: TrainingSafetyStatus
    reasons: tuple[str, ...]
    evidence_fingerprint: str
    validator_version: str = "training-safety-validator-v1"

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", TrainingSafetyStatus(self.status))
        object.__setattr__(self, "reasons", tuple(sorted(set(self.reasons))))

    @property
    def fingerprint(self) -> str:
        return digest(asdict(self))
