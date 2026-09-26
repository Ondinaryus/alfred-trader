"""Manually triggered, budgeted Evolution Cycle bookkeeping."""

from __future__ import annotations

from dataclasses import replace
from typing import Callable, TypeVar

from .config import EvolutionConfig
from .memory import EvolutionMemory
from .models import (
    AuditActor,
    AuditEvent,
    AuditEventType,
    EvolutionCycle,
    EvolutionCycleStatus,
    Experiment,
    ExperimentStatus,
    utc_now,
)


class ExperimentBudgetExceeded(RuntimeError):
    pass


T = TypeVar("T")


class EvolutionCycleService:
    def __init__(self, memory: EvolutionMemory, config: EvolutionConfig | None = None) -> None:
        self.memory = memory
        self.config = config or EvolutionConfig(database_path=memory.db_path)

    def start(self, *, cycle_id: str | None = None) -> EvolutionCycle:
        if self.config.automation_enabled:
            raise ValueError(
                "This foundation supports manually triggered cycles only; automation flags must remain false."
            )
        cycle = EvolutionCycle(
            cycle_id=cycle_id or self.memory.next_id("EC", "evolution_cycles"),
            started_at=utc_now(),
        )
        self.memory.save_cycle(cycle)
        self._audit(
            AuditEventType.EVOLUTION_CYCLE_STARTED,
            cycle.cycle_id,
            "Human-triggered Evolution Cycle started.",
        )
        return cycle

    def assert_can_create_experiment(self, cycle_id: str, *, target_component: str) -> None:
        cycle = self.memory.get_cycle(cycle_id)
        budget = self.config.budget
        if cycle.status is not EvolutionCycleStatus.RUNNING:
            raise ExperimentBudgetExceeded("Experiments require a running manual cycle.")
        if cycle.experiments_created >= budget.max_experiments_per_cycle:
            raise ExperimentBudgetExceeded("Maximum experiments per cycle reached.")
        active = sum(
            item.status in {
                ExperimentStatus.BUILDING,
                ExperimentStatus.READY,
                ExperimentStatus.RUNNING,
                ExperimentStatus.VALIDATING,
            }
            for item in self.memory.list_experiments()
        )
        if active >= budget.max_concurrent_experiments:
            raise ExperimentBudgetExceeded("Maximum concurrent experiments reached.")
        failed = sum(
            item.status is ExperimentStatus.FAILED
            and item.configuration.get("evolution_cycle_id") == cycle_id
            for item in self.memory.list_experiments()
        )
        if failed >= budget.max_failed_experiments_per_cycle:
            raise ExperimentBudgetExceeded("Failed-experiment budget reached.")
        candidates = sum(
            item.component_type.value == target_component
            and item.status.value not in {"REJECTED", "ARCHIVED"}
            for item in self.memory.list_candidates()
        )
        if candidates >= budget.max_candidates_per_component:
            raise ExperimentBudgetExceeded("Candidate budget for this component reached.")

    def note_experiment_created(self, cycle_id: str) -> EvolutionCycle:
        cycle = self.memory.get_cycle(cycle_id)
        if cycle.experiments_created >= self.config.budget.max_experiments_per_cycle:
            raise ExperimentBudgetExceeded("Maximum experiments per cycle reached.")
        updated = replace(cycle, experiments_created=cycle.experiments_created + 1)
        self.memory.save_cycle(updated)
        return updated

    def create_experiment(self, cycle_id: str, experiment: Experiment) -> Experiment:
        """Budgeted creation path for manually governed cycle work."""

        self.assert_can_create_experiment(
            cycle_id, target_component=experiment.target_component
        )
        configured_cycle = experiment.configuration.get("evolution_cycle_id")
        if configured_cycle not in (None, cycle_id):
            raise ValueError("Experiment is already assigned to another Evolution Cycle.")
        governed = replace(
            experiment,
            configuration={
                **dict(experiment.configuration),
                "evolution_cycle_id": cycle_id,
            },
        )
        from .experiments import ExperimentService

        created = ExperimentService(self.memory).create(governed, actor=AuditActor.HUMAN)
        self.note_experiment_created(cycle_id)
        return created

    def finish(
        self,
        cycle_id: str,
        *,
        errors: tuple[str, ...] = (),
        observations_created: int | None = None,
        hypotheses_created: int | None = None,
        experiments_created: int | None = None,
        candidates_rejected: int | None = None,
        challengers_created: int | None = None,
        candidates_promoted: int | None = None,
    ) -> EvolutionCycle:
        cycle = self.memory.get_cycle(cycle_id)
        status = (
            EvolutionCycleStatus.COMPLETED_WITH_ERRORS
            if errors
            else EvolutionCycleStatus.COMPLETED
        )
        updates = {
            "ended_at": utc_now(),
            "errors": errors,
            "status": status,
        }
        for name, value in {
            "observations_created": observations_created,
            "hypotheses_created": hypotheses_created,
            "experiments_created": experiments_created,
            "candidates_rejected": candidates_rejected,
            "challengers_created": challengers_created,
            "candidates_promoted": candidates_promoted,
        }.items():
            if value is not None:
                updates[name] = value
        updated = replace(cycle, **updates)
        self.memory.save_cycle(updated)
        self._audit(
            AuditEventType.EVOLUTION_CYCLE_COMPLETED,
            cycle_id,
            "Manual Evolution Cycle completed; no background loop was scheduled.",
            metadata={"status": status.value, "errors": list(errors)},
        )
        return updated

    def run_manual(self, callback: Callable[[EvolutionCycle], T]) -> tuple[EvolutionCycle, T | None]:
        cycle = self.start()
        try:
            result = callback(cycle)
        except Exception as exc:
            failed = self.finish(cycle.cycle_id, errors=(str(exc),))
            return failed, None
        return self.finish(cycle.cycle_id), result

    def _audit(
        self,
        event_type: AuditEventType,
        entity_id: str,
        reason: str,
        *,
        metadata: dict[str, object] | None = None,
    ) -> None:
        self.memory.save_audit_event(
            AuditEvent(
                audit_id=self.memory.next_id("A", "audit_events"),
                timestamp=utc_now(),
                event_type=event_type,
                entity_id=entity_id,
                actor=AuditActor.HUMAN,
                reason=reason,
                metadata=dict(metadata or {}),
            )
        )
