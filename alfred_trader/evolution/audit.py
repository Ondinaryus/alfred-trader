"""Append-only audit helpers for the controlled Evolution Engine.

The helpers in this module deliberately do one small job: persist an
``AuditEvent`` next to a significant research-memory write.  They grant no
authority to promote a candidate, change a champion, or alter the Protected
Constitution.
"""

from __future__ import annotations

from datetime import datetime
from typing import Mapping

from .memory import EvolutionMemory
from .models import (
    AuditActor,
    AuditEvent,
    AuditEventType,
    Hypothesis,
    Observation,
    ResearchItem,
    utc_now,
)


def _actor(value: AuditActor | str) -> AuditActor:
    if isinstance(value, AuditActor):
        return value
    try:
        return AuditActor(str(value).strip().upper())
    except ValueError as exc:
        raise ValueError(f"Unknown Evolution audit actor {value!r}.") from exc


def _event_type(value: AuditEventType | str) -> AuditEventType:
    if isinstance(value, AuditEventType):
        return value
    try:
        return AuditEventType(str(value).strip().upper())
    except ValueError as exc:
        raise ValueError(f"Unknown Evolution audit event type {value!r}.") from exc


class AuditService:
    """Create and query append-only audit records in one Evolution store."""

    def __init__(self, memory: EvolutionMemory) -> None:
        self.memory = memory

    def record(
        self,
        event_type: AuditEventType | str,
        entity_id: str,
        reason: str,
        *,
        actor: AuditActor | str = AuditActor.SYSTEM,
        metadata: Mapping[str, object] | None = None,
        timestamp: datetime | None = None,
        audit_id: str | None = None,
        if_absent: bool = False,
    ) -> AuditEvent:
        """Append one typed event and return the exact persisted value."""

        event = AuditEvent(
            audit_id=audit_id or self.memory.next_id("A", "audit_events"),
            timestamp=timestamp or utc_now(),
            event_type=_event_type(event_type),
            entity_id=entity_id,
            actor=_actor(actor),
            reason=reason,
            metadata=dict(metadata or {}),
        )
        self.memory.save_audit_event(event, if_absent=if_absent)
        return event

    def for_entity(self, entity_id: str) -> tuple[AuditEvent, ...]:
        """Return the chronological audit trail for one entity."""

        normalized = entity_id.strip()
        if not normalized:
            raise ValueError("entity_id cannot be empty.")
        return tuple(
            event
            for event in self.memory.list_audit_events()
            if event.entity_id == normalized
        )


def record_audit_event(
    memory: EvolutionMemory,
    event_type: AuditEventType | str,
    entity_id: str,
    reason: str,
    *,
    actor: AuditActor | str = AuditActor.SYSTEM,
    metadata: Mapping[str, object] | None = None,
    timestamp: datetime | None = None,
    audit_id: str | None = None,
    if_absent: bool = False,
) -> AuditEvent:
    """Functional entry point for appending an Evolution audit event."""

    return AuditService(memory).record(
        event_type,
        entity_id,
        reason,
        actor=actor,
        metadata=metadata,
        timestamp=timestamp,
        audit_id=audit_id,
        if_absent=if_absent,
    )


def persist_observation(
    memory: EvolutionMemory,
    observation: Observation,
    *,
    actor: AuditActor | str = AuditActor.HUMAN,
    reason: str = "Factual observation added to Evolution research memory.",
    if_absent: bool = False,
) -> bool:
    """Persist an observation and audit it only when a row was inserted."""

    inserted = memory.save_observation(observation, if_absent=if_absent)
    if inserted:
        record_audit_event(
            memory,
            AuditEventType.OBSERVATION_CREATED,
            observation.observation_id,
            reason,
            actor=actor,
            metadata={
                "component": observation.component,
                "category": observation.category,
                "source": observation.source,
            },
        )
    return inserted


def persist_research_item(
    memory: EvolutionMemory,
    research_item: ResearchItem,
    *,
    actor: AuditActor | str = AuditActor.HUMAN,
    reason: str = "Research evidence added to Evolution memory as data.",
    if_absent: bool = False,
) -> bool:
    """Persist inert research evidence and append ``RESEARCH_ADDED``."""

    inserted = memory.save_research_item(research_item, if_absent=if_absent)
    if inserted:
        record_audit_event(
            memory,
            AuditEventType.RESEARCH_ADDED,
            research_item.research_id,
            reason,
            actor=actor,
            metadata={
                "topic": research_item.topic,
                "source_reference": research_item.source_reference,
                "reliability_grade": research_item.reliability_grade.value,
            },
        )
    return inserted


def persist_hypothesis(
    memory: EvolutionMemory,
    hypothesis: Hypothesis,
    *,
    actor: AuditActor | str = AuditActor.HUMAN,
    reason: str = "Testable hypothesis added to Evolution research memory.",
    if_absent: bool = False,
) -> bool:
    """Persist a hypothesis and append ``HYPOTHESIS_CREATED``."""

    inserted = memory.save_hypothesis(hypothesis, if_absent=if_absent)
    if inserted:
        record_audit_event(
            memory,
            AuditEventType.HYPOTHESIS_CREATED,
            hypothesis.hypothesis_id,
            reason,
            actor=actor,
            metadata={
                "target_component": hypothesis.target_component,
                "source_observation_ids": hypothesis.source_observation_ids,
                "source_research_ids": hypothesis.source_research_ids,
                "retry_of_hypothesis_id": hypothesis.retry_of_hypothesis_id,
                "retry_reason": hypothesis.retry_reason,
            },
        )
    return inserted


append_audit_event = record_audit_event
save_observation_with_audit = persist_observation
save_research_item_with_audit = persist_research_item
save_hypothesis_with_audit = persist_hypothesis


__all__ = [
    "AuditService",
    "append_audit_event",
    "persist_hypothesis",
    "persist_observation",
    "persist_research_item",
    "record_audit_event",
    "save_hypothesis_with_audit",
    "save_observation_with_audit",
    "save_research_item_with_audit",
]
