"""Governed registration of completed Phase 4A known-research evidence.

This module deliberately does not execute a backtest, open an untouched test,
evaluate promotion gates, or promote a candidate.  It accepts evidence only
after a real, fingerprinted local result artifact exists and records that
evidence through the existing Evolution services.

The original ``E-0001`` planning record remains untouched.  Its narrow,
placeholder contract predates the complete Phase 4A scope, so the first exact
implementation record uses a separate versioned experiment by default.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from .audit import persist_observation
from .bootstrap import FOUNDATION_EXPERIMENT_ID, FOUNDATION_HYPOTHESIS_ID
from .config import PROTECTED_CONSTITUTION, validate_experiment_configuration
from .experiments import ExperimentService
from .gates import PromotionGateEngine
from .memory import EvolutionMemory
from .models import (
    AuditActor,
    AuditEventType,
    CandidateArtifact,
    CandidateArtifactType,
    CandidateStatus,
    ChangeLevel,
    Experiment,
    ExperimentManifest,
    ExperimentResult,
    ExperimentStatus,
    GateDefinition,
    GateType,
    Observation,
    PromotionGateSet,
    RecordStatus,
    Severity,
)
from .registry import ComponentRegistry


PHASE4A_EXPERIMENT_ID = "E-P4A-0001"
PHASE4A_GATE_SET_ID = "GS-P4A-0001"
PHASE4A_CANDIDATE_ID = "C-P4A-0001"
PHASE4A_CANDIDATE_VERSION = "perpetual-realism-foundation-v1"
PHASE4A_RESULT_ID = "R-P4A-0001"
PHASE4A_RESULT_STATUS = "PHASE4A_KNOWN_RESEARCH_COMPLETE"
PHASE4A_FEATURE_VERSION = "derivatives-feature-hooks-v1"
PHASE4A_LABEL_VERSION = "NOT_APPLICABLE_PHASE4A_INFRASTRUCTURE"
PHASE4A_BASELINE_VERSION = "baseline-a-v1-fixed-entry-fixed-sl-tp123"

_NOT_APPLICABLE_PERIOD = "NOT_APPLICABLE_PHASE4A_INFRASTRUCTURE"
_NOT_OPENED_UNTOUCHED = "NOT_OPENED_KNOWN_RESEARCH_ONLY"
_REQUIRED_INTEGRITY_CHECKS = frozenset(
    {
        "point_in_time_integrity",
        "funding_reconciliation",
        "dataset_fingerprint_integrity",
        "protected_constitution_unchanged",
        "real_trading_disabled",
    }
)
_AUTONOMOUS_ACTION_KEYS = frozenset(
    {
        "automatic_diagnostics",
        "automatic_research",
        "automatic_hypothesis_generation",
        "automatic_candidate_build",
        "automatic_training",
        "automatic_shadow",
        "automatic_promotion",
        "automatic_code_change",
        "automatic_live_trading_change",
        "open_untouched_test",
        "promote",
    }
)
_RESULT_METRIC_FIELDS = frozenset(
    {
        "net_return",
        "net_pnl",
        "trade_count",
        "win_rate",
        "profit_factor",
        "max_drawdown",
        "average_r",
        "expected_r",
        "sharpe",
        "sortino",
        "fees",
        "slippage",
        "funding",
        "turnover",
        "mfe_capture",
        "profit_giveback",
        "brier_score",
        "log_loss",
        "calibration_error",
    }
)


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _required(value: str, name: str) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise ValueError(f"{name} cannot be empty.")
    return normalized


def _sha256(value: str, name: str) -> str:
    normalized = _required(value, name).lower()
    if len(normalized) != 64 or any(character not in "0123456789abcdef" for character in normalized):
        raise ValueError(f"{name} must be a 64-character SHA-256 hexadecimal digest.")
    return normalized


def _autonomous_action_paths(configuration: Mapping[str, object]) -> tuple[str, ...]:
    """Find switches that do not belong in a record-only evidence contract."""

    found: list[str] = []

    def walk(value: object, path: str) -> None:
        if isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                walk(item, f"{path}[{index}]")
            return
        if not isinstance(value, Mapping):
            return
        for raw_key, item in value.items():
            key = str(raw_key).strip().lower()
            item_path = f"{path}.{key}" if path else key
            if key in _AUTONOMOUS_ACTION_KEYS:
                found.append(item_path)
            walk(item, item_path)

    walk(configuration, "")
    return tuple(found)


def _validate_result_metrics(
    metrics: Mapping[str, float | int | None],
) -> dict[str, float | int | None]:
    normalized = dict(metrics)
    unknown_metrics = set(normalized) - _RESULT_METRIC_FIELDS
    if unknown_metrics:
        raise ValueError(
            "Unsupported ExperimentResult metric fields: "
            + ", ".join(sorted(str(name) for name in unknown_metrics))
        )
    for name, value in normalized.items():
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"result_metrics[{name!r}] must be numeric or None.")
        if not math.isfinite(float(value)):
            raise ValueError(f"result_metrics[{name!r}] must be finite.")
    return normalized


@dataclass(frozen=True)
class Phase4ObservationFact:
    """One factual, non-causal finding produced by the completed evaluation."""

    observation_id: str
    component: str
    category: str
    severity: Severity
    summary: str
    metrics: Mapping[str, object]
    evidence: tuple[str, ...]
    affected_symbols: tuple[str, ...] = ()
    affected_regimes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("observation_id", "component", "category", "summary"):
            object.__setattr__(self, name, _required(getattr(self, name), name))
        if not self.observation_id.startswith("P4-O-"):
            raise ValueError("Phase 4 observation IDs must start with 'P4-O-'.")
        if not isinstance(self.severity, Severity):
            raise ValueError("Phase 4 observation severity must be a Severity value.")
        if not self.evidence:
            raise ValueError("A Phase 4 observation requires concrete evidence text.")
        object.__setattr__(self, "metrics", dict(self.metrics))
        object.__setattr__(
            self,
            "evidence",
            tuple(_required(value, "observation evidence") for value in self.evidence),
        )
        object.__setattr__(
            self,
            "affected_symbols",
            tuple(_required(value, "affected symbol").upper() for value in self.affected_symbols),
        )
        object.__setattr__(
            self,
            "affected_regimes",
            tuple(_required(value, "affected regime") for value in self.affected_regimes),
        )


@dataclass(frozen=True)
class Phase4KnownResearchEvidence:
    """Exact provenance required before Phase 4A evidence can enter memory."""

    recorded_at: datetime
    period_start: datetime
    period_end: datetime
    symbols: tuple[str, ...]
    timeframes: tuple[str, ...]
    dataset_versions: Mapping[str, str]
    dataset_fingerprints: Mapping[str, str]
    source_references: tuple[str, ...]
    result_artifact_path: Path
    result_artifact_sha256: str
    code_version: str
    implementation_configuration: Mapping[str, object]
    execution_cost_assumptions: Mapping[str, object]
    risk_engine_configuration_reference: str
    integrity_checks: Mapping[str, bool]
    result_metrics: Mapping[str, float | int | None]
    symbol_results: Mapping[str, object]
    observations: tuple[Phase4ObservationFact, ...]
    limitations: tuple[str, ...]
    experiment_id: str = PHASE4A_EXPERIMENT_ID
    gate_set_id: str = PHASE4A_GATE_SET_ID
    candidate_id: str = PHASE4A_CANDIDATE_ID
    candidate_version: str = PHASE4A_CANDIDATE_VERSION
    result_id: str = PHASE4A_RESULT_ID
    feature_version: str = PHASE4A_FEATURE_VERSION
    label_version: str = PHASE4A_LABEL_VERSION
    baseline_version: str = PHASE4A_BASELINE_VERSION

    def __post_init__(self) -> None:
        for name in ("recorded_at", "period_start", "period_end"):
            object.__setattr__(self, name, _utc(getattr(self, name), name))
        if self.period_end <= self.period_start:
            raise ValueError("Phase 4 known-research period_end must follow period_start.")
        if self.recorded_at < self.period_end:
            raise ValueError(
                "Completed Phase 4A evidence cannot be recorded before its research "
                "period ends."
            )
        if not self.symbols or not self.timeframes:
            raise ValueError("Phase 4 evidence requires symbols and timeframes.")
        object.__setattr__(
            self,
            "symbols",
            tuple(_required(symbol, "symbol").upper() for symbol in self.symbols),
        )
        object.__setattr__(
            self,
            "timeframes",
            tuple(_required(timeframe, "timeframe") for timeframe in self.timeframes),
        )
        if len(set(self.symbols)) != len(self.symbols):
            raise ValueError("Phase 4 evidence symbols must be unique.")
        if len(set(self.timeframes)) != len(self.timeframes):
            raise ValueError("Phase 4 evidence timeframes must be unique.")
        identifiers = (
            "experiment_id",
            "gate_set_id",
            "candidate_id",
            "candidate_version",
            "result_id",
            "feature_version",
            "label_version",
            "baseline_version",
            "code_version",
            "risk_engine_configuration_reference",
        )
        for name in identifiers:
            object.__setattr__(self, name, _required(getattr(self, name), name))
        versions = {
            _required(str(key), "dataset_version key"): _required(str(value), "dataset_version")
            for key, value in self.dataset_versions.items()
        }
        fingerprints = {
            _required(str(key), "dataset_fingerprint key"): _sha256(
                str(value), f"dataset_fingerprints[{key!r}]"
            )
            for key, value in self.dataset_fingerprints.items()
        }
        if not fingerprints or set(versions) != set(fingerprints):
            raise ValueError(
                "Dataset versions and fingerprints must be non-empty and use identical keys."
            )
        object.__setattr__(self, "dataset_versions", versions)
        object.__setattr__(self, "dataset_fingerprints", fingerprints)
        if not self.source_references:
            raise ValueError("Phase 4 evidence requires at least one public source reference.")
        object.__setattr__(
            self,
            "source_references",
            tuple(_required(value, "source_reference") for value in self.source_references),
        )
        object.__setattr__(self, "result_artifact_path", Path(self.result_artifact_path))
        object.__setattr__(
            self,
            "result_artifact_sha256",
            _sha256(self.result_artifact_sha256, "result_artifact_sha256"),
        )
        configuration = dict(self.implementation_configuration)
        costs = dict(self.execution_cost_assumptions)
        combined_configuration = {
            "implementation": configuration,
            "execution_cost_assumptions": costs,
        }
        validate_experiment_configuration(combined_configuration)
        autonomous_paths = _autonomous_action_paths(combined_configuration)
        if autonomous_paths:
            raise ValueError(
                "Phase 4A known-research evidence cannot contain autonomous-action "
                "switches: "
                + ", ".join(autonomous_paths)
            )
        object.__setattr__(self, "implementation_configuration", configuration)
        object.__setattr__(self, "execution_cost_assumptions", costs)
        if self.risk_engine_configuration_reference != PROTECTED_CONSTITUTION.version:
            raise ValueError(
                "Phase 4A evidence must reference the current Protected Constitution "
                f"version {PROTECTED_CONSTITUTION.version!r}."
            )
        checks = dict(self.integrity_checks)
        if set(checks) != _REQUIRED_INTEGRITY_CHECKS or any(
            value is not True for value in checks.values()
        ):
            raise ValueError(
                "Completed Phase 4A evidence requires every declared integrity check "
                "to be present and exactly true."
            )
        object.__setattr__(self, "integrity_checks", checks)
        object.__setattr__(
            self, "result_metrics", _validate_result_metrics(self.result_metrics)
        )
        symbol_results = dict(self.symbol_results)
        if set(symbol_results) != set(self.symbols):
            raise ValueError("symbol_results must contain exactly the declared symbols.")
        object.__setattr__(self, "symbol_results", symbol_results)
        if not self.observations:
            raise ValueError("Completed Phase 4A evidence requires at least one observation.")
        if len({item.observation_id for item in self.observations}) != len(self.observations):
            raise ValueError("Phase 4 observation IDs must be unique.")
        if not self.limitations:
            raise ValueError("Phase 4 evidence must disclose known limitations.")
        object.__setattr__(
            self,
            "limitations",
            tuple(_required(value, "limitation") for value in self.limitations),
        )

    @property
    def known_research_period(self) -> str:
        return f"{self.period_start.isoformat()}/{self.period_end.isoformat()}"


@dataclass(frozen=True)
class Phase4EvolutionRegistration:
    experiment: Experiment
    candidate: CandidateArtifact
    result: ExperimentResult
    observations: tuple[Observation, ...]
    manifest_fingerprint: str
    created_records: int = field(compare=False)


def _verify_result_artifact(evidence: Phase4KnownResearchEvidence) -> Path:
    path = evidence.result_artifact_path.resolve()
    if not path.is_file():
        raise FileNotFoundError(
            f"Phase 4 result artifact does not exist or is not a file: {path}"
        )
    payload = path.read_bytes()
    if not payload:
        raise ValueError("Phase 4 result artifact cannot be empty.")
    observed = hashlib.sha256(payload).hexdigest()
    if observed != evidence.result_artifact_sha256:
        raise ValueError(
            "Phase 4 result artifact fingerprint mismatch; no Evolution evidence was recorded."
        )
    return path


def _manifest(evidence: Phase4KnownResearchEvidence) -> ExperimentManifest:
    configuration = {
        "phase": "PHASE_4A_PERPETUAL_REALISM",
        "evaluation_kind": "KNOWN_RESEARCH_PERIOD",
        "market_type": "PERPETUAL",
        "dataset_versions": dict(evidence.dataset_versions),
        "source_references": evidence.source_references,
        "result_artifact_sha256": evidence.result_artifact_sha256,
        "implementation": dict(evidence.implementation_configuration),
    }
    return ExperimentManifest(
        hypothesis_id=FOUNDATION_HYPOTHESIS_ID,
        candidate_concept=(
            "Versioned point-in-time Binance perpetual candles, mark price, funding, "
            "isolated-margin accounting, and liquidation-safety foundation."
        ),
        baseline_version=evidence.baseline_version,
        data_periods={
            "train": _NOT_APPLICABLE_PERIOD,
            "calibration": _NOT_APPLICABLE_PERIOD,
            "validation": evidence.known_research_period,
            "untouched_test": _NOT_OPENED_UNTOUCHED,
        },
        symbols=evidence.symbols,
        timeframes=evidence.timeframes,
        feature_version=evidence.feature_version,
        label_version=evidence.label_version,
        model_configuration=configuration,
        execution_cost_assumptions=dict(evidence.execution_cost_assumptions),
        risk_engine_configuration_reference=evidence.risk_engine_configuration_reference,
        primary_metrics=(
            "point_in_time_integrity",
            "funding_reconciliation",
            "dataset_fingerprint_integrity",
        ),
        promotion_gate_set_id=evidence.gate_set_id,
        random_seed=0,
        dataset_fingerprints=dict(evidence.dataset_fingerprints),
        code_version=evidence.code_version,
        created_at=evidence.recorded_at,
    )


def _gate_set(evidence: Phase4KnownResearchEvidence) -> PromotionGateSet:
    gates = tuple(
        GateDefinition(
            gate_id=gate_id,
            name=name,
            gate_type=GateType.MUST_PASS,
            metric=metric,
            threshold=True,
            description=description,
        )
        for gate_id, name, metric, description in (
            (
                "G-P4A-PT",
                "Point-in-time integrity",
                "point_in_time_integrity",
                "No future realized funding, mark, basis, or candle data reaches a decision.",
            ),
            (
                "G-P4A-FUND",
                "Funding reconciliation",
                "funding_reconciliation",
                "Funding events reconcile to account and trade cash flows.",
            ),
            (
                "G-P4A-DATA",
                "Dataset fingerprints",
                "dataset_fingerprint_integrity",
                "Every evaluated derivatives dataset has an exact persisted fingerprint.",
            ),
            (
                "G-P4A-CONSTITUTION",
                "Protected Constitution unchanged",
                "protected_constitution_unchanged",
                "Phase 4A does not alter protected risk or safety controls.",
            ),
            (
                "G-P4A-NOLIVE",
                "Real trading disabled",
                "real_trading_disabled",
                "Only public read-only sources and simulated accounting are present.",
            ),
        )
    )
    return PromotionGateSet(
        gate_set_id=evidence.gate_set_id,
        experiment_id=evidence.experiment_id,
        created_at=evidence.recorded_at,
        gates=gates,
    )


def _experiment(
    evidence: Phase4KnownResearchEvidence, manifest: ExperimentManifest
) -> Experiment:
    return Experiment(
        experiment_id=evidence.experiment_id,
        hypothesis_id=FOUNDATION_HYPOTHESIS_ID,
        created_at=evidence.recorded_at,
        target_component="BACKTEST_DATA / DERIVATIVES_FOUNDATION",
        baseline_version=evidence.baseline_version,
        candidate_version=evidence.candidate_version,
        status=ExperimentStatus.PLANNED,
        symbols=evidence.symbols,
        timeframes=evidence.timeframes,
        train_period=_NOT_APPLICABLE_PERIOD,
        calibration_period=_NOT_APPLICABLE_PERIOD,
        validation_period=evidence.known_research_period,
        untouched_test_period=_NOT_OPENED_UNTOUCHED,
        feature_version=evidence.feature_version,
        label_version=evidence.label_version,
        model_version=evidence.candidate_version,
        configuration=dict(manifest.model_configuration),
        primary_metrics=manifest.primary_metrics,
        secondary_metrics=(
            "net_return_difference",
            "net_funding",
            "mark_to_market_max_drawdown",
            "liquidation_count",
        ),
        promotion_gate_set_id=evidence.gate_set_id,
        created_by=AuditActor.HUMAN.value,
        change_level=ChangeLevel.LEVEL_B_SANDBOX_EXPERIMENT,
    )


def _candidate(
    evidence: Phase4KnownResearchEvidence,
    manifest: ExperimentManifest,
    artifact_path: Path,
) -> CandidateArtifact:
    return CandidateArtifact(
        candidate_id=evidence.candidate_id,
        component_type=CandidateArtifactType.DERIVATIVES_FOUNDATION,
        version=evidence.candidate_version,
        parent_champion_version=None,
        experiment_id=evidence.experiment_id,
        artifact_location=str(artifact_path),
        configuration={
            "phase": "PHASE_4A_PERPETUAL_REALISM",
            "evaluation_kind": "KNOWN_RESEARCH_PERIOD",
            "manifest_fingerprint": manifest.fingerprint,
            "result_artifact_sha256": evidence.result_artifact_sha256,
            "dataset_versions": dict(evidence.dataset_versions),
            "dataset_fingerprints": dict(evidence.dataset_fingerprints),
            "code_version": evidence.code_version,
            "execution_cost_assumptions": dict(evidence.execution_cost_assumptions),
            "risk_engine_configuration_reference": (
                evidence.risk_engine_configuration_reference
            ),
        },
        created_at=evidence.recorded_at,
        status=CandidateStatus.CANDIDATE,
    )


def _result(
    evidence: Phase4KnownResearchEvidence, manifest: ExperimentManifest
) -> ExperimentResult:
    return ExperimentResult(
        result_id=evidence.result_id,
        experiment_id=evidence.experiment_id,
        created_at=evidence.recorded_at,
        test_status=PHASE4A_RESULT_STATUS,
        symbol_results=dict(evidence.symbol_results),
        regime_results={
            "evaluation_kind": "KNOWN_RESEARCH_PERIOD",
            "known_research_period": evidence.known_research_period,
            "integrity_checks": dict(evidence.integrity_checks),
            "result_artifact_sha256": evidence.result_artifact_sha256,
            "manifest_fingerprint": manifest.fingerprint,
        },
        limitations=evidence.limitations,
        **dict(evidence.result_metrics),
    )


def _observations(
    evidence: Phase4KnownResearchEvidence, artifact_path: Path
) -> tuple[Observation, ...]:
    source = str(artifact_path)
    return tuple(
        Observation(
            observation_id=fact.observation_id,
            created_at=evidence.recorded_at,
            source=source,
            component=fact.component,
            category=fact.category,
            severity=fact.severity,
            summary=fact.summary,
            metrics=dict(fact.metrics),
            affected_symbols=fact.affected_symbols or evidence.symbols,
            affected_regimes=fact.affected_regimes,
            evidence=fact.evidence,
            status=RecordStatus.OPEN,
        )
        for fact in evidence.observations
    )


def _validate_foundation_unchanged(foundation: Experiment) -> None:
    if (
        foundation.status is not ExperimentStatus.PLANNED
        or foundation.manifest is not None
        or foundation.manifest_frozen_at is not None
        or foundation.untouched_test_opened_at is not None
        or foundation.untouched_candidate_id is not None
    ):
        raise ValueError(
            "E-0001 is not the original untouched PLANNED record; Phase 4A registration "
            "refuses to rewrite or reuse it."
        )


def _validate_existing_experiment(
    existing: Experiment,
    expected: Experiment,
    manifest: ExperimentManifest,
) -> None:
    fields = (
        "hypothesis_id",
        "created_at",
        "target_component",
        "baseline_version",
        "candidate_version",
        "symbols",
        "timeframes",
        "train_period",
        "calibration_period",
        "validation_period",
        "untouched_test_period",
        "feature_version",
        "label_version",
        "model_version",
        "configuration",
        "primary_metrics",
        "secondary_metrics",
        "promotion_gate_set_id",
        "created_by",
        "change_level",
        "demonstration_only",
    )
    if any(getattr(existing, name) != getattr(expected, name) for name in fields):
        raise ValueError(
            f"Experiment ID {existing.experiment_id!r} already has a different Phase 4A contract."
        )
    if existing.manifest is not None and existing.manifest.fingerprint != manifest.fingerprint:
        raise ValueError("Existing Phase 4A manifest does not match the supplied evidence.")
    if (
        existing.manifest_frozen_at is not None
        and existing.manifest_frozen_at != expected.created_at
    ):
        raise ValueError("Existing Phase 4A manifest freeze timestamp is not reproducible.")
    if existing.untouched_test_opened_at is not None or existing.untouched_candidate_id is not None:
        raise ValueError("Known-research Phase 4A evidence must never open an untouched test.")
    if existing.started_at is not None and existing.started_at != expected.created_at:
        raise ValueError("Existing Phase 4A start timestamp is not reproducible.")
    if existing.completed_at is not None:
        raise ValueError("Known-research Phase 4A evidence must remain non-promotional.")
    if existing.status not in {
        ExperimentStatus.PLANNED,
        ExperimentStatus.BUILDING,
        ExperimentStatus.READY,
        ExperimentStatus.RUNNING,
        ExperimentStatus.VALIDATING,
    }:
        raise ValueError(
            "The Phase 4A evidence experiment has left its non-promotion lifecycle path."
        )


def register_phase4_known_research(
    memory: EvolutionMemory,
    evidence: Phase4KnownResearchEvidence,
    *,
    actor: AuditActor = AuditActor.HUMAN,
) -> Phase4EvolutionRegistration:
    """Register exact Phase 4A evidence without opening or promoting anything.

    ``bootstrap_evolution_foundation`` must already have created ``E-0001`` and
    ``H-0001``.  The helper verifies the result artifact before making any
    writes, freezes a separate exact Phase 4A manifest/gate set, advances only
    to ``VALIDATING``, persists a non-untouched result and factual observations,
    and leaves every component without an active champion.
    """

    artifact_path = _verify_result_artifact(evidence)
    foundation_before = memory.get_experiment(FOUNDATION_EXPERIMENT_ID)
    _validate_foundation_unchanged(foundation_before)
    memory.get_hypothesis(FOUNDATION_HYPOTHESIS_ID)

    manifest = _manifest(evidence)
    expected_experiment = _experiment(evidence, manifest)
    expected_gates = _gate_set(evidence)
    expected_candidate = _candidate(evidence, manifest, artifact_path)
    expected_result = _result(evidence, manifest)
    expected_observations = _observations(evidence, artifact_path)
    registry = ComponentRegistry(memory)
    champion_before = registry.champion(CandidateArtifactType.DERIVATIVES_FOUNDATION)
    decisions_before = memory.list_promotion_decisions()
    history_before = memory.list_champion_history()

    if any(
        item.experiment_id == evidence.experiment_id for item in decisions_before
    ):
        raise ValueError(
            "Known-research Phase 4A evidence cannot have a promotion decision."
        )
    if any(item.experiment_id == evidence.experiment_id for item in history_before):
        raise ValueError("Known-research Phase 4A evidence cannot have champion history.")
    if any(
        event.event_type is AuditEventType.UNTOUCHED_TEST_OPENED
        and event.entity_id == evidence.experiment_id
        for event in memory.list_audit_events()
    ):
        raise ValueError("Known-research Phase 4A evidence cannot have untouched-test history.")

    try:
        existing_experiment = memory.get_experiment(evidence.experiment_id)
    except KeyError:
        existing_experiment = None
    if existing_experiment is not None:
        _validate_existing_experiment(existing_experiment, expected_experiment, manifest)

    try:
        existing_gates = memory.get_gate_set(evidence.gate_set_id)
    except KeyError:
        existing_gates = None
    if existing_gates is not None and (
        existing_gates.experiment_id != evidence.experiment_id
        or existing_gates.created_at != evidence.recorded_at
        or existing_gates.gates != expected_gates.gates
        or (
            existing_gates.frozen_at is not None
            and existing_gates.frozen_at != evidence.recorded_at
        )
        or existing_gates.untouched_test_opened_at is not None
    ):
        raise ValueError("Existing Phase 4A gate set does not match the supplied evidence.")

    try:
        existing_candidate = memory.get_candidate(evidence.candidate_id)
    except KeyError:
        existing_candidate = None
    if existing_candidate is not None and existing_candidate != expected_candidate:
        raise ValueError("Existing Phase 4A candidate does not match the supplied evidence.")
    existing_registrations = tuple(
        item
        for item in memory.list_component_registrations()
        if item.candidate_id == evidence.candidate_id
    )
    if existing_candidate is None and existing_registrations:
        raise ValueError("Phase 4A registry entry exists without its exact candidate artifact.")
    if existing_candidate is not None and (
        len(existing_registrations) != 1
        or existing_registrations[0].component_type
        is not CandidateArtifactType.DERIVATIVES_FOUNDATION
        or existing_registrations[0].status is not CandidateStatus.CANDIDATE
        or existing_registrations[0].version != evidence.candidate_version
        or existing_registrations[0].active
    ):
        raise ValueError("Phase 4A candidate registry state is not exact and inactive.")

    try:
        existing_result = memory.get_experiment_result(evidence.result_id)
    except KeyError:
        existing_result = None
    if existing_result is not None and existing_result != expected_result:
        raise ValueError("Existing Phase 4A result does not match the supplied evidence.")

    for observation in expected_observations:
        try:
            existing_observation = memory.get_observation(observation.observation_id)
        except KeyError:
            continue
        if existing_observation != observation:
            raise ValueError(
                f"Observation ID {observation.observation_id!r} already contains different evidence."
            )

    created = 0
    experiments = ExperimentService(memory)
    gates = PromotionGateEngine(memory)

    if existing_experiment is None:
        experiments.create(expected_experiment, actor=actor)
        created += 1
    if existing_gates is None:
        gates.create(expected_gates)
        created += 1

    current = memory.get_experiment(evidence.experiment_id)
    if current.manifest is None:
        experiments.attach_manifest(evidence.experiment_id, manifest, actor=actor)
        created += 1
    elif current.manifest.fingerprint != manifest.fingerprint:
        raise ValueError("Existing Phase 4A manifest does not match the supplied evidence.")

    gate_set = memory.get_gate_set(evidence.gate_set_id)
    if gate_set.frozen_at is None:
        gates.freeze(evidence.gate_set_id, at=evidence.recorded_at, actor=actor)
        created += 1
    elif gate_set.frozen_at != evidence.recorded_at:
        raise ValueError("Existing Phase 4A gate freeze timestamp is not reproducible.")

    current = memory.get_experiment(evidence.experiment_id)
    if current.manifest_frozen_at is None:
        experiments.freeze_manifest(
            evidence.experiment_id, at=evidence.recorded_at, actor=actor
        )
        created += 1
    elif current.manifest_frozen_at != evidence.recorded_at:
        raise ValueError("Existing Phase 4A manifest freeze timestamp is not reproducible.")

    path = (
        ExperimentStatus.PLANNED,
        ExperimentStatus.BUILDING,
        ExperimentStatus.READY,
        ExperimentStatus.RUNNING,
        ExperimentStatus.VALIDATING,
    )
    current = memory.get_experiment(evidence.experiment_id)
    if current.status not in path:
        raise ValueError("Phase 4A evidence experiment is not on its governed validation path.")
    for status in path[path.index(current.status) + 1 :]:
        experiments.transition(
            evidence.experiment_id,
            status,
            reason=(
                "Phase 4A known-research evidence advanced through the governed "
                f"non-promotion lifecycle to {status.value}."
            ),
            actor=actor,
            at=evidence.recorded_at,
        )
        created += 1

    if existing_candidate is None:
        registry.register(expected_candidate, actor=actor)
        created += 1

    if existing_result is None:
        experiments.record_result(expected_result, actor=actor)
        created += 1

    stored_observations: list[Observation] = []
    for observation in expected_observations:
        try:
            stored = memory.get_observation(observation.observation_id)
        except KeyError:
            persist_observation(
                memory,
                observation,
                actor=actor,
                reason=(
                    "Factual Phase 4A known-research finding recorded after the "
                    "fingerprinted historical evaluation."
                ),
            )
            stored = memory.get_observation(observation.observation_id)
            created += 1
        stored_observations.append(stored)

    foundation_after = memory.get_experiment(FOUNDATION_EXPERIMENT_ID)
    if foundation_after != foundation_before:
        raise RuntimeError("E-0001 changed during Phase 4A evidence registration.")
    if memory.list_promotion_decisions() != decisions_before:
        raise RuntimeError("Phase 4A known-research registration changed promotion decisions.")
    if memory.list_champion_history() != history_before:
        raise RuntimeError("Phase 4A known-research registration changed champion history.")

    stored_experiment = memory.get_experiment(evidence.experiment_id)
    stored_candidate = memory.get_candidate(evidence.candidate_id)
    stored_result = memory.get_experiment_result(evidence.result_id)
    if (
        stored_experiment.status is not ExperimentStatus.VALIDATING
        or stored_experiment.untouched_test_opened_at is not None
        or stored_candidate.status is not CandidateStatus.CANDIDATE
        or registry.champion(CandidateArtifactType.DERIVATIVES_FOUNDATION)
        != champion_before
    ):
        raise RuntimeError("Phase 4A evidence escaped its non-promotion boundary.")

    return Phase4EvolutionRegistration(
        experiment=stored_experiment,
        candidate=stored_candidate,
        result=stored_result,
        observations=tuple(stored_observations),
        manifest_fingerprint=manifest.fingerprint,
        created_records=created,
    )


__all__ = [
    "PHASE4A_BASELINE_VERSION",
    "PHASE4A_CANDIDATE_ID",
    "PHASE4A_CANDIDATE_VERSION",
    "PHASE4A_EXPERIMENT_ID",
    "PHASE4A_FEATURE_VERSION",
    "PHASE4A_GATE_SET_ID",
    "PHASE4A_LABEL_VERSION",
    "PHASE4A_RESULT_ID",
    "PHASE4A_RESULT_STATUS",
    "Phase4EvolutionRegistration",
    "Phase4KnownResearchEvidence",
    "Phase4ObservationFact",
    "register_phase4_known_research",
]
