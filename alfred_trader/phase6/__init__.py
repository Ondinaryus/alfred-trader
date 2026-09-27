"""Phase 6 research-only on-chain and narrative intelligence."""

from .contracts import (
    NarrativeRecord, OnChainRecord, Phase6Availability, Phase6Health,
    Phase6Snapshot,
)
from .features import NarrativeFeatures, build_narrative_features
from .event_study import NarrativeReaction, measure_narrative_reaction
from .ingestion import ingest_once
from .store import Phase6Store
from .adapters import DEFAULT_ADAPTERS

__all__ = [
    "NarrativeRecord", "OnChainRecord", "Phase6Availability", "Phase6Health",
    "Phase6Snapshot", "NarrativeFeatures", "build_narrative_features",
    "NarrativeReaction", "measure_narrative_reaction", "ingest_once",
    "Phase6Store", "DEFAULT_ADAPTERS",
]
