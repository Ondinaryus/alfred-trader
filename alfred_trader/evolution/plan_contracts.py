"""Additive manual research bindings; existing Evolution records remain authoritative."""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime
import math

from .models import GateDefinition, GateType
from .outcome_contracts import digest, utc


def required(*values: str) -> None:
    if any(not isinstance(value, str) or not value.strip() or value.strip().upper() in
           {"UNKNOWN", "UNAVAILABLE"} for value in values):
        raise ValueError("Explicit known falsifiability/provenance fields are required.")


@dataclass(frozen=True)
class HypothesisBinding:
    hypothesis_id: str
    cohort_id: str
    cohort_fingerprint: str
    diagnosis_id: str
    diagnosis_fingerprint: str
    target_component: str
    claim: str
    primary_metric: str
    expected_direction: str
    rejection_criteria: str
    track: str
    model_versions: tuple[str, str, str]
    symbols: tuple[str, ...]
    regimes: tuple[str, ...]
    created_by: str
    created_at: datetime
    version: str = "manual-cohort-hypothesis-v1"

    def __post_init__(self) -> None:
        required(self.hypothesis_id, self.cohort_id, self.cohort_fingerprint, self.diagnosis_id,
                 self.diagnosis_fingerprint, self.target_component, self.claim, self.primary_metric,
                 self.rejection_criteria, self.created_by, self.version, *self.model_versions,
                 *self.symbols, *self.regimes)
        if self.expected_direction not in {"INCREASE", "DECREASE"}:
            raise ValueError("Expected direction must be INCREASE or DECREASE.")
        if self.track not in {"BASELINE", "CHALLENGER"} or len(self.model_versions) != 3:
            raise ValueError("Exact track/model scope is required.")
        object.__setattr__(self, "created_at", utc(self.created_at))
        for name in ("model_versions", "symbols", "regimes"):
            object.__setattr__(self, name, tuple(getattr(self, name)))

    @property
    def fingerprint(self) -> str:
        return digest(asdict(self))


@dataclass(frozen=True)
class ChronologicalSplit:
    role: str
    start: datetime
    end: datetime
    availability_cutoff: datetime
    outcome_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.role not in {"TRAIN", "VALIDATION", "UNTOUCHED_TEST"}:
            raise ValueError("Unsupported chronological role.")
        for name in ("start", "end", "availability_cutoff"):
            object.__setattr__(self, name, utc(getattr(self, name)))
        object.__setattr__(self, "outcome_ids", tuple(sorted(self.outcome_ids)))
        if self.start >= self.end or not self.start <= self.availability_cutoff <= self.end:
            raise ValueError("Invalid split dates/cutoff.")
        if len(set(self.outcome_ids)) != len(self.outcome_ids):
            raise ValueError("Duplicate split membership.")


@dataclass(frozen=True)
class ManualExperimentPlan:
    experiment_id: str
    hypothesis_id: str
    hypothesis_fingerprint: str
    cohort_id: str
    cohort_fingerprint: str
    component_version: str
    feature_version: str
    label_version: str
    timeframe: str
    splits: tuple[ChronologicalSplit, ...]
    purge_seconds: int
    embargo_seconds: int
    seed: int
    cost_assumptions: tuple[tuple[str, float], ...]
    metric_definitions: tuple[tuple[str, str], ...]
    gates: tuple[GateDefinition, ...]
    trial_budget: int
    forbidden_register_fingerprint: str
    created_by: str
    created_at: datetime
    version: str = "manual-cohort-plan-v1"

    def __post_init__(self) -> None:
        required(self.experiment_id, self.hypothesis_id, self.hypothesis_fingerprint, self.cohort_id,
                 self.cohort_fingerprint, self.component_version, self.feature_version, self.label_version,
                 self.timeframe, self.forbidden_register_fingerprint, self.created_by, self.version)
        for name in ("purge_seconds", "embargo_seconds", "trial_budget"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 1:
                raise ValueError("Positive explicit purge/embargo/trial budget required.")
        if type(self.seed) is not int:
            raise ValueError("Explicit integer seed required.")
        object.__setattr__(self, "created_at", utc(self.created_at))
        for name in ("splits", "gates"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        for name in ("cost_assumptions", "metric_definitions"):
            object.__setattr__(self, name, tuple(tuple(pair) for pair in getattr(self, name)))
        if tuple(split.role for split in self.splits) != ("TRAIN", "VALIDATION", "UNTOUCHED_TEST"):
            raise ValueError("Ordered TRAIN/VALIDATION/UNTOUCHED_TEST required.")
        if not self.cost_assumptions or any(not key.strip() or isinstance(value, bool) or
            not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 for key, value in self.cost_assumptions):
            raise ValueError("Explicit finite cost assumptions required.")
        if not self.metric_definitions or any(not key.strip() or not definition.strip() for key, definition in self.metric_definitions):
            raise ValueError("Metric definitions required.")
        if len(dict(self.metric_definitions)) != len(self.metric_definitions) or len(dict(self.cost_assumptions)) != len(self.cost_assumptions):
            raise ValueError("Duplicate metric/cost definitions.")
        required(*(key for key, _ in self.cost_assumptions),
                 *(value for pair in self.metric_definitions for value in pair))
        if any(not isinstance(gate.gate_type, GateType) for gate in self.gates):
            raise ValueError("Explicit gate type required.")
        if not self.gates or not any(gate.gate_type is not GateType.INFORMATIONAL for gate in self.gates):
            raise ValueError("At least one mandatory frozen gate required.")
        if any(gate.metric not in dict(self.metric_definitions) or gate.threshold is not None and
               (not isinstance(gate.threshold, (int, float, bool)) or not math.isfinite(gate.threshold)) for gate in self.gates):
            raise ValueError("Gates require defined metrics and finite thresholds.")

    @property
    def fingerprint(self) -> str:
        return digest(asdict(self))
