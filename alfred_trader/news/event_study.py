"""Descriptive event-study tooling with explicit no-look-ahead boundaries."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Protocol

from .contracts import EventRecord


class PricePoint(Protocol):
    timestamp: datetime
    close: float


@dataclass(frozen=True)
class EventStudyResult:
    event_id: str
    event_time: datetime
    baseline_time: datetime | None
    reaction_time: datetime | None
    baseline_close: float | None
    reaction_close: float | None
    return_pct: float | None
    status: str


def measure_event_reaction(event: EventRecord, prices: Iterable[PricePoint], *, before: timedelta = timedelta(hours=1), after: timedelta = timedelta(hours=4)) -> EventStudyResult:
    event_time = event.effective_at or event.published_at
    if event_time.tzinfo is None or event_time.utcoffset() is None:
        raise ValueError("Event timestamps must be timezone-aware.")
    event_time = event_time.astimezone(timezone.utc)
    values = sorted(
        (
            item for item in prices
            if item.timestamp.tzinfo is not None and item.timestamp.utcoffset() is not None
        ),
        key=lambda item: item.timestamp,
    )
    baseline = [item for item in values if event_time - before <= item.timestamp <= event_time]
    reaction = [item for item in values if event_time < item.timestamp <= event_time + after]
    if not baseline or not reaction:
        return EventStudyResult(event.event_id, event_time, None, None, None, None, None, "UNAVAILABLE")
    first, last = baseline[-1], reaction[-1]
    if first.close <= 0:
        return EventStudyResult(event.event_id, event_time, first.timestamp, last.timestamp, first.close, last.close, None, "INVALID_PRICE")
    return EventStudyResult(event.event_id, event_time, first.timestamp, last.timestamp, first.close, last.close, (last.close / first.close - 1) * 100, "AVAILABLE")
