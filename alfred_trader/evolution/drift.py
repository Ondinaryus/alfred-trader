"""Basic drift comparison and persistence without automatic replacement.

A drift event is an investigation signal.  This module may recommend research,
retraining, recalibration, or a challenger, but it never mutates a component
registration and never promotes or replaces a model.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from .audit import record_audit_event
from .memory import EvolutionMemory
from .models import (
    AuditActor,
    AuditEventType,
    DriftAction,
    DriftEvent,
    DriftType,
    Severity,
    utc_now,
)


@dataclass(frozen=True)
class DriftComparison:
    """Pure result of comparing one current metric with its reference."""

    reference_value: float
    current_value: float
    absolute_difference: float
    relative_difference: float | None
    absolute_threshold: float | None
    relative_threshold: float | None
    drifted: bool
    severity: Severity


def _finite(value: float, name: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite.")
    return number


def _threshold(value: float | None, name: str) -> float | None:
    if value is None:
        return None
    number = _finite(value, name)
    if number <= 0:
        raise ValueError(f"{name} must be greater than zero.")
    return number


def _severity(ratio: float, drifted: bool) -> Severity:
    if not drifted:
        return Severity.INFO
    if ratio >= 3.0:
        return Severity.CRITICAL
    if ratio >= 2.0:
        return Severity.HIGH
    if ratio >= 1.25:
        return Severity.MEDIUM
    return Severity.LOW


def compare_metric(
    reference_value: float,
    current_value: float,
    *,
    absolute_threshold: float | None = None,
    relative_threshold: float | None = None,
) -> DriftComparison:
    """Compare two finite values against one or both declared thresholds.

    Relative change uses the absolute reference as its denominator.  When the
    reference is zero, a non-zero current value exceeds any relative-only
    threshold; callers can use an absolute threshold when a domain-specific
    zero baseline needs different treatment.
    """

    reference = _finite(reference_value, "reference_value")
    current = _finite(current_value, "current_value")
    absolute_limit = _threshold(absolute_threshold, "absolute_threshold")
    relative_limit = _threshold(relative_threshold, "relative_threshold")
    if absolute_limit is None and relative_limit is None:
        raise ValueError("At least one drift threshold is required.")

    absolute_difference = abs(current - reference)
    if reference == 0:
        relative_difference = 0.0 if current == 0 else None
    else:
        relative_difference = absolute_difference / abs(reference)

    ratios: list[float] = []
    triggered = False
    if absolute_limit is not None:
        absolute_ratio = absolute_difference / absolute_limit
        ratios.append(absolute_ratio)
        triggered = triggered or absolute_difference >= absolute_limit
    if relative_limit is not None:
        if relative_difference is None:
            relative_ratio = math.inf
            relative_triggered = current != reference
        else:
            relative_ratio = relative_difference / relative_limit
            relative_triggered = relative_difference >= relative_limit
        ratios.append(relative_ratio)
        triggered = triggered or relative_triggered
    magnitude = max(ratios, default=0.0)
    return DriftComparison(
        reference_value=reference,
        current_value=current,
        absolute_difference=absolute_difference,
        relative_difference=relative_difference,
        absolute_threshold=absolute_limit,
        relative_threshold=relative_limit,
        drifted=triggered,
        severity=_severity(magnitude, triggered),
    )


def _drift_type(value: DriftType | str) -> DriftType:
    if isinstance(value, DriftType):
        return value
    try:
        return DriftType(str(value).strip().upper())
    except ValueError as exc:
        raise ValueError(f"Unknown drift type {value!r}.") from exc


def _drift_action(value: DriftAction | str) -> DriftAction:
    if isinstance(value, DriftAction):
        return value
    try:
        return DriftAction(str(value).strip().upper())
    except ValueError as exc:
        raise ValueError(f"Unknown drift action {value!r}.") from exc


def recommended_action_for(drift_type: DriftType | str) -> DriftAction:
    """Return a non-mutating research recommendation for a drift category."""

    kind = _drift_type(drift_type)
    return {
        DriftType.FEATURE_DRIFT: DriftAction.INVESTIGATE,
        DriftType.PREDICTION_DRIFT: DriftAction.INVESTIGATE,
        DriftType.CALIBRATION_DRIFT: DriftAction.RECALIBRATE,
        DriftType.PERFORMANCE_DRIFT: DriftAction.CREATE_CHALLENGER,
        DriftType.REGIME_DRIFT: DriftAction.INVESTIGATE,
        DriftType.EXECUTION_COST_DRIFT: DriftAction.INVESTIGATE,
    }[kind]


def record_drift_event(
    memory: EvolutionMemory,
    event: DriftEvent,
    *,
    actor: AuditActor | str = AuditActor.SYSTEM,
    reason: str = "Metric drift exceeded its predeclared comparison threshold.",
) -> DriftEvent:
    """Persist a drift signal and audit it; do not change component state."""

    memory.save_drift_event(event)
    record_audit_event(
        memory,
        AuditEventType.DRIFT_DETECTED,
        event.drift_id,
        reason,
        actor=actor,
        metadata={
            "component": event.component,
            "metric": event.metric,
            "drift_type": event.drift_type.value,
            "reference_value": event.reference_value,
            "current_value": event.current_value,
            "severity": event.severity.value,
            "recommended_action": event.recommended_action.value,
            "component_state_changed": False,
        },
    )
    return event


class DriftMonitor:
    """Compare declared metrics and append only threshold-exceeding events."""

    def __init__(self, memory: EvolutionMemory) -> None:
        self.memory = memory

    def evaluate(
        self,
        *,
        drift_type: DriftType | str,
        component: str,
        metric: str,
        reference_value: float,
        current_value: float,
        absolute_threshold: float | None = None,
        relative_threshold: float | None = None,
        recommended_action: DriftAction | str | None = None,
        actor: AuditActor | str = AuditActor.SYSTEM,
        detected_at: datetime | None = None,
        drift_id: str | None = None,
    ) -> DriftEvent | None:
        comparison = compare_metric(
            reference_value,
            current_value,
            absolute_threshold=absolute_threshold,
            relative_threshold=relative_threshold,
        )
        if not comparison.drifted:
            return None
        kind = _drift_type(drift_type)
        action = (
            recommended_action_for(kind)
            if recommended_action is None
            else _drift_action(recommended_action)
        )
        event = DriftEvent(
            drift_id=drift_id or self.memory.next_id("D", "drift_events"),
            detected_at=detected_at or utc_now(),
            drift_type=kind,
            component=component,
            metric=metric,
            reference_value=comparison.reference_value,
            current_value=comparison.current_value,
            severity=comparison.severity,
            recommended_action=action,
        )
        return record_drift_event(self.memory, event, actor=actor)

    compare_and_record = evaluate


def detect_drift(
    memory: EvolutionMemory,
    *,
    drift_type: DriftType | str,
    component: str,
    metric: str,
    reference_value: float,
    current_value: float,
    absolute_threshold: float | None = None,
    relative_threshold: float | None = None,
    recommended_action: DriftAction | str | None = None,
    actor: AuditActor | str = AuditActor.SYSTEM,
    detected_at: datetime | None = None,
    drift_id: str | None = None,
) -> DriftEvent | None:
    return DriftMonitor(memory).evaluate(
        drift_type=drift_type,
        component=component,
        metric=metric,
        reference_value=reference_value,
        current_value=current_value,
        absolute_threshold=absolute_threshold,
        relative_threshold=relative_threshold,
        recommended_action=recommended_action,
        actor=actor,
        detected_at=detected_at,
        drift_id=drift_id,
    )


compare_values = compare_metric
compare_and_persist_drift = detect_drift


__all__ = [
    "DriftComparison",
    "DriftMonitor",
    "compare_and_persist_drift",
    "compare_metric",
    "compare_values",
    "detect_drift",
    "recommended_action_for",
    "record_drift_event",
]
