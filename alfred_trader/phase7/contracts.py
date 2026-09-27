"""Immutable point-in-time contracts for Phase 7 token research evidence."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping

SCHEMA_VERSION = "phase7-token-discovery-risk-v1"


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def fingerprint_payload(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


class Availability(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"
    STALE = "STALE"
    SOURCE_LIMITED = "SOURCE_LIMITED"


class Reliability(str, Enum):
    STRUCTURED_PROVIDER = "STRUCTURED_PROVIDER"
    PUBLIC_ACTIVITY_PROXY = "PUBLIC_ACTIVITY_PROXY"
    UNKNOWN = "UNKNOWN"


class EvidenceState(str, Enum):
    CONFIRMED = "CONFIRMED"
    NOT_DETECTED = "NOT_DETECTED"
    UNKNOWN = "UNKNOWN"


class RiskLevel(str, Enum):
    UNKNOWN = "UNKNOWN"
    ELEVATED = "ELEVATED"
    HIGH = "HIGH"


@dataclass(frozen=True)
class TokenCandidate:
    candidate_id: str
    source: str
    provenance_url: str
    reliability: Reliability
    chain: str
    token_address: str
    symbol: str | None
    name: str | None
    discovered_at: datetime
    received_at: datetime
    token_age_seconds: float | None = None
    market_cap_usd: float | None = None
    fdv_usd: float | None = None
    narrative_velocity: float | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    raw_payload: Mapping[str, Any] = field(default_factory=dict)
    availability: Availability = Availability.HEALTHY
    schema_version: str = SCHEMA_VERSION
    fingerprint: str = ""

    def __post_init__(self) -> None:
        received = _utc(self.received_at, "received_at")
        discovered = _utc(self.discovered_at, "discovered_at")
        if discovered > received:
            raise ValueError("discovered_at cannot be after received_at.")
        if not self.chain.strip() or not self.token_address.strip():
            raise ValueError("chain and token_address are required.")
        object.__setattr__(self, "discovered_at", discovered)
        object.__setattr__(self, "received_at", received)
        object.__setattr__(self, "reliability", Reliability(self.reliability))
        object.__setattr__(self, "availability", Availability(self.availability))
        if not self.fingerprint:
            object.__setattr__(self, "fingerprint", fingerprint_payload({
                "source": self.source, "chain": self.chain,
                "token_address": self.token_address.lower(),
            }))

    def available_as_of(self, as_of: datetime) -> bool:
        return self.received_at <= _utc(as_of, "as_of")


@dataclass(frozen=True)
class PoolRecord:
    pool_id: str
    source: str
    provenance_url: str
    reliability: Reliability
    chain: str
    pool_address: str
    dex: str | None
    base_token_address: str
    quote_token_address: str | None
    created_at: datetime | None
    observed_at: datetime
    received_at: datetime
    liquidity_usd: float | None = None
    volume_24h_usd: float | None = None
    buy_count: int | None = None
    sell_count: int | None = None
    price_usd: float | None = None
    market_cap_usd: float | None = None
    fdv_usd: float | None = None
    raw_payload: Mapping[str, Any] = field(default_factory=dict)
    availability: Availability = Availability.HEALTHY
    schema_version: str = SCHEMA_VERSION
    fingerprint: str = ""

    def __post_init__(self) -> None:
        observed = _utc(self.observed_at, "observed_at")
        received = _utc(self.received_at, "received_at")
        created = None if self.created_at is None else _utc(self.created_at, "created_at")
        if observed > received:
            raise ValueError("observed_at cannot be after received_at.")
        if created is not None and created > received:
            raise ValueError("created_at cannot be after received_at.")
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "received_at", received)
        object.__setattr__(self, "created_at", created)
        object.__setattr__(self, "reliability", Reliability(self.reliability))
        object.__setattr__(self, "availability", Availability(self.availability))
        if not self.fingerprint:
            # One logical observation per pool and UTC day prevents a repeated
            # fetch from creating a duplicate while preserving raw evidence.
            object.__setattr__(self, "fingerprint", fingerprint_payload({
                "source": self.source, "chain": self.chain,
                "pool_address": self.pool_address.lower(),
                "observed_date": observed.date().isoformat(),
            }))

    def available_as_of(self, as_of: datetime) -> bool:
        return self.received_at <= _utc(as_of, "as_of")


@dataclass(frozen=True)
class TokenRiskRecord:
    risk_id: str
    source: str
    provenance_url: str
    reliability: Reliability
    chain: str
    token_address: str
    observed_at: datetime
    received_at: datetime
    risk_level: RiskLevel
    risk_score: float | None
    liquidity_depth: EvidenceState
    holder_concentration: EvidenceState
    lp_lock_or_burn: EvidenceState
    admin_permissions: EvidenceState
    honeypot_indicators: EvidenceState
    deployer_risk: EvidenceState
    reasons: tuple[str, ...] = ()
    evidence: Mapping[str, Any] = field(default_factory=dict)
    raw_payload: Mapping[str, Any] = field(default_factory=dict)
    availability: Availability = Availability.HEALTHY
    schema_version: str = SCHEMA_VERSION
    fingerprint: str = ""

    def __post_init__(self) -> None:
        observed = _utc(self.observed_at, "observed_at")
        received = _utc(self.received_at, "received_at")
        if observed > received:
            raise ValueError("observed_at cannot be after received_at.")
        if self.risk_score is not None and not 0 <= self.risk_score <= 1:
            raise ValueError("risk_score must be between 0 and 1.")
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "received_at", received)
        object.__setattr__(self, "reliability", Reliability(self.reliability))
        object.__setattr__(self, "risk_level", RiskLevel(self.risk_level))
        object.__setattr__(self, "availability", Availability(self.availability))
        for name in ("liquidity_depth", "holder_concentration", "lp_lock_or_burn",
                     "admin_permissions", "honeypot_indicators", "deployer_risk"):
            object.__setattr__(self, name, EvidenceState(getattr(self, name)))
        object.__setattr__(self, "reasons", tuple(self.reasons))
        if not self.fingerprint:
            object.__setattr__(self, "fingerprint", fingerprint_payload({
                "source": self.source, "chain": self.chain,
                "token_address": self.token_address.lower(),
                "observed_date": observed.date().isoformat(),
            }))

    def available_as_of(self, as_of: datetime) -> bool:
        return self.received_at <= _utc(as_of, "as_of")


@dataclass(frozen=True)
class SourceHealth:
    source: str
    reliability: Reliability
    status: Availability
    checked_at: datetime
    records_seen: int = 0
    coverage_start: datetime | None = None
    coverage_end: datetime | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "reliability", Reliability(self.reliability))
        object.__setattr__(self, "status", Availability(self.status))
        object.__setattr__(self, "checked_at", _utc(self.checked_at, "checked_at"))
        for name in ("coverage_start", "coverage_end"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _utc(value, name))


@dataclass(frozen=True)
class DiscoverySnapshot:
    as_of: datetime
    candidates: tuple[TokenCandidate, ...]
    pools: tuple[PoolRecord, ...]
    health: tuple[SourceHealth, ...]
    schema_version: str = "phase7-discovery-snapshot-v1"


@dataclass(frozen=True)
class ScamRiskSnapshot:
    as_of: datetime
    risks: tuple[TokenRiskRecord, ...]
    health: tuple[SourceHealth, ...]
    schema_version: str = "phase7-scam-risk-snapshot-v1"
