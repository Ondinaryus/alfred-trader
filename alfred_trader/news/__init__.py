"""Research-only news, event, and macro intelligence contracts."""

from .contracts import (
    AvailabilityStatus,
    EventCategory,
    EventRecord,
    Importance,
    MacroCategory,
    MacroRecord,
    SourceHealth,
    SourceReliability,
)
from .event_study import EventStudyResult, measure_event_reaction
from .ingestion import ingest_once
from .snapshots import IntelligenceSnapshot, build_snapshot
from .store import NewsMacroStore

__all__ = [
    "AvailabilityStatus", "EventCategory", "EventRecord", "Importance",
    "MacroCategory", "MacroRecord", "SourceHealth", "SourceReliability",
    "EventStudyResult", "measure_event_reaction", "IntelligenceSnapshot",
    "build_snapshot", "NewsMacroStore", "ingest_once",
]
