"""Typed point-in-time open-interest, taker-flow, and positioning records.

This module contains pure domain logic.  Network adapters live separately so
the same records and feature calculations can be replayed from an archive.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Generic, Iterable, TypeVar

from .events import DataQualityStatus, DerivativesEventMetadata
from .models import MarketType, utc_datetime


DERIVATIVES_INTELLIGENCE_DATASET_VERSION = "derivatives-intelligence-raw-v2"
SUPPORTED_INTELLIGENCE_PERIODS = frozenset(
    {"5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"}
)


def _finite_non_negative(value: float, name: str) -> float:
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{name} must be finite and non-negative.")
    return numeric


def _finite_positive(value: float, name: str) -> float:
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0:
        raise ValueError(f"{name} must be finite and positive.")
    return numeric


def _period(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if normalized not in SUPPORTED_INTELLIGENCE_PERIODS:
        raise ValueError(f"Unsupported derivatives intelligence period {value!r}.")
    return normalized


@dataclass(frozen=True)
class OpenInterestRecord:
    metadata: DerivativesEventMetadata
    open_interest: float
    open_interest_value: float | None
    period: str | None
    circulating_supply: float | None = None

    def __post_init__(self) -> None:
        if self.metadata.event_type not in {"OPEN_INTEREST", "OPEN_INTEREST_HISTORY"}:
            raise ValueError("Open-interest record has the wrong event_type.")
        object.__setattr__(
            self, "open_interest", _finite_non_negative(self.open_interest, "open_interest")
        )
        if self.open_interest_value is not None:
            object.__setattr__(
                self,
                "open_interest_value",
                _finite_non_negative(self.open_interest_value, "open_interest_value"),
            )
        object.__setattr__(self, "period", _period(self.period))
        if self.circulating_supply is not None:
            object.__setattr__(
                self,
                "circulating_supply",
                _finite_positive(self.circulating_supply, "circulating_supply"),
            )

    @property
    def timestamp(self) -> datetime:
        return self.metadata.event_time


@dataclass(frozen=True)
class TakerBuySellRecord:
    metadata: DerivativesEventMetadata
    period: str
    buy_volume: float
    sell_volume: float
    buy_sell_ratio: float

    def __post_init__(self) -> None:
        if self.metadata.event_type != "TAKER_BUY_SELL_VOLUME":
            raise ValueError("Taker record has the wrong event_type.")
        object.__setattr__(self, "period", _period(self.period))
        buy = _finite_non_negative(self.buy_volume, "buy_volume")
        sell = _finite_non_negative(self.sell_volume, "sell_volume")
        ratio = _finite_non_negative(self.buy_sell_ratio, "buy_sell_ratio")
        if sell > 0 and not math.isclose(ratio, buy / sell, rel_tol=5e-4, abs_tol=1e-8):
            raise ValueError("buy_sell_ratio does not reconcile with buy/sell volume.")
        if sell == 0 and buy > 0 and math.isfinite(ratio):
            raise ValueError("Finite buy_sell_ratio is invalid when sell_volume is zero.")
        object.__setattr__(self, "buy_volume", buy)
        object.__setattr__(self, "sell_volume", sell)
        object.__setattr__(self, "buy_sell_ratio", ratio)

    @property
    def timestamp(self) -> datetime:
        return self.metadata.event_time

    @property
    def net_aggressive_volume(self) -> float:
        return self.buy_volume - self.sell_volume

    @property
    def imbalance(self) -> float | None:
        total = self.buy_volume + self.sell_volume
        return None if total <= 0 else self.net_aggressive_volume / total


class PositioningRatioFamily(str, Enum):
    GLOBAL_ACCOUNTS = "GLOBAL_ACCOUNTS"
    TOP_TRADER_ACCOUNTS = "TOP_TRADER_ACCOUNTS"
    TOP_TRADER_POSITIONS = "TOP_TRADER_POSITIONS"


@dataclass(frozen=True)
class PositioningRatioRecord:
    metadata: DerivativesEventMetadata
    family: PositioningRatioFamily
    period: str
    long_share: float
    short_share: float
    long_short_ratio: float

    def __post_init__(self) -> None:
        family = PositioningRatioFamily(self.family)
        expected_type = {
            PositioningRatioFamily.GLOBAL_ACCOUNTS: "GLOBAL_LONG_SHORT_ACCOUNT_RATIO",
            PositioningRatioFamily.TOP_TRADER_ACCOUNTS: "TOP_TRADER_LONG_SHORT_ACCOUNT_RATIO",
            PositioningRatioFamily.TOP_TRADER_POSITIONS: "TOP_TRADER_LONG_SHORT_POSITION_RATIO",
        }[family]
        if self.metadata.event_type != expected_type:
            raise ValueError("Positioning ratio family does not match event_type.")
        long_share = _finite_non_negative(self.long_share, "long_share")
        short_share = _finite_non_negative(self.short_share, "short_share")
        ratio = _finite_non_negative(self.long_short_ratio, "long_short_ratio")
        if long_share > 1 or short_share > 1:
            raise ValueError("Positioning shares must be within [0, 1].")
        if short_share > 0 and not math.isclose(
            ratio, long_share / short_share, rel_tol=5e-4, abs_tol=1e-8
        ):
            raise ValueError("long_short_ratio does not reconcile with shares.")
        object.__setattr__(self, "family", family)
        object.__setattr__(self, "period", _period(self.period))
        object.__setattr__(self, "long_share", long_share)
        object.__setattr__(self, "short_share", short_share)
        object.__setattr__(self, "long_short_ratio", ratio)

    @property
    def timestamp(self) -> datetime:
        return self.metadata.event_time


R = TypeVar("R")


@dataclass(frozen=True)
class ResearchDataBatch(Generic[R]):
    """A bounded source response with explicit coverage/availability state."""

    records: tuple[R, ...]
    requested_start: datetime
    requested_end: datetime
    effective_start: datetime | None
    effective_end: datetime | None
    quality_status: DataQualityStatus
    source_retention_days: int | None
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        start = utc_datetime(self.requested_start, "requested_start")
        end = utc_datetime(self.requested_end, "requested_end")
        if start >= end:
            raise ValueError("Research batch must satisfy requested_start < requested_end.")
        effective_start = (
            None
            if self.effective_start is None
            else utc_datetime(self.effective_start, "effective_start")
        )
        effective_end = (
            None
            if self.effective_end is None
            else utc_datetime(self.effective_end, "effective_end")
        )
        if (effective_start is None) != (effective_end is None):
            raise ValueError("Effective start/end must both be set or both be absent.")
        if effective_start is not None and effective_start >= effective_end:  # type: ignore[operator]
            raise ValueError("effective_start must precede effective_end.")
        if self.source_retention_days is not None and self.source_retention_days <= 0:
            raise ValueError("source_retention_days must be positive when supplied.")
        quality = DataQualityStatus(self.quality_status)
        if not self.records and quality is DataQualityStatus.VALID:
            raise ValueError("An empty batch cannot be labeled VALID.")
        object.__setattr__(self, "requested_start", start)
        object.__setattr__(self, "requested_end", end)
        object.__setattr__(self, "effective_start", effective_start)
        object.__setattr__(self, "effective_end", effective_end)
        object.__setattr__(self, "quality_status", quality)

    @property
    def row_count(self) -> int:
        return len(self.records)


class TrendState(str, Enum):
    RISING = "RISING"
    FALLING = "FALLING"
    FLAT = "FLAT"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class OpenInterestFeatures:
    as_of: datetime
    current: float | None
    current_value: float | None
    change: float | None
    change_pct: float | None
    acceleration: float | None
    state: TrendState
    observation_count: int


class FlowState(str, Enum):
    BUY_DOMINANT = "BUY_DOMINANT"
    SELL_DOMINANT = "SELL_DOMINANT"
    BALANCED = "BALANCED"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class TakerFlowFeatures:
    as_of: datetime
    buy_volume: float | None
    sell_volume: float | None
    buy_sell_ratio: float | None
    net_aggressive_volume: float | None
    imbalance: float | None
    imbalance_change: float | None
    state: FlowState
    observation_count: int


class CrowdingState(str, Enum):
    LONG_CROWDED = "LONG_CROWDED"
    SHORT_CROWDED = "SHORT_CROWDED"
    NEUTRAL = "NEUTRAL"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class PositioningFeatures:
    as_of: datetime
    family: PositioningRatioFamily
    long_share: float | None
    short_share: float | None
    long_short_ratio: float | None
    ratio_change: float | None
    crowding_state: CrowdingState
    observation_count: int


def _available_records(
    records: Iterable[R], *, symbol: str, as_of: datetime
) -> tuple[R, ...]:
    normalized_symbol = symbol.strip().upper()
    at = utc_datetime(as_of, "as_of")
    values = tuple(
        record
        for record in records
        if getattr(record, "metadata").symbol == normalized_symbol
        and getattr(record, "metadata").market_type is MarketType.PERPETUAL
        and getattr(record, "metadata").available_as_of(at)
        and getattr(record, "metadata").quality_status
        not in {
            DataQualityStatus.DUPLICATE,
            DataQualityStatus.OUT_OF_ORDER,
            DataQualityStatus.GAP_DETECTED,
            DataQualityStatus.UNAVAILABLE,
        }
    )
    return tuple(sorted(values, key=lambda item: getattr(item, "timestamp")))


def build_open_interest_features(
    records: Iterable[OpenInterestRecord],
    *,
    symbol: str,
    as_of: datetime,
    flat_threshold_pct: float = 0.0005,
) -> OpenInterestFeatures:
    values = _available_records(records, symbol=symbol, as_of=as_of)
    at = utc_datetime(as_of, "as_of")
    if not values:
        return OpenInterestFeatures(at, None, None, None, None, None, TrendState.UNAVAILABLE, 0)
    latest = values[-1]
    change = change_pct = acceleration = None
    state = TrendState.FLAT
    if len(values) >= 2:
        change = latest.open_interest - values[-2].open_interest
        previous = values[-2].open_interest
        change_pct = change / previous if previous > 0 else None
        if change_pct is not None:
            if change_pct > flat_threshold_pct:
                state = TrendState.RISING
            elif change_pct < -flat_threshold_pct:
                state = TrendState.FALLING
        if len(values) >= 3:
            previous_change = values[-2].open_interest - values[-3].open_interest
            acceleration = change - previous_change
    return OpenInterestFeatures(
        at,
        latest.open_interest,
        latest.open_interest_value,
        change,
        change_pct,
        acceleration,
        state,
        len(values),
    )


def build_taker_flow_features(
    records: Iterable[TakerBuySellRecord],
    *,
    symbol: str,
    as_of: datetime,
    dominance_threshold: float = 0.05,
) -> TakerFlowFeatures:
    values = _available_records(records, symbol=symbol, as_of=as_of)
    at = utc_datetime(as_of, "as_of")
    if not values:
        return TakerFlowFeatures(
            at, None, None, None, None, None, None, FlowState.UNAVAILABLE, 0
        )
    latest = values[-1]
    imbalance = latest.imbalance
    previous_imbalance = values[-2].imbalance if len(values) >= 2 else None
    imbalance_change = (
        None
        if imbalance is None or previous_imbalance is None
        else imbalance - previous_imbalance
    )
    if imbalance is None or abs(imbalance) <= dominance_threshold:
        state = FlowState.BALANCED
    elif imbalance > 0:
        state = FlowState.BUY_DOMINANT
    else:
        state = FlowState.SELL_DOMINANT
    return TakerFlowFeatures(
        at,
        latest.buy_volume,
        latest.sell_volume,
        latest.buy_sell_ratio,
        latest.net_aggressive_volume,
        imbalance,
        imbalance_change,
        state,
        len(values),
    )


def build_positioning_features(
    records: Iterable[PositioningRatioRecord],
    *,
    symbol: str,
    family: PositioningRatioFamily,
    as_of: datetime,
    crowded_long_share: float = 0.60,
    crowded_short_share: float = 0.60,
) -> PositioningFeatures:
    selected_family = PositioningRatioFamily(family)
    values = tuple(
        record
        for record in _available_records(records, symbol=symbol, as_of=as_of)
        if record.family is selected_family
    )
    at = utc_datetime(as_of, "as_of")
    if not values:
        return PositioningFeatures(
            at, selected_family, None, None, None, None, CrowdingState.UNAVAILABLE, 0
        )
    latest = values[-1]
    ratio_change = (
        None
        if len(values) < 2
        else latest.long_short_ratio - values[-2].long_short_ratio
    )
    if latest.long_share >= crowded_long_share:
        crowding = CrowdingState.LONG_CROWDED
    elif latest.short_share >= crowded_short_share:
        crowding = CrowdingState.SHORT_CROWDED
    else:
        crowding = CrowdingState.NEUTRAL
    return PositioningFeatures(
        at,
        selected_family,
        latest.long_share,
        latest.short_share,
        latest.long_short_ratio,
        ratio_change,
        crowding,
        len(values),
    )


__all__ = [
    "DERIVATIVES_INTELLIGENCE_DATASET_VERSION",
    "SUPPORTED_INTELLIGENCE_PERIODS",
    "CrowdingState",
    "FlowState",
    "OpenInterestFeatures",
    "OpenInterestRecord",
    "PositioningFeatures",
    "PositioningRatioFamily",
    "PositioningRatioRecord",
    "ResearchDataBatch",
    "TakerBuySellRecord",
    "TakerFlowFeatures",
    "TrendState",
    "build_open_interest_features",
    "build_positioning_features",
    "build_taker_flow_features",
]
