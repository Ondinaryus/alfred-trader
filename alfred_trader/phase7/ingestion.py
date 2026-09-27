from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

from .adapters import AdapterResult, Phase7SourceUnavailable
from .contracts import Availability, Reliability, SourceHealth
from .store import Phase7Store


def ingest_once(store: Phase7Store, adapters: Iterable, *, received_at: datetime | None = None) -> dict[str, int]:
    received = received_at or datetime.now(timezone.utc)
    summary = {"sources": 0, "candidates": 0, "pools": 0, "risks": 0, "unavailable": 0}
    for adapter in adapters:
        summary["sources"] += 1
        source = getattr(adapter, "source", type(adapter).__name__)
        reliability = getattr(adapter, "reliability", Reliability.UNKNOWN)
        try:
            result: AdapterResult = adapter.fetch(received_at=received)
        except Phase7SourceUnavailable as exc:
            summary["unavailable"] += 1
            store.save_health(SourceHealth(source, reliability, Availability.UNAVAILABLE, received, error=str(exc)))
            continue
        summary["candidates"] += sum(store.save_candidate(item) for item in result.candidates)
        summary["pools"] += sum(store.save_pool(item) for item in result.pools)
        summary["risks"] += sum(store.save_risk(item) for item in result.risks)
        store.save_health(result.health or SourceHealth(
            source, reliability, Availability.HEALTHY, received,
            records_seen=len(result.candidates) + len(result.pools) + len(result.risks),
        ))
    return summary
