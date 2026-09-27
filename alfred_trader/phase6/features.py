from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from .contracts import NarrativeRecord, OnChainRecord


@dataclass(frozen=True)
class NarrativeFeatures:
    topic: str
    mentions: int
    mention_velocity: float
    source_diversity: int
    engagement_total: float
    acceleration: float


def build_narrative_features(records: tuple[NarrativeRecord, ...], *, as_of: datetime, window: timedelta = timedelta(hours=24)) -> tuple[NarrativeFeatures, ...]:
    current = [x for x in records if x.received_at <= as_of and as_of - x.observed_at <= window]
    previous = [x for x in records if x.received_at <= as_of and window < as_of - x.observed_at <= window * 2]
    topics = sorted({x.topic for x in records})
    result = []
    for topic in topics:
        now = [x for x in current if x.topic == topic]; old = [x for x in previous if x.topic == topic]
        velocity = len(now) / max(window.total_seconds() / 3600, 1)
        old_velocity = len(old) / max(window.total_seconds() / 3600, 1)
        result.append(NarrativeFeatures(topic, len(now), velocity, len({x.source for x in now}), sum(x.engagement or 0 for x in now), velocity - old_velocity))
    return tuple(result)
