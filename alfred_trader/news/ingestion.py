"""Explicit, manually invoked ingestion orchestration for Phase 5 sources."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, Protocol

from .adapters import AdapterResult, SourceUnavailableError
from .contracts import AvailabilityStatus, SourceHealth, SourceReliability
from .store import NewsMacroStore


class NewsMacroAdapter(Protocol):
    source: str
    reliability: SourceReliability

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult: ...


def ingest_once(
    store: NewsMacroStore,
    adapters: Iterable[NewsMacroAdapter],
    *,
    received_at: datetime | None = None,
) -> dict[str, int]:
    """Fetch configured public sources once; failures become source health only.

    There is no demo-data fallback. A failed adapter cannot fabricate records
    and cannot prevent other independent sources from being attempted.
    """

    received = received_at or datetime.now(timezone.utc)
    summary = {"sources": 0, "events": 0, "macro": 0, "unavailable": 0}
    for adapter in adapters:
        summary["sources"] += 1
        source = getattr(adapter, "source", getattr(adapter, "category", "unknown"))
        reliability = getattr(adapter, "reliability", SourceReliability.STRUCTURED_PROVIDER)
        try:
            result = adapter.fetch(received_at=received)
        except SourceUnavailableError as exc:
            summary["unavailable"] += 1
            store.save_health(SourceHealth(
                str(source), reliability, AvailabilityStatus.UNAVAILABLE,
                received, error=str(exc),
            ))
            continue
        for item in result.events:
            summary["events"] += int(store.save_event(item))
        for item in result.macro:
            summary["macro"] += int(store.save_macro(item))
        store.save_health(result.health or SourceHealth(
            str(source), reliability, AvailabilityStatus.AVAILABLE,
            received, records_seen=len(result.events) + len(result.macro),
        ))
    return summary
