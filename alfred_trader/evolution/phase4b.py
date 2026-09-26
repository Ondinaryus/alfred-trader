"""Governed Phase 4B derivatives-data accumulation planning.

Phase 4B cannot honestly train or evaluate a derivatives challenger until
ALFRED has accumulated enough point-in-time data.  This module records only
source-retention facts, the exact beginning of locally available archives, and
a non-promotional experiment plan.  It deliberately does **not** create a
candidate, freeze/open an untouched test, evaluate promotion gates, or change a
champion.

The persisted Evolution experiment uses the existing ``PLANNED`` lifecycle
state.  ``DATA_ACCUMULATING`` is retained as explanatory configuration rather
than expanding the global lifecycle for one data-readiness concern.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from .audit import persist_hypothesis, persist_observation
from .bootstrap import FOUNDATION_EXPERIMENT_ID
from .config import PROTECTED_CONSTITUTION, validate_experiment_configuration
from .experiments import ExperimentService
from .gates import PromotionGateEngine
from .memory import EvolutionMemory
from .models import (
    AuditActor,
    AuditEventType,
    ChangeLevel,
    Experiment,
    ExperimentStatus,
    GateDefinition,
    GateType,
    Hypothesis,
    HypothesisStatus,
    Observation,
    PromotionGateSet,
    RecordStatus,
    Severity,
)
from .phase4 import PHASE4A_EXPERIMENT_ID


PHASE4B_FEATURE_VERSION = "derivatives-features-v1"
PHASE4B_HYPOTHESIS_ID = "H-P4B-0001"
PHASE4B_EXPERIMENT_ID = "E-P4B-0001"
PHASE4B_GATE_SET_ID = "GS-P4B-0001"
PHASE4B_RETENTION_OBSERVATION_ID = "P4B-O-0001"
PHASE4B_ARCHIVE_OBSERVATION_ID = "P4B-O-0002"
PHASE4B_BASELINE_VERSION = "phase3-technical-entry-exit-v1"
PHASE4B_CANDIDATE_VERSION = "technical-plus-derivatives-features-v1-planned"
PHASE4B_DATA_STATUS = "DATA_ACCUMULATING"
PHASE4B_NO_UNTOUCHED_TEST = "NOT_OPENED_DATA_ACCUMULATION_REQUIRED"
PHASE4B_NO_TRAINING_PERIOD = "NOT_DEFINED_UNTIL_DATA_GATES_PASS"


def _required(value: str, name: str) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise ValueError(f"{name} cannot be empty.")
    return normalized


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _sha256(value: str, name: str) -> str:
    normalized = _required(value, name).lower()
    if len(normalized) != 64 or any(
        character not in "0123456789abcdef" for character in normalized
    ):
        raise ValueError(f"{name} must be a 64-character SHA-256 digest.")
    return normalized


@dataclass(frozen=True)
class DataAccumulationRequirements:
    """Operational evidence gates chosen independently of trading profit.

    The defaults require a materially longer archive than the short public
    lookback offered by several derivatives endpoints.  They are data-quality
    prerequisites, not claims that 90 days is enough to prove trading edge.
    """

    minimum_days: int = 90
    minimum_rows_per_required_source: int = 5_000
    minimum_coverage: float = 0.95
    maximum_gap_pct: float = 1.0
    minimum_regime_diversity: int = 3

    def __post_init__(self) -> None:
        if self.minimum_days <= 0:
            raise ValueError("minimum_days must be positive.")
        if self.minimum_rows_per_required_source <= 0:
            raise ValueError("minimum_rows_per_required_source must be positive.")
        if not 0 < self.minimum_coverage <= 1:
            raise ValueError("minimum_coverage must be within (0, 1].")
        if not 0 <= self.maximum_gap_pct <= 100:
            raise ValueError("maximum_gap_pct must be within [0, 100].")
        if self.minimum_regime_diversity <= 0:
            raise ValueError("minimum_regime_diversity must be positive.")


@dataclass(frozen=True)
class DataAccumulationSnapshot:
    """Current aggregate archive health used only to authorize later training."""

    accumulated_days: float
    minimum_rows_across_required_sources: int
    minimum_coverage_across_required_sources: float
    maximum_gap_pct_across_required_sources: float
    observed_regime_count: int
    required_sources_complete: bool
    point_in_time_integrity: bool

    def __post_init__(self) -> None:
        if self.accumulated_days < 0:
            raise ValueError("accumulated_days cannot be negative.")
        if self.minimum_rows_across_required_sources < 0:
            raise ValueError("minimum_rows_across_required_sources cannot be negative.")
        if not 0 <= self.minimum_coverage_across_required_sources <= 1:
            raise ValueError(
                "minimum_coverage_across_required_sources must be within [0, 1]."
            )
        if not 0 <= self.maximum_gap_pct_across_required_sources <= 100:
            raise ValueError(
                "maximum_gap_pct_across_required_sources must be within [0, 100]."
            )
        if self.observed_regime_count < 0:
            raise ValueError("observed_regime_count cannot be negative.")


@dataclass(frozen=True)
class DataAccumulationGateStatus:
    ready_for_training: bool
    checks: Mapping[str, bool]
    reasons: tuple[str, ...]


def evaluate_data_accumulation(
    snapshot: DataAccumulationSnapshot,
    requirements: DataAccumulationRequirements = DataAccumulationRequirements(),
) -> DataAccumulationGateStatus:
    """Evaluate data sufficiency without looking at profitability."""

    checks = {
        "minimum_days": snapshot.accumulated_days >= requirements.minimum_days,
        "minimum_rows": (
            snapshot.minimum_rows_across_required_sources
            >= requirements.minimum_rows_per_required_source
        ),
        "minimum_coverage": (
            snapshot.minimum_coverage_across_required_sources
            >= requirements.minimum_coverage
        ),
        "maximum_gap_pct": (
            snapshot.maximum_gap_pct_across_required_sources
            <= requirements.maximum_gap_pct
        ),
        "minimum_regime_diversity": (
            snapshot.observed_regime_count
            >= requirements.minimum_regime_diversity
        ),
        "required_sources_complete": snapshot.required_sources_complete is True,
        "point_in_time_integrity": snapshot.point_in_time_integrity is True,
    }
    explanations = {
        "minimum_days": (
            f"archive has {snapshot.accumulated_days:g} days; "
            f"requires at least {requirements.minimum_days}"
        ),
        "minimum_rows": (
            "least-populated required source has "
            f"{snapshot.minimum_rows_across_required_sources} rows; requires at least "
            f"{requirements.minimum_rows_per_required_source}"
        ),
        "minimum_coverage": (
            "lowest required-source coverage is "
            f"{snapshot.minimum_coverage_across_required_sources:.2%}; requires at least "
            f"{requirements.minimum_coverage:.2%}"
        ),
        "maximum_gap_pct": (
            "largest required-source gap rate is "
            f"{snapshot.maximum_gap_pct_across_required_sources:.3g}%; allows at most "
            f"{requirements.maximum_gap_pct:.3g}%"
        ),
        "minimum_regime_diversity": (
            f"archive contains {snapshot.observed_regime_count} declared regimes; "
            f"requires at least {requirements.minimum_regime_diversity}"
        ),
        "required_sources_complete": "one or more required sources are unavailable",
        "point_in_time_integrity": "point-in-time integrity has not passed",
    }
    reasons = tuple(explanations[name] for name, passed in checks.items() if not passed)
    return DataAccumulationGateStatus(
        ready_for_training=all(checks.values()), checks=checks, reasons=reasons
    )


def require_data_ready_for_training(
    snapshot: DataAccumulationSnapshot,
    requirements: DataAccumulationRequirements = DataAccumulationRequirements(),
) -> DataAccumulationGateStatus:
    """Fail closed when a future derivatives training job lacks enough data."""

    status = evaluate_data_accumulation(snapshot, requirements)
    if not status.ready_for_training:
        raise ValueError(
            "Phase 4B derivatives training is blocked by data-accumulation gates: "
            + "; ".join(status.reasons)
        )
    return status


@dataclass(frozen=True)
class SourceRetentionFact:
    """One verified public-source availability/retention statement."""

    source_id: str
    event_type: str
    endpoint_or_stream: str
    retention_description: str
    historical_backfill_available: bool
    alfred_archive_required: bool
    source_reference: str
    verified_at: datetime
    retention_limit_days: int | None = None

    def __post_init__(self) -> None:
        for name in (
            "source_id",
            "event_type",
            "endpoint_or_stream",
            "retention_description",
            "source_reference",
        ):
            object.__setattr__(self, name, _required(getattr(self, name), name))
        object.__setattr__(self, "verified_at", _utc(self.verified_at, "verified_at"))
        if self.retention_limit_days is not None and self.retention_limit_days <= 0:
            raise ValueError("retention_limit_days must be positive when known.")


@dataclass(frozen=True)
class ArchiveDatasetFact:
    """Exact observed boundary of one immutable Phase 4B dataset version."""

    dataset_id: str
    dataset_version: str
    event_type: str
    archive_start: datetime
    archive_end: datetime
    row_count: int
    coverage: float
    gap_pct: float
    data_fingerprint: str
    source_reference: str

    def __post_init__(self) -> None:
        for name in ("dataset_id", "dataset_version", "event_type", "source_reference"):
            object.__setattr__(self, name, _required(getattr(self, name), name))
        object.__setattr__(self, "archive_start", _utc(self.archive_start, "archive_start"))
        object.__setattr__(self, "archive_end", _utc(self.archive_end, "archive_end"))
        if self.archive_end < self.archive_start:
            raise ValueError("archive_end cannot precede archive_start.")
        if self.row_count < 0:
            raise ValueError("row_count cannot be negative.")
        if not 0 <= self.coverage <= 1:
            raise ValueError("coverage must be within [0, 1].")
        if not 0 <= self.gap_pct <= 100:
            raise ValueError("gap_pct must be within [0, 100].")
        object.__setattr__(
            self,
            "data_fingerprint",
            _sha256(self.data_fingerprint, "data_fingerprint"),
        )


@dataclass(frozen=True)
class Phase4BDataAccumulationEvidence:
    """Fingerprint-bound facts allowed into Phase 4B Evolution memory."""

    recorded_at: datetime
    symbols: tuple[str, ...]
    timeframes: tuple[str, ...]
    retention_facts: tuple[SourceRetentionFact, ...]
    archive_datasets: tuple[ArchiveDatasetFact, ...]
    evidence_artifact_path: Path
    evidence_artifact_sha256: str
    code_version: str
    limitations: tuple[str, ...]
    requirements: DataAccumulationRequirements = field(
        default_factory=DataAccumulationRequirements
    )
    risk_engine_configuration_reference: str = PROTECTED_CONSTITUTION.version
    hypothesis_id: str = PHASE4B_HYPOTHESIS_ID
    experiment_id: str = PHASE4B_EXPERIMENT_ID
    gate_set_id: str = PHASE4B_GATE_SET_ID
    baseline_version: str = PHASE4B_BASELINE_VERSION
    candidate_version: str = PHASE4B_CANDIDATE_VERSION
    feature_version: str = PHASE4B_FEATURE_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "recorded_at", _utc(self.recorded_at, "recorded_at"))
        object.__setattr__(
            self,
            "symbols",
            tuple(_required(symbol, "symbol").upper() for symbol in self.symbols),
        )
        object.__setattr__(
            self,
            "timeframes",
            tuple(_required(value, "timeframe") for value in self.timeframes),
        )
        if not self.symbols or not self.timeframes:
            raise ValueError("Phase 4B evidence requires symbols and timeframes.")
        if len(set(self.symbols)) != len(self.symbols):
            raise ValueError("Phase 4B symbols must be unique.")
        if len(set(self.timeframes)) != len(self.timeframes):
            raise ValueError("Phase 4B timeframes must be unique.")
        if not self.retention_facts:
            raise ValueError("Phase 4B evidence requires source-retention facts.")
        if len({fact.source_id for fact in self.retention_facts}) != len(
            self.retention_facts
        ):
            raise ValueError("Source-retention fact IDs must be unique.")
        if not self.archive_datasets:
            raise ValueError("Phase 4B evidence requires at least one archive dataset.")
        if len({item.dataset_id for item in self.archive_datasets}) != len(
            self.archive_datasets
        ):
            raise ValueError("Archive dataset IDs must be unique.")
        latest_evidence = max(
            [fact.verified_at for fact in self.retention_facts]
            + [item.archive_end for item in self.archive_datasets]
        )
        if self.recorded_at < latest_evidence:
            raise ValueError("recorded_at cannot predate retained source/archive evidence.")
        object.__setattr__(
            self, "evidence_artifact_path", Path(self.evidence_artifact_path)
        )
        object.__setattr__(
            self,
            "evidence_artifact_sha256",
            _sha256(self.evidence_artifact_sha256, "evidence_artifact_sha256"),
        )
        for name in (
            "code_version",
            "risk_engine_configuration_reference",
            "hypothesis_id",
            "experiment_id",
            "gate_set_id",
            "baseline_version",
            "candidate_version",
            "feature_version",
        ):
            object.__setattr__(self, name, _required(getattr(self, name), name))
        if self.risk_engine_configuration_reference != PROTECTED_CONSTITUTION.version:
            raise ValueError(
                "Phase 4B must reference the current Protected Constitution version "
                f"{PROTECTED_CONSTITUTION.version!r}."
            )
        if self.feature_version != PHASE4B_FEATURE_VERSION:
            raise ValueError(
                f"Phase 4B feature version must remain {PHASE4B_FEATURE_VERSION!r}."
            )
        if not self.limitations:
            raise ValueError("Phase 4B evidence must disclose limitations.")
        object.__setattr__(
            self,
            "limitations",
            tuple(_required(value, "limitation") for value in self.limitations),
        )

    @property
    def archive_start(self) -> datetime:
        return min(item.archive_start for item in self.archive_datasets)


@dataclass(frozen=True)
class Phase4BPlanRegistration:
    experiment: Experiment
    gate_set: PromotionGateSet
    hypothesis: Hypothesis
    observations: tuple[Observation, ...]
    evidence_artifact_sha256: str
    created_records: int = field(compare=False)


def _verify_evidence_artifact(evidence: Phase4BDataAccumulationEvidence) -> Path:
    path = evidence.evidence_artifact_path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Phase 4B evidence artifact is not a file: {path}")
    payload = path.read_bytes()
    if not payload:
        raise ValueError("Phase 4B evidence artifact cannot be empty.")
    if hashlib.sha256(payload).hexdigest() != evidence.evidence_artifact_sha256:
        raise ValueError(
            "Phase 4B evidence artifact fingerprint mismatch; no Evolution records were written."
        )
    return path


def _retention_observation(
    evidence: Phase4BDataAccumulationEvidence, artifact_path: Path
) -> Observation:
    facts = {
        fact.source_id: {
            "event_type": fact.event_type,
            "endpoint_or_stream": fact.endpoint_or_stream,
            "retention_description": fact.retention_description,
            "retention_limit_days": fact.retention_limit_days,
            "historical_backfill_available": fact.historical_backfill_available,
            "alfred_archive_required": fact.alfred_archive_required,
            "verified_at": fact.verified_at.isoformat(),
            "source_reference": fact.source_reference,
        }
        for fact in evidence.retention_facts
    }
    return Observation(
        observation_id=PHASE4B_RETENTION_OBSERVATION_ID,
        created_at=evidence.recorded_at,
        source=str(artifact_path),
        component="DERIVATIVES_DATA",
        category="SOURCE_RETENTION_LIMITS",
        severity=Severity.HIGH,
        summary=(
            "Verified Binance public derivatives sources do not provide unlimited "
            "historical reconstruction; source-specific limits are retained as facts."
        ),
        metrics={"sources": facts, "source_count": len(facts)},
        affected_symbols=evidence.symbols,
        evidence=tuple(
            f"{fact.source_id}: {fact.retention_description} ({fact.source_reference})"
            for fact in evidence.retention_facts
        ),
        status=RecordStatus.OPEN,
    )


def _archive_observation(
    evidence: Phase4BDataAccumulationEvidence, artifact_path: Path
) -> Observation:
    datasets = {
        item.dataset_id: {
            "dataset_version": item.dataset_version,
            "event_type": item.event_type,
            "archive_start": item.archive_start.isoformat(),
            "archive_end": item.archive_end.isoformat(),
            "row_count": item.row_count,
            "coverage": item.coverage,
            "gap_pct": item.gap_pct,
            "data_fingerprint": item.data_fingerprint,
            "source_reference": item.source_reference,
        }
        for item in evidence.archive_datasets
    }
    return Observation(
        observation_id=PHASE4B_ARCHIVE_OBSERVATION_ID,
        created_at=evidence.recorded_at,
        source=str(artifact_path),
        component="DERIVATIVES_ARCHIVE",
        category="ARCHIVE_BOUNDARY",
        severity=Severity.INFO,
        summary=(
            "ALFRED's available Phase 4B archive begins at "
            f"{evidence.archive_start.isoformat()}; unavailable earlier stream events "
            "are not backfilled or fabricated."
        ),
        metrics={
            "archive_start": evidence.archive_start.isoformat(),
            "dataset_count": len(datasets),
            "datasets": datasets,
        },
        affected_symbols=evidence.symbols,
        evidence=(
            "Each dataset boundary and SHA-256 fingerprint comes from the supplied "
            "immutable evidence artifact.",
        ),
        status=RecordStatus.OPEN,
    )


def _hypothesis(evidence: Phase4BDataAccumulationEvidence) -> Hypothesis:
    return Hypothesis(
        hypothesis_id=evidence.hypothesis_id,
        created_at=evidence.recorded_at,
        statement=(
            "Adding versioned point-in-time derivatives features to the technical-only "
            "Entry/Exit baseline may add out-of-sample information."
        ),
        motivation=(
            "Phase 4B archives open interest, taker flow, aggregate trades/CVD, "
            "liquidations, depth, and positioning separately from the frozen Phase 3 "
            "feature signature. No benefit is assumed before chronological evaluation."
        ),
        source_observation_ids=(
            PHASE4B_RETENTION_OBSERVATION_ID,
            PHASE4B_ARCHIVE_OBSERVATION_ID,
        ),
        source_research_ids=(),
        target_component="FEATURE_SET / DERIVATIVES_INTELLIGENCE",
        expected_effect=(
            "Measure whether derivatives-features-v1 adds calibrated, out-of-sample "
            "information beyond technical-only features."
        ),
        risk=(
            "Short retention, missing streams, asynchronous timestamps, or selection "
            "bias could create false evidence or leakage."
        ),
        primary_metrics=("log_loss", "brier_score", "calibration_error"),
        secondary_metrics=(
            "net_return",
            "profit_factor",
            "max_drawdown",
            "data_coverage",
        ),
        status=HypothesisStatus.PLANNED,
        priority_score=80.0,
    )


def _experiment_configuration(
    evidence: Phase4BDataAccumulationEvidence, artifact_path: Path
) -> dict[str, object]:
    configuration: dict[str, object] = {
        "phase": "PHASE_4B_DERIVATIVES_INTELLIGENCE",
        "data_status": PHASE4B_DATA_STATUS,
        "training_permitted": False,
        "comparison": {
            "baseline": "technical-only Entry/Exit",
            "candidate": "technical + derivatives-features-v1",
        },
        "data_accumulation_requirements": asdict(evidence.requirements),
        "source_retention_fact_ids": tuple(
            fact.source_id for fact in evidence.retention_facts
        ),
        "archive_dataset_ids": tuple(
            item.dataset_id for item in evidence.archive_datasets
        ),
        "archive_start": evidence.archive_start.isoformat(),
        "evidence_artifact": str(artifact_path),
        "evidence_artifact_sha256": evidence.evidence_artifact_sha256,
        "code_version": evidence.code_version,
        "risk_engine_configuration_reference": (
            evidence.risk_engine_configuration_reference
        ),
        "limitations": evidence.limitations,
    }
    validate_experiment_configuration(configuration)
    return configuration


def _experiment(
    evidence: Phase4BDataAccumulationEvidence, artifact_path: Path
) -> Experiment:
    return Experiment(
        experiment_id=evidence.experiment_id,
        hypothesis_id=evidence.hypothesis_id,
        created_at=evidence.recorded_at,
        target_component="FEATURE_SET / DERIVATIVES_INTELLIGENCE",
        baseline_version=evidence.baseline_version,
        candidate_version=evidence.candidate_version,
        status=ExperimentStatus.PLANNED,
        symbols=evidence.symbols,
        timeframes=evidence.timeframes,
        train_period=PHASE4B_NO_TRAINING_PERIOD,
        calibration_period=PHASE4B_NO_TRAINING_PERIOD,
        validation_period=PHASE4B_NO_TRAINING_PERIOD,
        untouched_test_period=PHASE4B_NO_UNTOUCHED_TEST,
        feature_version=evidence.feature_version,
        label_version="NOT_DEFINED_DATA_ACCUMULATION_ONLY",
        model_version="NOT_TRAINED",
        configuration=_experiment_configuration(evidence, artifact_path),
        primary_metrics=("log_loss", "brier_score", "calibration_error"),
        secondary_metrics=(
            "net_return",
            "profit_factor",
            "max_drawdown",
            "data_coverage",
        ),
        promotion_gate_set_id=evidence.gate_set_id,
        created_by=AuditActor.HUMAN.value,
        change_level=ChangeLevel.LEVEL_B_SANDBOX_EXPERIMENT,
    )


def _gate_set(evidence: Phase4BDataAccumulationEvidence) -> PromotionGateSet:
    requirements = evidence.requirements
    return PromotionGateSet(
        gate_set_id=evidence.gate_set_id,
        experiment_id=evidence.experiment_id,
        created_at=evidence.recorded_at,
        gates=(
            GateDefinition(
                "G-P4B-DAYS",
                "Minimum archive days",
                GateType.MINIMUM,
                "accumulated_days",
                float(requirements.minimum_days),
                "Chronological archive length must meet the declared non-profit data gate.",
            ),
            GateDefinition(
                "G-P4B-ROWS",
                "Minimum rows per required source",
                GateType.MINIMUM,
                "minimum_rows_across_required_sources",
                float(requirements.minimum_rows_per_required_source),
                "Every required source must meet the declared minimum sample count.",
            ),
            GateDefinition(
                "G-P4B-COVERAGE",
                "Minimum source coverage",
                GateType.MINIMUM,
                "minimum_coverage_across_required_sources",
                requirements.minimum_coverage,
                "The least-complete required source must meet the coverage floor.",
            ),
            GateDefinition(
                "G-P4B-GAPS",
                "Maximum source gap rate",
                GateType.MAXIMUM,
                "maximum_gap_pct_across_required_sources",
                requirements.maximum_gap_pct,
                "The largest required-source gap percentage must remain below the ceiling.",
            ),
            GateDefinition(
                "G-P4B-REGIMES",
                "Minimum regime diversity",
                GateType.MINIMUM,
                "observed_regime_count",
                float(requirements.minimum_regime_diversity),
                "The archive must span multiple declared market regimes before training.",
            ),
            GateDefinition(
                "G-P4B-SOURCES",
                "Required sources complete",
                GateType.MUST_PASS,
                "required_sources_complete",
                True,
                "Unavailable required sources are not treated as zero-valued features.",
            ),
            GateDefinition(
                "G-P4B-PIT",
                "Point-in-time integrity",
                GateType.MUST_PASS,
                "point_in_time_integrity",
                True,
                "Future derivatives events must not enter earlier features.",
            ),
        ),
    )


def _validate_foundation(experiment: Experiment) -> None:
    if (
        experiment.status is not ExperimentStatus.PLANNED
        or experiment.manifest is not None
        or experiment.manifest_frozen_at is not None
        or experiment.untouched_test_opened_at is not None
        or experiment.untouched_candidate_id is not None
    ):
        raise ValueError(
            "E-0001 is not the original unchanged PLANNED foundation record."
        )


def _get_or_none(getter, identifier: str):
    try:
        return getter(identifier)
    except KeyError:
        return None


def register_phase4b_data_accumulation(
    memory: EvolutionMemory,
    evidence: Phase4BDataAccumulationEvidence,
    *,
    actor: AuditActor = AuditActor.HUMAN,
) -> Phase4BPlanRegistration:
    """Persist factual evidence and a PLANNED experiment, never promotion state."""

    artifact_path = _verify_evidence_artifact(evidence)
    foundation_before = memory.get_experiment(FOUNDATION_EXPERIMENT_ID)
    _validate_foundation(foundation_before)
    phase4a_before = _get_or_none(memory.get_experiment, PHASE4A_EXPERIMENT_ID)
    decisions_before = memory.list_promotion_decisions()
    history_before = memory.list_champion_history()
    candidates_before = memory.list_candidates()

    expected_observations = (
        _retention_observation(evidence, artifact_path),
        _archive_observation(evidence, artifact_path),
    )
    expected_hypothesis = _hypothesis(evidence)
    expected_experiment = _experiment(evidence, artifact_path)
    expected_gate_set = _gate_set(evidence)

    # Validate every reused identity before the first write. Identical evidence
    # is idempotent; changed evidence must use a new version/record identity.
    for expected in expected_observations:
        existing = _get_or_none(memory.get_observation, expected.observation_id)
        if existing is not None and existing != expected:
            raise ValueError(
                f"Observation ID {expected.observation_id!r} already contains different evidence."
            )
    existing_hypothesis = _get_or_none(memory.get_hypothesis, evidence.hypothesis_id)
    if existing_hypothesis is not None and existing_hypothesis != expected_hypothesis:
        raise ValueError(
            f"Hypothesis ID {evidence.hypothesis_id!r} already has a different contract."
        )
    existing_experiment = _get_or_none(memory.get_experiment, evidence.experiment_id)
    if existing_experiment is not None and existing_experiment != expected_experiment:
        raise ValueError(
            f"Experiment ID {evidence.experiment_id!r} already has a different contract."
        )
    existing_gates = _get_or_none(memory.get_gate_set, evidence.gate_set_id)
    if existing_gates is not None and existing_gates != expected_gate_set:
        raise ValueError(
            f"Gate set ID {evidence.gate_set_id!r} already has a different contract."
        )
    if any(
        event.event_type is AuditEventType.UNTOUCHED_TEST_OPENED
        and event.entity_id == evidence.experiment_id
        for event in memory.list_audit_events()
    ):
        raise ValueError("Phase 4B data accumulation cannot have untouched-test history.")
    if any(
        decision.experiment_id == evidence.experiment_id
        for decision in memory.list_promotion_decisions()
    ):
        raise ValueError("Phase 4B data accumulation cannot have promotion decisions.")
    if any(
        item.experiment_id == evidence.experiment_id
        for item in memory.list_champion_history()
    ):
        raise ValueError("Phase 4B data accumulation cannot have champion history.")

    created = 0
    stored_observations: list[Observation] = []
    for observation in expected_observations:
        existing = _get_or_none(memory.get_observation, observation.observation_id)
        if existing is None:
            persist_observation(
                memory,
                observation,
                actor=actor,
                reason=(
                    "Factual Phase 4B source-retention/archive evidence recorded "
                    "without a performance conclusion."
                ),
                if_absent=True,
            )
            created += 1
        stored_observations.append(memory.get_observation(observation.observation_id))

    if existing_hypothesis is None:
        persist_hypothesis(
            memory,
            expected_hypothesis,
            actor=actor,
            reason=(
                "Phase 4B technical-only versus derivatives-features-v1 hypothesis "
                "planned only after factual data-availability evidence was stored."
            ),
            if_absent=True,
        )
        created += 1
    if existing_experiment is None:
        ExperimentService(memory).create(expected_experiment, actor=actor)
        created += 1
    if existing_gates is None:
        PromotionGateEngine(memory).create(expected_gate_set)
        created += 1

    # Fail if this registration changed anything outside the records above.
    if memory.get_experiment(FOUNDATION_EXPERIMENT_ID) != foundation_before:
        raise RuntimeError("E-0001 changed during Phase 4B planning.")
    if _get_or_none(memory.get_experiment, PHASE4A_EXPERIMENT_ID) != phase4a_before:
        raise RuntimeError("E-P4A-0001 changed during Phase 4B planning.")
    if memory.list_promotion_decisions() != decisions_before:
        raise RuntimeError("Phase 4B planning changed promotion decisions.")
    if memory.list_champion_history() != history_before:
        raise RuntimeError("Phase 4B planning changed champion history.")
    if memory.list_candidates() != candidates_before:
        raise RuntimeError("Phase 4B planning created or changed a candidate artifact.")

    stored_experiment = memory.get_experiment(evidence.experiment_id)
    stored_gates = memory.get_gate_set(evidence.gate_set_id)
    if (
        stored_experiment.status is not ExperimentStatus.PLANNED
        or stored_experiment.manifest is not None
        or stored_experiment.manifest_frozen_at is not None
        or stored_experiment.untouched_test_opened_at is not None
        or stored_experiment.untouched_candidate_id is not None
        or stored_gates.frozen_at is not None
        or stored_gates.untouched_test_opened_at is not None
    ):
        raise RuntimeError("Phase 4B data plan escaped its non-promotional boundary.")

    return Phase4BPlanRegistration(
        experiment=stored_experiment,
        gate_set=stored_gates,
        hypothesis=memory.get_hypothesis(evidence.hypothesis_id),
        observations=tuple(stored_observations),
        evidence_artifact_sha256=evidence.evidence_artifact_sha256,
        created_records=created,
    )


__all__ = [
    "PHASE4B_ARCHIVE_OBSERVATION_ID",
    "PHASE4B_BASELINE_VERSION",
    "PHASE4B_CANDIDATE_VERSION",
    "PHASE4B_DATA_STATUS",
    "PHASE4B_EXPERIMENT_ID",
    "PHASE4B_FEATURE_VERSION",
    "PHASE4B_GATE_SET_ID",
    "PHASE4B_HYPOTHESIS_ID",
    "PHASE4B_RETENTION_OBSERVATION_ID",
    "ArchiveDatasetFact",
    "DataAccumulationGateStatus",
    "DataAccumulationRequirements",
    "DataAccumulationSnapshot",
    "Phase4BDataAccumulationEvidence",
    "Phase4BPlanRegistration",
    "SourceRetentionFact",
    "evaluate_data_accumulation",
    "register_phase4b_data_accumulation",
    "require_data_ready_for_training",
]
