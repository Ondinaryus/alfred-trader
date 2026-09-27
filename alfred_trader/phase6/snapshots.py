from __future__ import annotations

from datetime import datetime, timezone

from .contracts import Phase6Snapshot
from .store import Phase6Store


def build_snapshot(store: Phase6Store, as_of: datetime) -> Phase6Snapshot:
    if as_of.tzinfo is None or as_of.utcoffset() is None: raise ValueError("as_of must be timezone-aware.")
    point = as_of.astimezone(timezone.utc)
    return Phase6Snapshot(point, store.on_chain_as_of(point), store.narratives_as_of(point), store.health())
