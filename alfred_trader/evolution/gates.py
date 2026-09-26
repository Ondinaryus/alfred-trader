"""Frozen, multi-criterion promotion gate evaluation."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime
from typing import Mapping

from .config import assert_training_permitted
from .memory import EvolutionMemory
from .models import (
    AuditActor,
    AuditEvent,
    AuditEventType,
    CandidateStatus,
    GateDefinition,
    GateEvaluation,
    GateType,
    PromotionDecision,
    PromotionDecisionType,
    PromotionGateSet,
    UNTOUCHED_TEST_COMPLETE,
    utc_now,
)


def _audit(memory: EvolutionMemory, event_type: AuditEventType, entity_id: str, reason: str, *, actor: AuditActor, metadata: Mapping[str, object] | None = None, connection=None) -> None:
    memory.save_audit_event(
        AuditEvent(
            audit_id=memory.next_id(
                "A", "audit_events", connection=connection
            ),
            timestamp=utc_now(),
            event_type=event_type,
            entity_id=entity_id,
            actor=actor,
            reason=reason,
            metadata=dict(metadata or {}),
        ),
        connection=connection,
    )


def evaluate_gate(
    gate: GateDefinition,
    metrics: Mapping[str, object],
    baseline_metrics: Mapping[str, object],
) -> GateEvaluation:
    observed = metrics.get(gate.metric)
    baseline = baseline_metrics.get(gate.metric)
    if gate.gate_type is GateType.INFORMATIONAL:
        return GateEvaluation(
            gate.gate_id,
            True,
            observed,
            baseline,
            "Informational gate recorded; it does not determine eligibility.",
            informational=True,
        )
    if observed is None:
        return GateEvaluation(
            gate.gate_id,
            False,
            None,
            baseline,
            f"Required metric {gate.metric!r} is missing.",
        )
    threshold = gate.threshold
    assert threshold is not None
    try:
        if gate.gate_type is GateType.MUST_PASS:
            if not isinstance(threshold, bool) or not isinstance(observed, bool):
                passed = False
                reason = "MUST_PASS gates require an actual Boolean metric and threshold."
            else:
                passed = observed is threshold
                reason = f"Required truth value was {threshold}; observed {observed}."
        elif gate.gate_type is GateType.MINIMUM:
            passed = float(observed) >= float(threshold)
            reason = f"Observed {float(observed):.6g}; minimum {float(threshold):.6g}."
        elif gate.gate_type is GateType.MAXIMUM:
            passed = float(observed) <= float(threshold)
            reason = f"Observed {float(observed):.6g}; maximum {float(threshold):.6g}."
        elif gate.gate_type is GateType.RELATIVE_TO_BASELINE:
            if baseline is None:
                return GateEvaluation(
                    gate.gate_id,
                    False,
                    observed,
                    None,
                    f"Baseline metric {gate.metric!r} is missing.",
                )
            improvement = float(observed) - float(baseline)
            required = float(threshold)
            passed = improvement >= required or math.isclose(
                improvement,
                required,
                rel_tol=1e-12,
                abs_tol=1e-12,
            )
            reason = (
                f"Candidate-minus-baseline delta {improvement:.6g}; "
                f"required at least {float(threshold):.6g}."
            )
        else:  # pragma: no cover - exhaustive enum guard
            raise ValueError(f"Unsupported gate type {gate.gate_type!r}.")
    except (TypeError, ValueError, OverflowError):
        passed = False
        reason = f"Metric {gate.metric!r} is not valid for {gate.gate_type.value}."
    return GateEvaluation(gate.gate_id, passed, observed, baseline, reason)


class PromotionGateEngine:
    def __init__(self, memory: EvolutionMemory) -> None:
        self.memory = memory

    def create(self, gate_set: PromotionGateSet) -> PromotionGateSet:
        experiment = self.memory.get_experiment(gate_set.experiment_id)
        if experiment.promotion_gate_set_id != gate_set.gate_set_id:
            raise ValueError("Gate set does not match the experiment manifest reference.")
        self.memory.save_gate_set(gate_set)
        return gate_set

    def replace_gates(
        self, gate_set_id: str, gates: tuple[GateDefinition, ...]
    ) -> PromotionGateSet:
        gate_set = self.memory.get_gate_set(gate_set_id)
        experiment = self.memory.get_experiment(gate_set.experiment_id)
        assert_training_permitted(experiment.configuration, "Promotion-gate replacement")
        if gate_set.frozen_at is not None or gate_set.untouched_test_opened_at is not None:
            raise ValueError("Frozen or opened gate definitions require a new experiment ID.")
        updated = replace(gate_set, gates=gates)
        self.memory.save_gate_set(updated)
        return updated

    def freeze(
        self,
        gate_set_id: str,
        *,
        at: datetime | None = None,
        actor: AuditActor = AuditActor.HUMAN,
    ) -> PromotionGateSet:
        gate_set = self.memory.get_gate_set(gate_set_id)
        experiment = self.memory.get_experiment(gate_set.experiment_id)
        assert_training_permitted(experiment.configuration, "Promotion-gate freezing")
        if gate_set.frozen_at is not None:
            return gate_set
        updated = replace(gate_set, frozen_at=at or utc_now())
        with self.memory.transaction() as connection:
            self.memory.save_gate_set(updated, connection=connection)
            _audit(
                self.memory,
                AuditEventType.GATES_FROZEN,
                gate_set_id,
                "Promotion gates frozen before untouched-test evaluation.",
                actor=actor,
                metadata={"experiment_id": gate_set.experiment_id},
                connection=connection,
            )
        return updated

    def evaluate(
        self,
        gate_set_id: str,
        *,
        candidate_id: str,
        metrics: Mapping[str, object],
        baseline_metrics: Mapping[str, object] | None = None,
        success_decision: PromotionDecisionType = PromotionDecisionType.ADVANCE_TO_CHALLENGER,
        actor: AuditActor = AuditActor.HUMAN,
        decision_id: str | None = None,
    ) -> PromotionDecision:
        gate_set = self.memory.get_gate_set(gate_set_id)
        experiment = self.memory.get_experiment(gate_set.experiment_id)
        assert_training_permitted(experiment.configuration, "Promotion-gate evaluation")
        if gate_set.frozen_at is None:
            raise ValueError("Promotion gates must be frozen before evaluation.")
        candidate = self.memory.get_candidate(candidate_id)
        if candidate.experiment_id != gate_set.experiment_id:
            raise ValueError("Candidate and gate set belong to different experiments.")
        evaluation_metrics = dict(metrics)
        evidence_result = None
        manifest_fingerprint = None
        if success_decision is PromotionDecisionType.PROMOTE:
            experiment = self.memory.get_experiment(gate_set.experiment_id)
            if experiment.status.value != "PROMOTION_ELIGIBLE":
                raise ValueError("Only a PROMOTION_ELIGIBLE experiment can receive PROMOTE.")
            if candidate.demonstration_only:
                raise ValueError("DEMONSTRATION_ONLY candidates can never receive PROMOTE.")
            if candidate.status in {
                CandidateStatus.RESEARCH_BASELINE,
                CandidateStatus.REJECTED,
                CandidateStatus.ARCHIVED,
                CandidateStatus.CHAMPION,
            }:
                raise ValueError(
                    f"Candidate status {candidate.status.value} is not promotion-eligible."
                )
            if (
                experiment.manifest is None
                or experiment.manifest_frozen_at is None
                or experiment.untouched_test_opened_at is None
                or gate_set.untouched_test_opened_at is None
                or experiment.untouched_test_opened_at
                != gate_set.untouched_test_opened_at
            ):
                raise ValueError(
                    "PROMOTE requires one opened untouched test against the frozen "
                    "manifest and gate set."
                )
            if experiment.untouched_candidate_id != candidate_id:
                raise ValueError(
                    "PROMOTE evidence is bound to a different pre-registered candidate."
                )
            if candidate.version != experiment.candidate_version:
                raise ValueError(
                    "Candidate version does not match the frozen experiment version."
                )
            results = tuple(
                result
                for result in self.memory.list_experiment_results()
                if result.experiment_id == experiment.experiment_id
                and result.created_at >= experiment.untouched_test_opened_at
                and result.test_status == UNTOUCHED_TEST_COMPLETE
            )
            if not results:
                raise ValueError(
                    "PROMOTE requires a persisted successful untouched result created "
                    "after the untouched test was opened."
                )
            evidence_result = results[-1]
            manifest_fingerprint = experiment.manifest.fingerprint
            for metric_name, result_value in evidence_result.metric_values().items():
                if result_value is None:
                    if metric_name in evaluation_metrics:
                        raise ValueError(
                            f"Gate metric {metric_name!r} was not recorded in the "
                            "bound untouched result."
                        )
                    evaluation_metrics.pop(metric_name, None)
                    continue
                if metric_name in evaluation_metrics:
                    supplied = evaluation_metrics[metric_name]
                    if (
                        isinstance(supplied, (int, float))
                        and not isinstance(supplied, bool)
                        and isinstance(result_value, (int, float))
                        and not isinstance(result_value, bool)
                    ):
                        matches = math.isclose(
                            float(supplied),
                            float(result_value),
                            rel_tol=1e-12,
                            abs_tol=1e-12,
                        )
                    else:
                        matches = supplied == result_value
                    if not matches:
                        raise ValueError(
                            f"Gate metric {metric_name!r} conflicts with the bound "
                            "untouched result."
                        )
                evaluation_metrics[metric_name] = result_value
        baseline = dict(baseline_metrics or {})
        evaluations = tuple(
            evaluate_gate(gate, evaluation_metrics, baseline) for gate in gate_set.gates
        )
        failed = tuple(
            item.gate_id for item in evaluations if not item.passed and not item.informational
        )
        passed = tuple(item.gate_id for item in evaluations if item.passed)
        eligible = not failed
        decision_type = success_decision if eligible else PromotionDecisionType.REJECT
        decision = PromotionDecision(
            decision_id=decision_id or self.memory.next_id("PD", "promotion_decisions"),
            candidate_id=candidate_id,
            current_champion_id=self._champion_id(candidate.component_type.value),
            experiment_id=gate_set.experiment_id,
            evaluated_at=utc_now(),
            eligible=eligible,
            decision=decision_type,
            passed_gates=passed,
            failed_gates=failed,
            reasons=tuple(item.reason for item in evaluations),
            gate_evaluations=evaluations,
            evidence_result_id=(
                evidence_result.result_id if evidence_result is not None else None
            ),
            manifest_fingerprint=manifest_fingerprint,
        )
        with self.memory.transaction() as connection:
            self.memory.save_promotion_decision(decision, connection=connection)
            _audit(
                self.memory,
                AuditEventType.GATES_EVALUATED,
                candidate_id,
                "Frozen promotion gates evaluated.",
                actor=actor,
                metadata={
                    "gate_set_id": gate_set_id,
                    "eligible": eligible,
                    "decision": decision_type.value,
                    "failed_gates": list(failed),
                    "evidence_result_id": decision.evidence_result_id,
                    "manifest_fingerprint": decision.manifest_fingerprint,
                },
                connection=connection,
            )
            if not eligible:
                _audit(
                    self.memory,
                    AuditEventType.CANDIDATE_REJECTED,
                    candidate_id,
                    "Candidate failed one or more frozen promotion gates.",
                    actor=actor,
                    metadata={"failed_gates": list(failed)},
                    connection=connection,
                )
            elif decision_type is PromotionDecisionType.PROMOTE:
                _audit(
                    self.memory,
                    AuditEventType.PROMOTION_APPROVED,
                    candidate_id,
                    "Frozen gates approved this candidate for controlled promotion.",
                    actor=actor,
                    metadata={
                        "gate_set_id": gate_set_id,
                        "decision_id": decision.decision_id,
                        "evidence_result_id": decision.evidence_result_id,
                    },
                    connection=connection,
                )
        return decision

    def _champion_id(self, component_value: str) -> str | None:
        for item in self.memory.list_component_registrations():
            if item.component_type.value == component_value and item.active:
                return item.candidate_id
        return None
