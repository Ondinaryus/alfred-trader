"""Point-in-time derivatives snapshot and explicit availability contracts.

This module deliberately treats missing, late, and stale observations as data
quality facts.  A missing value is never converted to numeric zero.  The
snapshot is research input only; it does not place orders or alter Risk Engine
defaults.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import MappingProxyType
from typing import Mapping

from .events import DataQualityStatus
from .models import MarketType


DERIVATIVES_SNAPSHOT_SCHEMA_VERSION = "derivatives-snapshot-v1"
DERIVATIVES_FEATURE_VERSION = "derivatives-features-v1"

DERIVATIVES_FEATURE_NAMES = (
    "funding",
    "basis",
    "open_interest",
    "oi_change",
    "taker_ratio",
    "taker_delta",
    "cvd",
    "cvd_change",
    "global_ls_ratio",
    "top_account_ls_ratio",
    "top_position_ls_ratio",
    "long_liquidations",
    "short_liquidations",
    "book_imbalance",
    "spread_bps",
    "bid_liquidity",
    "ask_liquidity",
)

# The weights are data-coverage weights, not trading-signal weights.
DEFAULT_COVERAGE_WEIGHTS: Mapping[str, float] = MappingProxyType(
    {
        "funding": 5.0,
        "basis": 5.0,
        "open_interest": 15.0,
        "oi_change": 5.0,
        "taker_ratio": 7.5,
        "taker_delta": 7.5,
        "cvd": 7.5,
        "cvd_change": 7.5,
        "global_ls_ratio": 4.0,
        "top_account_ls_ratio": 3.0,
        "top_position_ls_ratio": 3.0,
        "long_liquidations": 5.0,
        "short_liquidations": 5.0,
        "book_imbalance": 5.0,
        "spread_bps": 5.0,
        "bid_liquidity": 5.0,
        "ask_liquidity": 5.0,
    }
)


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _symbol(value: str) -> str:
    normalized = str(value).strip().upper()
    if not normalized:
        raise ValueError("symbol cannot be empty.")
    return normalized


@dataclass(frozen=True)
class FeatureObservation:
    """One raw/derived feature observation with its true availability clock."""

    name: str
    value: float | str | bool | None
    event_time: datetime
    point_in_time_available_at: datetime
    dataset_id: str
    quality_status: DataQualityStatus = DataQualityStatus.VALID
    source: str = ""

    def __post_init__(self) -> None:
        name = str(self.name).strip()
        if name not in DERIVATIVES_FEATURE_NAMES:
            raise ValueError(f"Unsupported derivatives feature {name!r}.")
        event_time = _utc(self.event_time, "event_time")
        available_at = _utc(
            self.point_in_time_available_at, "point_in_time_available_at"
        )
        if available_at < event_time:
            raise ValueError("point_in_time_available_at cannot precede event_time.")
        if not str(self.dataset_id).strip():
            raise ValueError("dataset_id cannot be empty.")
        if self.value is not None and isinstance(self.value, float) and not math.isfinite(self.value):
            raise ValueError("A numeric feature value must be finite.")
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "event_time", event_time)
        object.__setattr__(self, "point_in_time_available_at", available_at)
        object.__setattr__(self, "dataset_id", str(self.dataset_id).strip())
        object.__setattr__(self, "source", str(self.source).strip())


@dataclass(frozen=True)
class FeatureAvailability:
    available: bool
    stale: bool
    quality_status: DataQualityStatus
    freshness_ms: int | None
    event_time: datetime | None
    point_in_time_available_at: datetime | None
    dataset_id: str | None
    source: str | None

    @property
    def usable(self) -> bool:
        return self.available and not self.stale and self.quality_status not in {
            DataQualityStatus.GAP_DETECTED,
            DataQualityStatus.UNAVAILABLE,
        }


@dataclass(frozen=True)
class DerivativesSnapshot:
    """Standard future Derivatives Brain input at one decision timestamp."""

    symbol: str
    timestamp: datetime
    values: Mapping[str, float | str | bool | None]
    availability: Mapping[str, FeatureAvailability]
    coverage_score: float
    source_dataset_ids: tuple[str, ...]
    feature_version: str = DERIVATIVES_FEATURE_VERSION
    schema_version: str = DERIVATIVES_SNAPSHOT_SCHEMA_VERSION
    market_type: MarketType = MarketType.PERPETUAL

    def __post_init__(self) -> None:
        timestamp = _utc(self.timestamp, "timestamp")
        if self.market_type is not MarketType.PERPETUAL:
            raise ValueError("A derivatives snapshot must use PERPETUAL market type.")
        if self.feature_version != DERIVATIVES_FEATURE_VERSION:
            raise ValueError("Unsupported derivatives snapshot feature version.")
        if self.schema_version != DERIVATIVES_SNAPSHOT_SCHEMA_VERSION:
            raise ValueError("Unsupported derivatives snapshot schema version.")
        if not math.isfinite(self.coverage_score) or not 0 <= self.coverage_score <= 100:
            raise ValueError("coverage_score must be within [0, 100].")
        expected = set(DERIVATIVES_FEATURE_NAMES)
        if set(self.values) != expected or set(self.availability) != expected:
            raise ValueError("Snapshot values and availability must cover the full feature contract.")
        for name, status in self.availability.items():
            value = self.values[name]
            if not status.available and value is not None:
                raise ValueError("An unavailable feature cannot carry a value.")
            if status.point_in_time_available_at is not None and status.point_in_time_available_at > timestamp:
                raise ValueError("Snapshot contains information unavailable at its timestamp.")
        object.__setattr__(self, "symbol", _symbol(self.symbol))
        object.__setattr__(self, "timestamp", timestamp)
        object.__setattr__(self, "values", MappingProxyType(dict(self.values)))
        object.__setattr__(self, "availability", MappingProxyType(dict(self.availability)))
        object.__setattr__(
            self,
            "source_dataset_ids",
            tuple(sorted(set(str(item).strip() for item in self.source_dataset_ids if str(item).strip()))),
        )

    def value(self, name: str) -> float | str | bool | None:
        return self.values[name]

    def is_available(self, name: str) -> bool:
        return self.availability[name].available

    def is_fresh(self, name: str) -> bool:
        status = self.availability[name]
        return status.available and not status.stale

    @property
    def data_quality(self) -> Mapping[str, DataQualityStatus]:
        return MappingProxyType(
            {name: status.quality_status for name, status in self.availability.items()}
        )

    @property
    def freshness_ms(self) -> Mapping[str, int | None]:
        return MappingProxyType(
            {name: status.freshness_ms for name, status in self.availability.items()}
        )

    @property
    def availability_mask(self) -> Mapping[str, bool]:
        return MappingProxyType(
            {name: status.available for name, status in self.availability.items()}
        )


def _unavailable() -> FeatureAvailability:
    return FeatureAvailability(
        available=False,
        stale=False,
        quality_status=DataQualityStatus.UNAVAILABLE,
        freshness_ms=None,
        event_time=None,
        point_in_time_available_at=None,
        dataset_id=None,
        source=None,
    )


def build_derivatives_snapshot(
    symbol: str,
    as_of: datetime,
    observations: tuple[FeatureObservation, ...] | list[FeatureObservation],
    *,
    freshness_limits: Mapping[str, timedelta] | None = None,
    coverage_weights: Mapping[str, float] = DEFAULT_COVERAGE_WEIGHTS,
) -> DerivativesSnapshot:
    """Build a deterministic snapshot using records available no later than T.

    Later-arriving observations are ignored, even if their event time is old.
    For duplicate feature times, the most recently *available* observation wins
    deterministically by ``(event_time, available_at, dataset_id)``.
    """

    cutoff = _utc(as_of, "as_of")
    limits = dict(freshness_limits or {})
    if set(coverage_weights) != set(DERIVATIVES_FEATURE_NAMES):
        raise ValueError("Coverage weights must name every derivatives feature exactly once.")
    total_weight = sum(float(value) for value in coverage_weights.values())
    if not math.isfinite(total_weight) or total_weight <= 0:
        raise ValueError("Coverage weights must have a positive finite total.")
    if any(not math.isfinite(float(value)) or float(value) < 0 for value in coverage_weights.values()):
        raise ValueError("Coverage weights must be finite and non-negative.")
    for name, limit in limits.items():
        if name not in DERIVATIVES_FEATURE_NAMES or limit < timedelta(0):
            raise ValueError("Freshness limits must be non-negative and use known features.")

    eligible: dict[str, FeatureObservation] = {}
    for observation in observations:
        if observation.point_in_time_available_at > cutoff or observation.event_time > cutoff:
            continue
        previous = eligible.get(observation.name)
        key = (
            observation.event_time,
            observation.point_in_time_available_at,
            observation.dataset_id,
        )
        if previous is None or key > (
            previous.event_time,
            previous.point_in_time_available_at,
            previous.dataset_id,
        ):
            eligible[observation.name] = observation

    values: dict[str, float | str | bool | None] = {}
    availability: dict[str, FeatureAvailability] = {}
    covered_weight = 0.0
    dataset_ids: set[str] = set()
    for name in DERIVATIVES_FEATURE_NAMES:
        observation = eligible.get(name)
        if (
            observation is None
            or observation.value is None
            or observation.quality_status is DataQualityStatus.UNAVAILABLE
        ):
            values[name] = None
            availability[name] = _unavailable()
            continue
        freshness = max(
            0,
            int((cutoff - observation.point_in_time_available_at).total_seconds() * 1_000),
        )
        limit = limits.get(name)
        stale = limit is not None and cutoff - observation.point_in_time_available_at > limit
        values[name] = observation.value
        availability[name] = FeatureAvailability(
            available=True,
            stale=stale,
            quality_status=(
                DataQualityStatus.LATE
                if stale and observation.quality_status is DataQualityStatus.VALID
                else observation.quality_status
            ),
            freshness_ms=freshness,
            event_time=observation.event_time,
            point_in_time_available_at=observation.point_in_time_available_at,
            dataset_id=observation.dataset_id,
            source=observation.source or None,
        )
        dataset_ids.add(observation.dataset_id)
        if availability[name].usable:
            covered_weight += float(coverage_weights[name])

    return DerivativesSnapshot(
        symbol=_symbol(symbol),
        timestamp=cutoff,
        values=values,
        availability=availability,
        coverage_score=100.0 * covered_weight / total_weight,
        source_dataset_ids=tuple(sorted(dataset_ids)),
    )


@dataclass(frozen=True)
class AdaptiveExitDerivativesContext:
    """Future Exit Brain hook; current Phase 3 feature signatures ignore it."""

    oi_deterioration: float | None
    cvd_reversal: float | None
    liquidation_state: str | None
    book_imbalance_reversal: float | None
    spread_expansion: float | None
    coverage_score: float


@dataclass(frozen=True)
class RiskDerivativesContext:
    """Future Risk Engine input; no present risk threshold consumes this."""

    spread_bps: float | None
    liquidity_coverage_lost: bool
    liquidation_cascade: bool
    extreme_oi_acceleration: bool
    coverage_score: float


@dataclass(frozen=True)
class ExecutionLiquidityContext:
    """Research-only future execution input; it cannot place an order."""

    spread_bps: float | None
    bid_liquidity: float | None
    ask_liquidity: float | None
    estimated_available_depth: float | None
    expected_slippage_bps: float | None = None
    source_dataset_ids: tuple[str, ...] = field(default_factory=tuple)


__all__ = [
    "DEFAULT_COVERAGE_WEIGHTS",
    "DERIVATIVES_FEATURE_NAMES",
    "DERIVATIVES_FEATURE_VERSION",
    "DERIVATIVES_SNAPSHOT_SCHEMA_VERSION",
    "AdaptiveExitDerivativesContext",
    "DerivativesSnapshot",
    "ExecutionLiquidityContext",
    "FeatureAvailability",
    "FeatureObservation",
    "RiskDerivativesContext",
    "build_derivatives_snapshot",
]
