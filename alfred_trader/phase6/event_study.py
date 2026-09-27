from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from .contracts import NarrativeRecord


@dataclass(frozen=True)
class NarrativeReaction:
    record_id: str
    baseline: float | None
    reaction: float | None
    return_pct: float | None
    status: str


def measure_narrative_reaction(record: NarrativeRecord, prices, *, before=timedelta(hours=1), after=timedelta(hours=4)) -> NarrativeReaction:
    point = record.observed_at.astimezone(timezone.utc)
    values = sorted((x for x in prices if x.timestamp.tzinfo is not None and x.timestamp.utcoffset() is not None), key=lambda x: x.timestamp)
    base = [x for x in values if point - before <= x.timestamp <= point]
    future = [x for x in values if point < x.timestamp <= point + after]
    if not base or not future or base[-1].close <= 0: return NarrativeReaction(record.record_id, None, None, None, "UNAVAILABLE")
    start, end = base[-1].close, future[-1].close
    return NarrativeReaction(record.record_id, start, end, (end / start - 1) * 100, "AVAILABLE")
