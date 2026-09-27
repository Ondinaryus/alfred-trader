"""Versioned point-in-time Phase 6 evidence contracts."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping

SCHEMA_VERSION = "phase6-onchain-narrative-v1"


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def fingerprint_payload(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


class Phase6Availability(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"
    STALE = "STALE"
    SOURCE_LIMITED = "SOURCE_LIMITED"


class Phase6Reliability(str, Enum):
    OFFICIAL = "OFFICIAL"
    STRUCTURED_PROVIDER = "STRUCTURED_PROVIDER"
    PUBLIC_ACTIVITY_PROXY = "PUBLIC_ACTIVITY_PROXY"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class OnChainRecord:
    record_id: str
    source: str
    provenance_url: str
    reliability: Phase6Reliability
    chain: str
    entity: str
    metric: str
    observed_at: datetime
    received_at: datetime
    value: float | None
    unit: str
    availability: Phase6Availability = Phase6Availability.HEALTHY
    raw_payload: Mapping[str, Any] = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION
    fingerprint: str = ""

    def __post_init__(self) -> None:
        received = _utc(self.received_at, "received_at")
        observed = _utc(self.observed_at, "observed_at")
        if not self.record_id.strip() or not self.source.strip() or not self.chain.strip():
            raise ValueError("On-chain identity, source, and chain are required.")
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "received_at", received)
        object.__setattr__(self, "reliability", Phase6Reliability(self.reliability))
        object.__setattr__(self, "availability", Phase6Availability(self.availability))
        if not self.fingerprint:
            object.__setattr__(self, "fingerprint", fingerprint_payload(self.raw_payload or {
                "record_id": self.record_id, "observed_at": observed.isoformat(), "value": self.value,
            }))

    def available_as_of(self, as_of: datetime) -> bool:
        return self.received_at <= _utc(as_of, "as_of")


@dataclass(frozen=True)
class NarrativeRecord:
    record_id: str
    source: str
    provenance_url: str
    reliability: Phase6Reliability
    topic: str
    title: str
    entities: tuple[str, ...]
    published_at: datetime | None
    observed_at: datetime
    received_at: datetime
    engagement: float | None = None
    sentiment: float | None = None
    spam_score: float | None = None
    bot_score: float | None = None
    availability: Phase6Availability = Phase6Availability.HEALTHY
    raw_payload: Mapping[str, Any] = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION
    fingerprint: str = ""

    def __post_init__(self) -> None:
        received = _utc(self.received_at, "received_at")
        published = None if self.published_at is None else _utc(self.published_at, "published_at")
        observed = _utc(self.observed_at, "observed_at")
        if published is not None and published > received:
            raise ValueError("published_at cannot be after received_at.")
        for name, value in (("sentiment", self.sentiment), ("spam_score", self.spam_score), ("bot_score", self.bot_score)):
            if value is not None and not 0 <= value <= 1 and name != "sentiment":
                raise ValueError(f"{name} must be between 0 and 1.")
        if self.sentiment is not None and not -1 <= self.sentiment <= 1:
            raise ValueError("sentiment must be between -1 and 1.")
        object.__setattr__(self, "published_at", published)
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "received_at", received)
        object.__setattr__(self, "entities", tuple(item.upper() for item in self.entities))
        object.__setattr__(self, "reliability", Phase6Reliability(self.reliability))
        object.__setattr__(self, "availability", Phase6Availability(self.availability))
        if not self.fingerprint:
            object.__setattr__(self, "fingerprint", fingerprint_payload(self.raw_payload or {
                "record_id": self.record_id, "topic": self.topic, "published_at": str(published),
            }))

    def available_as_of(self, as_of: datetime) -> bool:
        return self.received_at <= _utc(as_of, "as_of")


@dataclass(frozen=True)
class Phase6Health:
    source: str
    reliability: Phase6Reliability
    status: Phase6Availability
    checked_at: datetime
    records_seen: int = 0
    coverage_start: datetime | None = None
    coverage_end: datetime | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "reliability", Phase6Reliability(self.reliability))
        object.__setattr__(self, "status", Phase6Availability(self.status))
        object.__setattr__(self, "checked_at", _utc(self.checked_at, "checked_at"))
        if self.coverage_start is not None:
            object.__setattr__(self, "coverage_start", _utc(self.coverage_start, "coverage_start"))
        if self.coverage_end is not None:
            object.__setattr__(self, "coverage_end", _utc(self.coverage_end, "coverage_end"))


@dataclass(frozen=True)
class Phase6Snapshot:
    as_of: datetime
    on_chain: tuple[OnChainRecord, ...]
    narratives: tuple[NarrativeRecord, ...]
    health: tuple[Phase6Health, ...]
    schema_version: str = "phase6-snapshot-v1"
