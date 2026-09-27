from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

from .adapters import AdapterResult, Phase6SourceUnavailable
from .contracts import Phase6Availability, Phase6Health, Phase6Reliability
from .store import Phase6Store


def ingest_once(store: Phase6Store, adapters: Iterable, *, received_at: datetime | None = None) -> dict[str, int]:
    received = received_at or datetime.now(timezone.utc)
    summary = {"sources": 0, "on_chain": 0, "narratives": 0, "unavailable": 0}
    for adapter in adapters:
        summary["sources"] += 1
        source = getattr(adapter, "source", type(adapter).__name__)
        reliability = getattr(adapter, "reliability", Phase6Reliability.UNKNOWN)
        try:
            result: AdapterResult = adapter.fetch(received_at=received)
        except Phase6SourceUnavailable as exc:
            summary["unavailable"] += 1
            store.save_health(Phase6Health(source, reliability, Phase6Availability.UNAVAILABLE, received, error=str(exc)))
            continue
        summary["on_chain"] += sum(store.save_on_chain(item) for item in result.on_chain)
        summary["narratives"] += sum(store.save_narrative(item) for item in result.narratives)
        store.save_health(result.health or Phase6Health(source, reliability, Phase6Availability.HEALTHY, received, records_seen=len(result.on_chain) + len(result.narratives)))
    return summary
