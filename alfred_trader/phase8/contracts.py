"""Versioned point-in-time contracts for unified intelligence."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping

SCHEMA_VERSION = "phase8-unified-intelligence-v1"


def utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def fingerprint_payload(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


class Availability(str, Enum):
    AVAILABLE = "AVAILABLE"
    PARTIAL = "PARTIAL"
    STALE = "STALE"
    UNAVAILABLE = "UNAVAILABLE"
    UNKNOWN = "UNKNOWN"


class DimensionState(str, Enum):
    TREND_UP = "TREND_UP"
    TREND_DOWN = "TREND_DOWN"
    RANGE = "RANGE"
    UNCERTAIN = "UNCERTAIN"
    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"
    EXTREME = "EXTREME"
    HEALTHY = "HEALTHY"
    THIN = "THIN"
    STRESSED = "STRESSED"
    UNKNOWN = "UNKNOWN"
    LONG_BUILDUP = "LONG_BUILDUP"
    SHORT_BUILDUP = "SHORT_BUILDUP"
    DELEVERAGING = "DELEVERAGING"
    NEUTRAL = "NEUTRAL"
    EVENT_WINDOW = "EVENT_WINDOW"
    ELEVATED = "ELEVATED"
    NORMAL_RISK = "NORMAL"


@dataclass(frozen=True)
class ComponentSnapshot:
    domain: str
    as_of: datetime
    availability: Availability
    freshness_seconds: int | None
    observed_at: datetime | None
    received_at: datetime | None
    provenance: tuple[str, ...]
    values: Mapping[str, Any]
    unknowns: tuple[str, ...] = ()
    quality: str = "UNKNOWN"
    confidence: float | None = None
    confidence_method: str = "not provided"

    def __post_init__(self) -> None:
        point = utc(self.as_of, "as_of")
        observed = None if self.observed_at is None else utc(self.observed_at, "observed_at")
        received = None if self.received_at is None else utc(self.received_at, "received_at")
        if received is not None and received > point:
            raise ValueError("received_at cannot be after as_of.")
        if observed is not None and observed > point:
            raise ValueError("observed_at cannot be after as_of.")
        if self.confidence is not None and not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be between 0 and 1.")
        object.__setattr__(self, "as_of", point)
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "received_at", received)
        object.__setattr__(self, "availability", Availability(self.availability))
        object.__setattr__(self, "provenance", tuple(self.provenance))
        object.__setattr__(self, "unknowns", tuple(self.unknowns))


@dataclass(frozen=True)
class RegimeTransition:
    transition_id: str
    as_of: datetime
    previous_regime: str
    new_regime: str
    reasons: tuple[str, ...]
    fingerprint: str = ""

    def __post_init__(self) -> None:
        point = utc(self.as_of, "as_of")
        object.__setattr__(self, "as_of", point)
        object.__setattr__(self, "reasons", tuple(self.reasons))
        if not self.fingerprint:
            object.__setattr__(self, "fingerprint", fingerprint_payload({
                "as_of": point.isoformat(), "previous": self.previous_regime,
                "new": self.new_regime, "reasons": list(self.reasons),
            }))


@dataclass(frozen=True)
class RegimeSnapshot:
    as_of: datetime
    trend: DimensionState
    volatility: DimensionState
    liquidity: DimensionState
    derivatives_positioning: DimensionState
    event_macro_risk: DimensionState
    overall: str
    confidence: float | None
    confidence_method: str
    reasons: tuple[str, ...]
    evidence: tuple[str, ...]
    conflicts: tuple[str, ...]
    transition_history: tuple[RegimeTransition, ...] = ()
    minimum_duration_seconds: int = 0
    hysteresis_applied: bool = False
    schema_version: str = "phase8-regime-snapshot-v1"

    def __post_init__(self) -> None:
        object.__setattr__(self, "as_of", utc(self.as_of, "as_of"))
        for name in ("trend", "volatility", "liquidity", "derivatives_positioning", "event_macro_risk"):
            object.__setattr__(self, name, DimensionState(getattr(self, name)))
        if self.confidence is not None and not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be between 0 and 1.")
        object.__setattr__(self, "reasons", tuple(self.reasons))
        object.__setattr__(self, "evidence", tuple(self.evidence))
        object.__setattr__(self, "conflicts", tuple(self.conflicts))
        object.__setattr__(self, "transition_history", tuple(self.transition_history))


@dataclass(frozen=True)
class UnifiedIntelligenceSnapshot:
    as_of: datetime
    market: ComponentSnapshot
    derivatives: ComponentSnapshot
    news_events: ComponentSnapshot
    macro: ComponentSnapshot
    on_chain: ComponentSnapshot
    narrative: ComponentSnapshot
    token_discovery: ComponentSnapshot
    regime: RegimeSnapshot
    disagreements: tuple[str, ...]
    unknowns: tuple[str, ...]
    health: Mapping[str, Availability]
    fingerprint: str = ""
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        point = utc(self.as_of, "as_of")
        domains = (self.market, self.derivatives, self.news_events, self.macro,
                   self.on_chain, self.narrative, self.token_discovery)
        if any(component.as_of != point for component in domains):
            raise ValueError("All components must use the snapshot as_of.")
        object.__setattr__(self, "as_of", point)
        object.__setattr__(self, "disagreements", tuple(self.disagreements))
        object.__setattr__(self, "unknowns", tuple(self.unknowns))
        object.__setattr__(self, "health", dict(self.health))
        if not self.fingerprint:
            object.__setattr__(self, "fingerprint", fingerprint_payload({
                "as_of": point.isoformat(), "regime": self.regime.overall,
                "domains": {item.domain: item.availability.value for item in domains},
                "disagreements": list(self.disagreements),
            }))
