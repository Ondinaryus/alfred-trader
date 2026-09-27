from __future__ import annotations

from datetime import datetime, timezone

from .contracts import DiscoverySnapshot, ScamRiskSnapshot
from .store import Phase7Store


def _as_of(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware.")
    return value.astimezone(timezone.utc)


def build_discovery_snapshot(store: Phase7Store, as_of: datetime) -> DiscoverySnapshot:
    point = _as_of(as_of)
    return DiscoverySnapshot(point, store.candidates_as_of(point), store.pools_as_of(point), store.health())


def build_scam_risk_snapshot(store: Phase7Store, as_of: datetime) -> ScamRiskSnapshot:
    point = _as_of(as_of)
    return ScamRiskSnapshot(point, store.risks_as_of(point), store.health())
