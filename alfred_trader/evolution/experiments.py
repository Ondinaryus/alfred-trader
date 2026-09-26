"""Controlled experiment lifecycle and immutable-manifest operations."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Mapping

from .config import assert_training_permitted, validate_experiment_configuration
from .memory import EvolutionMemory
from .models import (
    AuditActor,
    AuditEvent,
    AuditEventType,
    CandidateStatus,
    Experiment,
    ExperimentManifest,
    ExperimentResult,
    ExperimentStatus,
    UNTOUCHED_TEST_COMPLETE,
    utc_now,
)


def _audit(
    memory: EvolutionMemory,
    event_type: AuditEventType,
    entity_id: str,
    reason: str,
    *,
    actor: AuditActor,
    metadata: Mapping[str, object] | None = None,
    connection=None,
) -> AuditEvent:
    event = AuditEvent(
        audit_id=memory.next_id(
            "A", "audit_events", connection=connection
        ),
        timestamp=utc_now(),
        event_type=event_type,
        entity_id=entity_id,
        actor=actor,
        reason=reason,
        metadata=dict(metadata or {}),
    )
    memory.save_audit_event(event, connection=connection)
    return event


class ExperimentService:
    def __init__(self, memory: EvolutionMemory) -> None:
        self.memory = memory

    def create(
        self,
        experiment: Experiment,
        *,
        actor: AuditActor = AuditActor.HUMAN,
    ) -> Experiment:
        if experiment.status not in {
            ExperimentStatus.IDEA,
            ExperimentStatus.PLANNED,
        }:
            raise ValueError(
                "New experiments must begin in IDEA or PLANNED; advanced lifecycle "
                "states require validated transitions."
            )
        try:
            self.memory.get_experiment(experiment.experiment_id)
        except KeyError:
            pass
        else:
            raise FileExistsError(
                f"Experiment {experiment.experiment_id!r} already exists; material "
                "changes require a new experiment ID."
            )
        validate_experiment_configuration(experiment.configuration)
        if experiment.manifest is not None:
            validate_experiment_configuration(experiment.manifest.model_configuration)
        self.memory.get_hypothesis(experiment.hypothesis_id)
        with self.memory.transaction() as connection:
            self.memory.save_experiment(experiment, connection=connection)
            _audit(
                self.memory,
                AuditEventType.EXPERIMENT_CREATED,
                experiment.experiment_id,
                "Experiment created under controlled Evolution lifecycle.",
                actor=actor,
                metadata={"status": experiment.status.value},
                connection=connection,
            )
        return experiment

    def attach_manifest(
        self,
        experiment_id: str,
        manifest: ExperimentManifest,
        *,
        actor: AuditActor = AuditActor.HUMAN,
    ) -> Experiment:
        experiment = self.memory.get_experiment(experiment_id)
        assert_training_permitted(experiment.configuration, "Manifest attachment")
        if experiment.manifest_frozen_at is not None:
            raise ValueError("A frozen experiment manifest cannot be changed.")
        if manifest.hypothesis_id != experiment.hypothesis_id:
            raise ValueError("Manifest hypothesis does not match its experiment.")
        if manifest.promotion_gate_set_id != experiment.promotion_gate_set_id:
            raise ValueError("Manifest gate set does not match its experiment.")
        validate_experiment_configuration(manifest.model_configuration)
        updated = replace(experiment, manifest=manifest)
        self.memory.save_experiment(updated)
        return updated

    def freeze_manifest(
        self,
        experiment_id: str,
        *,
        at: datetime | None = None,
        actor: AuditActor = AuditActor.HUMAN,
    ) -> Experiment:
        experiment = self.memory.get_experiment(experiment_id)
        assert_training_permitted(experiment.configuration, "Manifest freezing")
        if experiment.manifest is None:
            raise ValueError("Experiment manifest must exist before it can be frozen.")
        if experiment.manifest_frozen_at is not None:
            return experiment
        moment = at or utc_now()
        updated = replace(experiment, manifest_frozen_at=moment)
        with self.memory.transaction() as connection:
            self.memory.save_experiment(updated, connection=connection)
            _audit(
                self.memory,
                AuditEventType.MANIFEST_FROZEN,
                experiment_id,
                "Experiment manifest frozen before untouched evaluation.",
                actor=actor,
                metadata={"manifest_fingerprint": experiment.manifest.fingerprint},
                connection=connection,
            )
        return updated

    def transition(
        self,
        experiment_id: str,
        new_status: ExperimentStatus,
        *,
        reason: str,
        actor: AuditActor = AuditActor.HUMAN,
        at: datetime | None = None,
    ) -> Experiment:
        experiment = self.memory.get_experiment(experiment_id)
        assert_training_permitted(experiment.configuration, "Experiment advancement")
        if new_status is ExperimentStatus.CHAMPION:
            raise ValueError(
                "Use ComponentRegistry.promote() so frozen evidence, champion history, "
                "and registry state change atomically."
            )
        if new_status in {
            ExperimentStatus.RUNNING,
            ExperimentStatus.VALIDATING,
            ExperimentStatus.CHALLENGER,
            ExperimentStatus.SHADOW,
            ExperimentStatus.PROMOTION_ELIGIBLE,
            ExperimentStatus.CHAMPION,
        } and experiment.manifest_frozen_at is None:
            raise ValueError("Experiment manifest must be frozen before evaluation or advancement.")
        if new_status is ExperimentStatus.PROMOTION_ELIGIBLE:
            if (
                experiment.untouched_test_opened_at is None
                or experiment.untouched_candidate_id is None
            ):
                raise ValueError(
                    "PROMOTION_ELIGIBLE requires a candidate-bound opened untouched test."
                )
            completed_results = tuple(
                result
                for result in self.memory.list_experiment_results()
                if result.experiment_id == experiment_id
                and result.test_status == UNTOUCHED_TEST_COMPLETE
                and result.created_at >= experiment.untouched_test_opened_at
            )
            if not completed_results:
                raise ValueError(
                    "PROMOTION_ELIGIBLE requires a successful persisted untouched result."
                )
            candidate = self.memory.get_candidate(experiment.untouched_candidate_id)
            if candidate.status in {
                CandidateStatus.REJECTED,
                CandidateStatus.ARCHIVED,
                CandidateStatus.RESEARCH_BASELINE,
            }:
                raise ValueError(
                    "A terminal or historical candidate cannot become promotion-eligible."
                )
        updated = experiment.transition(new_status, at=at)
        if new_status is ExperimentStatus.RUNNING:
            event_type = AuditEventType.EXPERIMENT_STARTED
        elif new_status in {
            ExperimentStatus.REJECTED,
            ExperimentStatus.FAILED,
            ExperimentStatus.CHAMPION,
            ExperimentStatus.ARCHIVED,
        }:
            event_type = AuditEventType.EXPERIMENT_COMPLETED
        elif new_status is ExperimentStatus.CHALLENGER:
            event_type = AuditEventType.CHALLENGER_CREATED
        elif new_status is ExperimentStatus.SHADOW:
            event_type = AuditEventType.SHADOW_STARTED
        else:
            event_type = AuditEventType.EXPERIMENT_STATUS_CHANGED
        with self.memory.transaction() as connection:
            self.memory.save_experiment(updated, connection=connection)
            _audit(
                self.memory,
                event_type,
                experiment_id,
                reason,
                actor=actor,
                metadata={"from": experiment.status.value, "to": new_status.value},
                connection=connection,
            )
        return updated

    def open_untouched_test(
        self,
        experiment_id: str,
        *,
        candidate_id: str,
        at: datetime | None = None,
        actor: AuditActor = AuditActor.HUMAN,
    ) -> Experiment:
        experiment = self.memory.get_experiment(experiment_id)
        assert_training_permitted(experiment.configuration, "Untouched-test opening")
        if experiment.manifest is None or experiment.manifest_frozen_at is None:
            raise ValueError("Manifest must be persisted and frozen before untouched evaluation.")
        gates = self.memory.get_gate_set(experiment.promotion_gate_set_id)
        if gates.frozen_at is None:
            raise ValueError("Promotion gates must be frozen before untouched evaluation.")
        if experiment.status is not ExperimentStatus.VALIDATING:
            raise ValueError(
                "Untouched evaluation may open only while the experiment is VALIDATING."
            )
        if experiment.untouched_test_opened_at is not None:
            raise FileExistsError("This experiment's untouched test was already opened.")
        moment = at or utc_now()
        try:
            candidate = self.memory.get_candidate(candidate_id)
        except KeyError as exc:
            raise ValueError(
                "Candidate must be registered before untouched evaluation opens."
            ) from exc
        if candidate.experiment_id != experiment_id:
            raise ValueError("Untouched candidate belongs to another experiment.")
        if candidate.version != experiment.candidate_version:
            raise ValueError(
                "Untouched candidate version does not match the frozen experiment version."
            )
        if candidate.status is not CandidateStatus.CANDIDATE or candidate.demonstration_only:
            raise ValueError(
                "Untouched evaluation requires a registered, non-demonstration CANDIDATE."
            )
        registration = next(
            (
                item
                for item in self.memory.list_component_registrations()
                if item.candidate_id == candidate_id
            ),
            None,
        )
        if (
            registration is None
            or registration.status is not CandidateStatus.CANDIDATE
            or registration.active
            or registration.version != candidate.version
            or registration.component_type is not candidate.component_type
        ):
            raise ValueError(
                "Candidate must be registered before untouched evaluation opens."
            )
        if candidate.created_at > moment:
            raise ValueError("Candidate must exist before untouched evaluation opens.")
        updated = replace(
            experiment,
            untouched_test_opened_at=moment,
            untouched_candidate_id=candidate_id,
        )
        updated_gates = replace(gates, untouched_test_opened_at=moment)
        with self.memory.transaction() as connection:
            self.memory.save_gate_set(updated_gates, connection=connection)
            self.memory.save_experiment(updated, connection=connection)
            _audit(
                self.memory,
                AuditEventType.UNTOUCHED_TEST_OPENED,
                experiment_id,
                "Untouched test opened once against frozen manifest and gates.",
                actor=actor,
                metadata={
                    "manifest_fingerprint": experiment.manifest.fingerprint,
                    "candidate_id": candidate_id,
                    "candidate_version": candidate.version,
                },
                connection=connection,
            )
        return updated

    def record_result(
        self,
        result: ExperimentResult,
        *,
        actor: AuditActor = AuditActor.HUMAN,
    ) -> ExperimentResult:
        experiment = self.memory.get_experiment(result.experiment_id)
        assert_training_permitted(experiment.configuration, "Experiment result recording")
        if experiment.manifest_frozen_at is None:
            raise ValueError("Results cannot be attached to an unfrozen experiment.")
        if result.test_status == UNTOUCHED_TEST_COMPLETE:
            if (
                experiment.status is not ExperimentStatus.VALIDATING
                or experiment.untouched_test_opened_at is None
                or experiment.untouched_candidate_id is None
            ):
                raise ValueError(
                    "A completed untouched result requires an opened VALIDATING experiment."
                )
            if result.created_at < experiment.untouched_test_opened_at:
                raise ValueError(
                    "Untouched result creation cannot predate untouched-test opening."
                )
        with self.memory.transaction() as connection:
            self.memory.save_experiment_result(result, connection=connection)
            _audit(
                self.memory,
                AuditEventType.EXPERIMENT_COMPLETED,
                result.experiment_id,
                "Experiment result persisted; result does not imply promotion.",
                actor=actor,
                metadata={"result_id": result.result_id, "test_status": result.test_status},
                connection=connection,
            )
        return result
