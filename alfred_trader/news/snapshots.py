"""Leakage-safe point-in-time snapshots for future research consumers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from .contracts import EventRecord, MacroRecord, SourceHealth
from .store import NewsMacroStore


@dataclass(frozen=True)
class IntelligenceSnapshot:
    as_of: datetime
    events: tuple[EventRecord, ...]
    macro: tuple[MacroRecord, ...]
    source_health: tuple[SourceHealth, ...]
    schema_version: str = "phase5-snapshot-v1"

    @property
    def available_event_count(self) -> int:
        return len(self.events)


def build_snapshot(store: NewsMacroStore, as_of: datetime) -> IntelligenceSnapshot:
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware.")
    point = as_of.astimezone(timezone.utc)
    return IntelligenceSnapshot(
        point,
        tuple(event for event in store.events_as_of(point) if event.available_as_of(point)),
        tuple(record for record in store.macro_as_of(point) if record.available_as_of(point)),
        store.health(),
    )
