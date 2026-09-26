"""Component-specific candidate registry, promotion history, and rollback."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from typing import Mapping

from .config import assert_training_permitted
from .memory import EvolutionMemory
from .models import (
    AuditActor,
    AuditEvent,
    AuditEventType,
    CandidateArtifact,
    CandidateArtifactType,
    CandidateStatus,
    ChampionHistory,
    ComponentRegistration,
    ExperimentStatus,
    PromotionDecisionType,
    UNTOUCHED_TEST_COMPLETE,
    utc_now,
)


def _audit_event(
    memory: EvolutionMemory,
    event_type: AuditEventType,
    entity_id: str,
    reason: str,
    *,
    actor: AuditActor,
    metadata: Mapping[str, object] | None = None,
    connection=None,
) -> AuditEvent:
    return AuditEvent(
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


class ComponentRegistry:
    def __init__(self, memory: EvolutionMemory) -> None:
        self.memory = memory

    def register(
        self,
        candidate: CandidateArtifact,
        *,
        actor: AuditActor = AuditActor.HUMAN,
        historical_reference: bool = False,
    ) -> ComponentRegistration:
        if candidate.status is CandidateStatus.CHAMPION:
            raise ValueError(
                "A candidate cannot register directly as CHAMPION; use frozen gates and promote()."
            )
        if not historical_reference:
            experiment = self.memory.get_experiment(candidate.experiment_id)
            assert_training_permitted(experiment.configuration, "Candidate registration")
        registration = ComponentRegistration(
            candidate_id=candidate.candidate_id,
            component_type=candidate.component_type,
            status=candidate.status,
            version=candidate.version,
            updated_at=utc_now(),
            active=False,
        )
        with self.memory.transaction() as connection:
            self.memory.save_candidate(candidate, connection=connection)
            self.memory.save_component_registration(
                registration, connection=connection
            )
            self.memory.save_audit_event(
                _audit_event(
                    self.memory,
                    AuditEventType.CANDIDATE_REGISTERED,
                    candidate.candidate_id,
                    "Candidate registered without promotion authority.",
                    actor=actor,
                    metadata={
                        "component_type": candidate.component_type.value,
                        "status": candidate.status.value,
                        "historical_reference": historical_reference,
                        "demonstration_only": candidate.demonstration_only,
                    },
                    connection=connection,
                ),
                connection=connection,
            )
        return registration

    def list_component(
        self, component_type: CandidateArtifactType
    ) -> tuple[ComponentRegistration, ...]:
        return tuple(
            item
            for item in self.memory.list_component_registrations()
            if item.component_type is component_type
        )

    def champion(
        self, component_type: CandidateArtifactType
    ) -> ComponentRegistration | None:
        champions = [item for item in self.list_component(component_type) if item.active]
        if len(champions) > 1:
            raise RuntimeError("Component registry contains more than one active champion.")
        return champions[0] if champions else None

    def set_status(
        self,
        candidate_id: str,
        status: CandidateStatus,
        *,
        actor: AuditActor = AuditActor.HUMAN,
        reason: str,
    ) -> ComponentRegistration:
        candidate = self.memory.get_candidate(candidate_id)
        if status is CandidateStatus.CHAMPION:
            raise ValueError("Use promote() so gates and champion history cannot be bypassed.")
        existing = self._registration(candidate_id)
        updated = replace(existing, status=status, active=False, updated_at=utc_now())
        event_type = (
            AuditEventType.CANDIDATE_REJECTED
            if status is CandidateStatus.REJECTED
            else AuditEventType.CHALLENGER_CREATED
            if status is CandidateStatus.CHALLENGER
            else AuditEventType.CANDIDATE_REGISTERED
        )
        with self.memory.transaction() as connection:
            self.memory.save_component_registration(updated, connection=connection)
            self.memory.save_candidate(
                replace(candidate, status=status), connection=connection
            )
            self.memory.save_audit_event(
                _audit_event(
                    self.memory,
                    event_type,
                    candidate_id,
                    reason,
                    actor=actor,
                    metadata={"status": status.value},
                    connection=connection,
                ),
                connection=connection,
            )
        return updated

    def promote(
        self,
        candidate_id: str,
        *,
        reason: str,
        metrics: Mapping[str, object],
        actor: AuditActor = AuditActor.HUMAN,
    ) -> ChampionHistory:
        candidate = self.memory.get_candidate(candidate_id)
        experiment = self.memory.get_experiment(candidate.experiment_id)
        if experiment.status is not ExperimentStatus.PROMOTION_ELIGIBLE:
            raise ValueError("Candidate experiment is not PROMOTION_ELIGIBLE.")
        if candidate.demonstration_only:
            raise ValueError("DEMONSTRATION_ONLY candidates can never become champions.")
        if candidate.status in {
            CandidateStatus.RESEARCH_BASELINE,
            CandidateStatus.REJECTED,
            CandidateStatus.ARCHIVED,
            CandidateStatus.CHAMPION,
        }:
            raise ValueError(
                f"Candidate status {candidate.status.value} is not promotion-eligible."
            )
        gate_set = self.memory.get_gate_set(experiment.promotion_gate_set_id)
        if (
            experiment.manifest is None
            or experiment.manifest_frozen_at is None
            or gate_set.frozen_at is None
            or experiment.untouched_test_opened_at is None
            or gate_set.untouched_test_opened_at is None
            or experiment.untouched_test_opened_at
            != gate_set.untouched_test_opened_at
        ):
            raise ValueError(
                "Promotion requires the frozen manifest/gates and one opened untouched test."
            )
        if experiment.untouched_candidate_id != candidate_id:
            raise ValueError(
                "Promotion evidence is bound to a different pre-registered candidate."
            )
        if candidate.version != experiment.candidate_version:
            raise ValueError(
                "Candidate version does not match the frozen experiment version."
            )
        decisions = [
            item
            for item in self.memory.list_promotion_decisions()
            if item.candidate_id == candidate_id
        ]
        if not decisions:
            raise ValueError("Candidate has no PROMOTE decision from frozen gates.")
        latest_decision = decisions[-1]
        if not (
            latest_decision.eligible
            and latest_decision.decision is PromotionDecisionType.PROMOTE
        ):
            raise ValueError(
                "The candidate's latest gate decision is not an eligible PROMOTE."
            )
        if latest_decision.manifest_fingerprint != experiment.manifest.fingerprint:
            raise ValueError(
                "The PROMOTE decision is not bound to the current frozen manifest."
            )
        if not latest_decision.evidence_result_id:
            raise ValueError("The PROMOTE decision is not bound to an untouched result.")
        try:
            latest_result = self.memory.get_experiment_result(
                latest_decision.evidence_result_id
            )
        except KeyError as exc:
            raise ValueError("The bound untouched result is missing.") from exc
        if (
            latest_result.experiment_id != experiment.experiment_id
            or latest_result.test_status != UNTOUCHED_TEST_COMPLETE
            or latest_result.created_at < experiment.untouched_test_opened_at
        ):
            raise ValueError(
                "The bound result is not a successful post-open untouched result for "
                "this experiment."
            )
        if latest_decision.evaluated_at < latest_result.created_at:
            raise ValueError(
                "The eligible PROMOTE decision must be evaluated after the persisted "
                "untouched-test result."
            )
        old = self.champion(candidate.component_type)
        current_champion_id = old.candidate_id if old else None
        if latest_decision.current_champion_id != current_champion_id:
            raise ValueError(
                "The component champion changed after gate evaluation; re-evaluate the "
                "candidate against the current champion."
            )
        old_candidate = (
            self.memory.get_candidate(old.candidate_id) if old is not None else None
        )
        registrations = self.list_component(candidate.component_type)
        target = self._registration(candidate_id)
        if target.active or target.status is not candidate.status:
            raise ValueError("Candidate artifact and component registry state are inconsistent.")
        champion_experiment = experiment.transition(ExperimentStatus.CHAMPION)
        history = ChampionHistory(
            history_id=self.memory.next_id("CH", "champion_history"),
            component_type=candidate.component_type,
            old_champion_id=old.candidate_id if old else None,
            new_champion_id=candidate_id,
            experiment_id=candidate.experiment_id,
            timestamp=utc_now(),
            reason=reason,
            metrics=dict(metrics),
            rollback_target=old.candidate_id if old else None,
        )
        audit = _audit_event(
            self.memory,
            AuditEventType.CHAMPION_CHANGED,
            candidate_id,
            reason,
            actor=actor,
            metadata={"old_champion_id": old.candidate_id if old else None},
        )
        with self.memory.transaction() as connection:
            for registration in registrations:
                if registration.active:
                    self.memory.save_component_registration(
                        replace(
                            registration,
                            status=CandidateStatus.CHALLENGER,
                            active=False,
                            updated_at=utc_now(),
                        ),
                        connection=connection,
                    )
            self.memory.save_component_registration(
                replace(
                    target,
                    status=CandidateStatus.CHAMPION,
                    active=True,
                    updated_at=utc_now(),
                ),
                connection=connection,
            )
            self.memory.save_champion_history(history, connection=connection)
            self.memory.save_audit_event(audit, connection=connection)
            self.memory.save_experiment(
                champion_experiment, connection=connection
            )
            self.memory.save_audit_event(
                _audit_event(
                    self.memory,
                    AuditEventType.EXPERIMENT_COMPLETED,
                    experiment.experiment_id,
                    "Experiment became CHAMPION through governed registry promotion.",
                    actor=actor,
                    metadata={"candidate_id": candidate_id},
                    connection=connection,
                ),
                connection=connection,
            )
            self.memory.save_candidate(
                replace(candidate, status=CandidateStatus.CHAMPION),
                connection=connection,
            )
            if old_candidate is not None:
                self.memory.save_candidate(
                    replace(old_candidate, status=CandidateStatus.CHALLENGER),
                    connection=connection,
                )
        return history

    def rollback(
        self,
        component_type: CandidateArtifactType,
        *,
        reason: str,
        actor: AuditActor = AuditActor.HUMAN,
    ) -> ChampionHistory:
        current = self.champion(component_type)
        if current is None:
            raise ValueError("Component has no active champion to roll back.")
        histories = [
            item
            for item in self.memory.list_champion_history()
            if item.component_type is component_type
            and item.new_champion_id == current.candidate_id
            and item.rollback_target
        ]
        if not histories:
            raise ValueError("No prior champion is available as a rollback target.")
        source = histories[-1]
        target = self._registration(str(source.rollback_target))
        current_candidate = self.memory.get_candidate(current.candidate_id)
        target_candidate = self.memory.get_candidate(target.candidate_id)
        history = ChampionHistory(
            history_id=self.memory.next_id("CH", "champion_history"),
            component_type=component_type,
            old_champion_id=current.candidate_id,
            new_champion_id=target.candidate_id,
            experiment_id=source.experiment_id,
            timestamp=utc_now(),
            reason=reason,
            metrics={},
            rollback_target=current.candidate_id,
            rolled_back_from_history_id=source.history_id,
        )
        audit = _audit_event(
            self.memory,
            AuditEventType.ROLLBACK,
            target.candidate_id,
            reason,
            actor=actor,
            metadata={
                "rolled_back_candidate": current.candidate_id,
                "source_history_id": source.history_id,
            },
        )
        with self.memory.transaction() as connection:
            self.memory.save_component_registration(
                replace(current, status=CandidateStatus.CHALLENGER, active=False, updated_at=utc_now()),
                connection=connection,
            )
            self.memory.save_component_registration(
                replace(target, status=CandidateStatus.CHAMPION, active=True, updated_at=utc_now()),
                connection=connection,
            )
            self.memory.save_champion_history(history, connection=connection)
            self.memory.save_audit_event(audit, connection=connection)
            self.memory.save_candidate(
                replace(current_candidate, status=CandidateStatus.CHALLENGER),
                connection=connection,
            )
            self.memory.save_candidate(
                replace(target_candidate, status=CandidateStatus.CHAMPION),
                connection=connection,
            )
        return history

    def _registration(self, candidate_id: str) -> ComponentRegistration:
        for item in self.memory.list_component_registrations():
            if item.candidate_id == candidate_id:
                return item
        raise KeyError(f"Candidate {candidate_id!r} is not in the component registry.")


@dataclass(frozen=True)
class ExperimentCategoryStatistics:
    category: str
    experiment_count: int
    promoted_count: int
    rejected_count: int
    promotion_rate: float
    average_metric_improvements: Mapping[str, float]
    rejection_reasons: tuple[tuple[str, int], ...]


def aggregate_experiment_categories(
    memory: EvolutionMemory,
) -> tuple[ExperimentCategoryStatistics, ...]:
    experiments = memory.list_experiments()
    decisions = memory.list_promotion_decisions()
    results = memory.list_experiment_results()
    by_category: dict[str, list[object]] = defaultdict(list)
    for experiment in experiments:
        by_category[experiment.target_component.lower()].append(experiment)
    output: list[ExperimentCategoryStatistics] = []
    for category, values in sorted(by_category.items()):
        ids = {item.experiment_id for item in values}
        category_decisions = [item for item in decisions if item.experiment_id in ids]
        latest_by_experiment = {
            item.experiment_id: item for item in category_decisions
        }
        final_decisions = tuple(latest_by_experiment.values())
        promoted = sum(
            item.decision is PromotionDecisionType.PROMOTE
            for item in final_decisions
        )
        rejected = sum(
            item.decision is PromotionDecisionType.REJECT
            for item in final_decisions
        )
        reasons = Counter(
            reason
            for item in final_decisions
            if item.decision is PromotionDecisionType.REJECT
            for reason in item.reasons
        )
        improvements: dict[str, list[float]] = defaultdict(list)
        for result in results:
            if result.experiment_id not in ids:
                continue
            raw = result.symbol_results.get("metric_improvements", {})
            if isinstance(raw, Mapping):
                for name, value in raw.items():
                    if isinstance(value, (int, float)):
                        improvements[str(name)].append(float(value))
        averages = {
            name: sum(numbers) / len(numbers) for name, numbers in improvements.items()
        }
        output.append(
            ExperimentCategoryStatistics(
                category=category,
                experiment_count=len(values),
                promoted_count=promoted,
                rejected_count=rejected,
                promotion_rate=promoted / len(values) if values else 0.0,
                average_metric_improvements=averages,
                rejection_reasons=tuple(sorted(reasons.items())),
            )
        )
    return tuple(output)
