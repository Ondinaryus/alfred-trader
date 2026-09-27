"""Versioned, point-in-time contracts for Phase 5 research evidence."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping


SCHEMA_VERSION = "phase5-news-macro-v1"


def _utc(value: datetime | None, name: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def fingerprint_payload(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class AvailabilityStatus(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    AVAILABLE = "AVAILABLE"
    PARTIAL = "PARTIAL"
    STALE = "STALE"
    SOURCE_LIMITED = "SOURCE_LIMITED"
    UNAVAILABLE = "UNAVAILABLE"


class SourceReliability(str, Enum):
    OFFICIAL = "OFFICIAL"
    STRUCTURED_PROVIDER = "STRUCTURED_PROVIDER"
    MAJOR_MEDIA = "MAJOR_MEDIA"
    CRYPTO_MEDIA = "CRYPTO_MEDIA"
    VERIFIED_SOCIAL = "VERIFIED_SOCIAL"
    UNKNOWN = "UNKNOWN"


class EventCategory(str, Enum):
    EXCHANGE_ANNOUNCEMENT = "EXCHANGE_ANNOUNCEMENT"
    LISTING = "LISTING"
    DELISTING = "DELISTING"
    SECURITY_INCIDENT = "SECURITY_INCIDENT"
    PROJECT_ANNOUNCEMENT = "PROJECT_ANNOUNCEMENT"
    TOKENOMICS = "TOKENOMICS"
    ETF_REGULATORY_LEGAL = "ETF_REGULATORY_LEGAL"
    MARKET_EVENT = "MARKET_EVENT"
    MACRO = "MACRO"
    OTHER = "OTHER"


class MacroCategory(str, Enum):
    CPI = "CPI"
    FOMC = "FOMC"
    NFP = "NFP"
    MACRO_CALENDAR = "MACRO_CALENDAR"
    DXY = "DXY"
    TREASURY_YIELD = "TREASURY_YIELD"
    SP500 = "SP500"
    NASDAQ = "NASDAQ"
    VIX = "VIX"
    USD_DOLLAR_PROXY = "USD_DOLLAR_PROXY"


class Importance(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True)
class EventRecord:
    event_id: str
    title: str
    summary: str
    category: EventCategory
    source: str
    provenance_url: str
    source_reliability: SourceReliability
    published_at: datetime
    received_at: datetime
    effective_at: datetime | None = None
    entities: tuple[str, ...] = ()
    symbols: tuple[str, ...] = ()
    importance: Importance = Importance.MEDIUM
    severity: Importance = Importance.MEDIUM
    direction: str | None = None
    sentiment: float | None = None
    confidence: float | None = None
    availability: AvailabilityStatus = AvailabilityStatus.AVAILABLE
    raw_payload: Mapping[str, Any] = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION
    fingerprint: str = ""

    def __post_init__(self) -> None:
        if not self.event_id.strip() or not self.title.strip() or not self.source.strip():
            raise ValueError("Event identity, title, and source are required.")
        published = _utc(self.published_at, "published_at")
        received = _utc(self.received_at, "received_at")
        effective = _utc(self.effective_at, "effective_at")
        assert published is not None and received is not None
        if published > received:
            raise ValueError("published_at cannot be after received_at.")
        if self.sentiment is not None and not -1 <= self.sentiment <= 1:
            raise ValueError("sentiment must be between -1 and 1.")
        if self.confidence is not None and not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be between 0 and 1.")
        object.__setattr__(self, "category", EventCategory(self.category))
        object.__setattr__(self, "source_reliability", SourceReliability(self.source_reliability))
        object.__setattr__(self, "importance", Importance(self.importance))
        object.__setattr__(self, "severity", Importance(self.severity))
        object.__setattr__(self, "availability", AvailabilityStatus(self.availability))
        object.__setattr__(self, "published_at", published)
        object.__setattr__(self, "received_at", received)
        object.__setattr__(self, "effective_at", effective)
        object.__setattr__(self, "symbols", tuple(s.upper() for s in self.symbols))
        if not self.fingerprint:
            object.__setattr__(self, "fingerprint", fingerprint_payload(self.raw_payload or {
                "title": self.title, "published_at": published.isoformat(),
                "source": self.source, "url": self.provenance_url,
            }))

    @property
    def point_in_time_available_at(self) -> datetime:
        return self.received_at

    def available_as_of(self, as_of: datetime) -> bool:
        value = _utc(as_of, "as_of")
        assert value is not None
        return self.point_in_time_available_at <= value


@dataclass(frozen=True)
class MacroRecord:
    record_id: str
    category: MacroCategory
    source: str
    provenance_url: str
    source_reliability: SourceReliability
    scheduled_at: datetime | None
    published_at: datetime | None
    received_at: datetime
    effective_at: datetime | None = None
    value: float | None = None
    unit: str | None = None
    actual: float | None = None
    forecast: float | None = None
    previous: float | None = None
    importance: Importance = Importance.MEDIUM
    availability: AvailabilityStatus = AvailabilityStatus.AVAILABLE
    raw_payload: Mapping[str, Any] = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION
    fingerprint: str = ""

    def __post_init__(self) -> None:
        received = _utc(self.received_at, "received_at")
        assert received is not None
        published = _utc(self.published_at, "published_at")
        scheduled = _utc(self.scheduled_at, "scheduled_at")
        effective = _utc(self.effective_at, "effective_at")
        if published is not None and published > received:
            raise ValueError("published_at cannot be after received_at.")
        object.__setattr__(self, "category", MacroCategory(self.category))
        object.__setattr__(self, "source_reliability", SourceReliability(self.source_reliability))
        object.__setattr__(self, "importance", Importance(self.importance))
        object.__setattr__(self, "availability", AvailabilityStatus(self.availability))
        object.__setattr__(self, "received_at", received)
        object.__setattr__(self, "published_at", published)
        object.__setattr__(self, "scheduled_at", scheduled)
        object.__setattr__(self, "effective_at", effective)
        if not self.fingerprint:
            object.__setattr__(self, "fingerprint", fingerprint_payload(self.raw_payload or {
                "record_id": self.record_id, "category": self.category.value,
                "received_at": received.isoformat(), "value": self.value,
            }))

    @property
    def point_in_time_available_at(self) -> datetime:
        return self.received_at

    def available_as_of(self, as_of: datetime) -> bool:
        value = _utc(as_of, "as_of")
        assert value is not None
        return self.point_in_time_available_at <= value


@dataclass(frozen=True)
class SourceHealth:
    source: str
    reliability: SourceReliability
    status: AvailabilityStatus
    checked_at: datetime
    records_seen: int = 0
    last_published_at: datetime | None = None
    error: str | None = None
    coverage_start: datetime | None = None
    coverage_end: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "checked_at", _utc(self.checked_at, "checked_at"))
        object.__setattr__(self, "reliability", SourceReliability(self.reliability))
        object.__setattr__(self, "status", AvailabilityStatus(self.status))
