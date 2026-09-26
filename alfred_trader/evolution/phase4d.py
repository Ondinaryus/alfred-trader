"""Factual, non-promotional Evolution observations for Phase 4D.

This bridge may record collector reliability evidence after an explicit call.
It cannot start training, create a candidate, open an untouched test, evaluate
promotion gates, or mutate the frozen Phase 4B accumulation experiment.
"""

from __future__ import annotations

from dataclasses import dataclass

from alfred_trader.derivatives.reliability import (
    COLLECTOR_RELIABILITY_POLICY_VERSION,
    CollectorReliabilityReport,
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
class Phase4DObservationRegistration:
    """Result of an explicit, idempotent infrastructure observation write."""

    observation: Observation
    created: bool
    experiment_id: str
    experiment_status: ExperimentStatus
    training_permitted: bool


def _forbidden_counts(memory: EvolutionMemory) -> tuple[int, ...]:
    """State a factual operations observation must never change."""

    return (
        memory.count("experiment_results"),
        memory.count("candidate_artifacts"),
        memory.count("promotion_decisions"),
        memory.count("champion_history"),
        memory.count("training_jobs"),
        memory.count("training_results"),
    )


def _severity(report: CollectorReliabilityReport) -> Severity:
    if report.passed:
        return Severity.LOW
    critical_checks = (
        "storage_integrity",
        "fingerprint_integrity",
        "critical_unresolved_gaps",
        "critical_alerts",
    )
    if any(report.checks.get(name) is False for name in critical_checks):
        return Severity.HIGH
    return Severity.MEDIUM


def register_phase4d_reliability_observation(
    memory: EvolutionMemory,
    report: CollectorReliabilityReport,
    *,
    source: str | None = None,
    affected_symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT"),
) -> Phase4DObservationRegistration:
    """Persist immutable reliability facts without authorizing model action.

    The report fingerprint makes this operation idempotent.  The method binds
    the observation to the existing data-accumulation experiment only so an
    auditor can trace it; that experiment must remain ``PLANNED`` and retain
    its explicit ``training_permitted=False`` boundary.
    """

    if report.policy_version != COLLECTOR_RELIABILITY_POLICY_VERSION:
        raise ValueError(
            "Phase 4D observations require collector-reliability-v1 evidence."
        )
    source = source or f"{COLLECTOR_RELIABILITY_POLICY_VERSION} operational report"
    experiment = memory.get_experiment(PHASE4B_EXPERIMENT_ID)
    if experiment.status is not ExperimentStatus.PLANNED:
        raise ValueError("E-P4B-0001 must remain PLANNED while data accumulates.")
    if experiment.configuration.get("training_permitted") is not False:
        raise ValueError("E-P4B-0001 must remain explicitly untrained.")

    symbols = tuple(sorted({str(value).strip().upper() for value in affected_symbols}))
    if not symbols or any(not value for value in symbols):
        raise ValueError("Phase 4D observations require affected symbols.")

    before = _forbidden_counts(memory)
    observation_id = f"P4D-O-{report.fingerprint[:20].upper()}"
    projection = report.growth_projection
    metrics: dict[str, object] = {
        "experiment_id": PHASE4B_EXPERIMENT_ID,
        "policy_version": report.policy_version,
        "policy_fingerprint": report.policy_fingerprint,
        "report_fingerprint": report.fingerprint,
        "collector_reliability_passed": report.passed,
        "service_uptime_pct": report.service_uptime_pct,
        "healthy_stream_pct": report.healthy_stream_pct,
        "critical_unresolved_gap_count": report.critical_unresolved_gap_count,
        "critical_alert_count": report.critical_alert_count,
        "checks": dict(report.checks),
        "training_permitted": False,
        "automatic_model_action": False,
    }
    if projection is not None:
        metrics.update(
            {
                "archive_growth_bytes_per_day": projection.bytes_per_day,
                "archive_growth_gb_30_days": projection.projected_gb_30_days,
                "archive_growth_gb_90_days": projection.projected_gb_90_days,
            }
        )
    observation = Observation(
        observation_id=observation_id,
        created_at=report.evaluated_at,
        source=source,
        component="DERIVATIVES_ARCHIVE_OPERATIONS",
        category="COLLECTOR_RELIABILITY",
        severity=_severity(report),
        summary=(
            "The frozen collector reliability gate passed; this factual record "
            "does not authorize model training or promotion."
            if report.passed
            else (
                "The frozen collector reliability gate failed with "
                f"{len(report.failed_reasons)} unmet process-integrity conditions; "
                "no model action was authorized."
            )
        ),
        metrics=metrics,
        affected_symbols=symbols,
        evidence=(
            report.failed_reasons
            if report.failed_reasons
            else (
                "All collector-reliability-v1 process-integrity checks passed.",
            )
        ),
    )

    try:
        existing = memory.get_observation(observation_id)
    except KeyError:
        existing = None
    if existing is not None:
        if existing != observation:
            raise ValueError("Phase 4D observation identity collision.")
        return Phase4DObservationRegistration(
            observation=observation,
            created=False,
            experiment_id=experiment.experiment_id,
            experiment_status=experiment.status,
            training_permitted=False,
        )

    with memory.transaction() as connection:
        inserted = memory.save_observation(
            observation, if_absent=True, connection=connection
        )
        if not inserted:
            raise ValueError("Concurrent Phase 4D observation identity collision.")
        memory.save_audit_event(
            AuditEvent(
                audit_id=memory.next_id("A", "audit_events", connection=connection),
                timestamp=report.evaluated_at,
                event_type=AuditEventType.OBSERVATION_CREATED,
                entity_id=observation_id,
                actor=AuditActor.SYSTEM,
                reason=(
                    "Factual collector-reliability observation linked to "
                    "E-P4B-0001; no research or model action authorized."
                ),
                metadata={
                    "experiment_id": PHASE4B_EXPERIMENT_ID,
                    "report_fingerprint": report.fingerprint,
                    "training_permitted": False,
                    "automatic_model_action": False,
                },
            ),
            connection=connection,
        )

    if _forbidden_counts(memory) != before:
        raise RuntimeError(
            "Phase 4D observation unexpectedly changed governed research state."
        )
    unchanged = memory.get_experiment(PHASE4B_EXPERIMENT_ID)
    if unchanged != experiment:
        raise RuntimeError(
            "Phase 4D observation mutated the frozen accumulation experiment."
        )
    return Phase4DObservationRegistration(
        observation=observation,
        created=True,
        experiment_id=experiment.experiment_id,
        experiment_status=experiment.status,
        training_permitted=False,
    )


__all__ = [
    "Phase4DObservationRegistration",
    "register_phase4d_reliability_observation",
]
