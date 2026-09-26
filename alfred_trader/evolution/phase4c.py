"""Manual, factual Evolution bridge for Phase 4C archive readiness.

This adapter may append a data-health observation.  It has no authority to
train, create a candidate, evaluate promotion gates, or alter E-P4B-0001.
"""

from __future__ import annotations

from dataclasses import dataclass

from alfred_trader.derivatives.readiness import (
    DERIVATIVES_READINESS_POLICY_VERSION,
    DerivativesDataReadinessReport,
)

from .memory import EvolutionMemory
from .models import (
    AuditActor,
    AuditEvent,
    AuditEventType,
    ExperimentStatus,
    Observation,
    Severity,
)
from .phase4b import PHASE4B_EXPERIMENT_ID


@dataclass(frozen=True)
class Phase4CObservationRegistration:
    observation: Observation
    created: bool
    experiment_id: str
    experiment_status: ExperimentStatus
    training_permitted: bool


def _forbidden_counts(memory: EvolutionMemory) -> tuple[int, ...]:
    return (
        memory.count("experiment_results"), memory.count("candidate_artifacts"),
        memory.count("promotion_decisions"), memory.count("champion_history"),
        memory.count("training_jobs"), memory.count("training_results"),
    )


def register_phase4c_data_health_observation(
    memory: EvolutionMemory,
    report: DerivativesDataReadinessReport,
    *,
    source: str | None = None,
) -> Phase4CObservationRegistration:
    """Persist an immutable report-bound observation after explicit invocation."""

    if report.policy_version != DERIVATIVES_READINESS_POLICY_VERSION:
        raise ValueError("Phase 4C observations require the current frozen readiness policy.")
    source = source or f"{DERIVATIVES_READINESS_POLICY_VERSION} operational report"
    experiment = memory.get_experiment(PHASE4B_EXPERIMENT_ID)
    if experiment.status is not ExperimentStatus.PLANNED:
        raise ValueError("E-P4B-0001 must remain PLANNED while data accumulates.")
    if experiment.configuration.get("training_permitted") is not False:
        raise ValueError("E-P4B-0001 must remain explicitly untrained.")
    before = _forbidden_counts(memory)
    observation_id = f"P4C-O-{report.fingerprint[:20].upper()}"
    failed = report.failed_reasons[:20]
    observation = Observation(
        observation_id=observation_id,
        created_at=report.evaluated_at,
        source=source,
        component="DERIVATIVES_ARCHIVE",
        category=("DATA_READINESS_CHANGE" if report.full_derivatives_ml_ready else "ARCHIVE_DATA_HEALTH"),
        severity=Severity.LOW if report.full_derivatives_ml_ready else Severity.MEDIUM,
        summary=(
            "The frozen derivatives data-readiness gates passed; training remains disabled pending a new explicit experiment."
            if report.full_derivatives_ml_ready
            else f"Derivatives data remains accumulating with {len(report.failed_reasons)} unmet readiness conditions."
        ),
        metrics={
            "experiment_id": PHASE4B_EXPERIMENT_ID,
            "policy_version": report.policy_version,
            "policy_fingerprint": report.policy_fingerprint,
            "report_fingerprint": report.fingerprint,
            "full_derivatives_ml_ready": report.full_derivatives_ml_ready,
            "observed_regime_count": report.observed_regime_count,
            "component_ready": {key.value: value for key, value in report.component_ready.items()},
            "failed_reason_count": len(report.failed_reasons),
            "training_permitted": False,
        },
        affected_symbols=tuple(sorted({value.symbol for value in report.component_results})),
        evidence=tuple(failed),
    )
    try:
        existing = memory.get_observation(observation_id)
    except KeyError:
        existing = None
    if existing is not None:
        if existing != observation:
            raise ValueError("Phase 4C observation identity collision.")
        return Phase4CObservationRegistration(
            observation, False, experiment.experiment_id,
            experiment.status, False,
        )
    with memory.transaction() as connection:
        inserted = memory.save_observation(
            observation, if_absent=True, connection=connection
        )
        if not inserted:
            raise ValueError("Concurrent Phase 4C observation identity collision.")
        audit = AuditEvent(
            audit_id=memory.next_id("A", "audit_events", connection=connection),
            timestamp=report.evaluated_at,
            event_type=AuditEventType.OBSERVATION_CREATED,
            entity_id=observation_id,
            actor=AuditActor.SYSTEM,
            reason="Factual archive-health observation linked to E-P4B-0001; no research action authorized.",
            metadata={
                "experiment_id": PHASE4B_EXPERIMENT_ID,
                "report_fingerprint": report.fingerprint,
                "training_permitted": False,
            },
        )
        memory.save_audit_event(audit, connection=connection)
    if _forbidden_counts(memory) != before:
        raise RuntimeError("Phase 4C observation unexpectedly changed governed research state.")
    unchanged = memory.get_experiment(PHASE4B_EXPERIMENT_ID)
    if unchanged != experiment:
        raise RuntimeError("Phase 4C observation mutated the frozen accumulation experiment.")
    return Phase4CObservationRegistration(
        observation, True, experiment.experiment_id, experiment.status, False
    )


__all__ = [
    "Phase4CObservationRegistration", "register_phase4c_data_health_observation",
]
