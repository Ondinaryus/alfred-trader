"""Observed Binance forced-liquidation stream records and diagnostics.

This module describes *observed* public ``forceOrder`` snapshots.  Binance's
stream publishes at most the latest liquidation order per symbol in each
1,000ms window and exposes no public historical REST reconstruction.  It is
therefore source-limited by design: absence of an event never means zero venue
liquidations, and archival coverage starts only when a local collector starts.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from .events import DataQualityStatus, DerivativesEventMetadata
from .models import BINANCE_USDTM_SOURCE, MarketType, utc_datetime
from .validation import (
    DerivativesValidationError,
    DuplicateDerivativeRecordError,
    TimestampInversionError,
    from_milliseconds,
    normalize_symbol,
)


LIQUIDATION_STREAM_DATASET_VERSION = "observed-force-order-v1"
BINANCE_FORCE_ORDER_COVERAGE_NOTE = (
    "SOURCE_LIMITED: Binance forceOrder publishes only the latest liquidation "
    "order per symbol within each 1000ms window; it is not a complete tape."
)
BINANCE_FORCE_ORDER_RETENTION_NOTE = (
    "No public historical forceOrder REST reconstruction is available; ALFRED "
    "coverage begins when its local websocket archive starts."
)


class ForcedOrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class LiquidatedPositionSide(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"
    MIXED = "MIXED"


def liquidated_position_from_forced_order_side(
    order_side: ForcedOrderSide | str,
) -> LiquidatedPositionSide:
    """Infer the exposure closed by the forced order.

    A forced SELL reduces/closes LONG exposure.  A forced BUY reduces/closes
    SHORT exposure.  The stream reports the order side, not a separate
    liquidated-position side, so the inference is explicit and tested.
    """

    side = ForcedOrderSide(order_side)
    return (
        LiquidatedPositionSide.LONG
        if side is ForcedOrderSide.SELL
        else LiquidatedPositionSide.SHORT
    )


@dataclass(frozen=True)
class ObservedLiquidationRecord:
    metadata: DerivativesEventMetadata
    exchange_event_time: datetime
    forced_order_side: ForcedOrderSide
    liquidated_position_side: LiquidatedPositionSide
    order_type: str
    time_in_force: str
    original_quantity: float
    order_price: float
    average_price: float
    order_status: str
    last_filled_quantity: float
    accumulated_filled_quantity: float

    def __post_init__(self) -> None:
        if self.metadata.event_type != "FORCE_ORDER":
            raise ValueError("Observed liquidations require event_type=FORCE_ORDER.")
        event_time = utc_datetime(self.exchange_event_time, "exchange_event_time")
        object.__setattr__(self, "exchange_event_time", event_time)
        side = ForcedOrderSide(self.forced_order_side)
        expected = liquidated_position_from_forced_order_side(side)
        if LiquidatedPositionSide(self.liquidated_position_side) is not expected:
            raise ValueError("Liquidated position side conflicts with forced-order side.")
        object.__setattr__(self, "forced_order_side", side)
        object.__setattr__(self, "liquidated_position_side", expected)
        for name in ("order_type", "time_in_force", "order_status"):
            normalized = str(getattr(self, name)).strip().upper()
            if not normalized:
                raise ValueError(f"{name} cannot be empty.")
            object.__setattr__(self, name, normalized)
        for name in (
            "original_quantity",
            "order_price",
            "average_price",
            "last_filled_quantity",
            "accumulated_filled_quantity",
        ):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and non-negative.")
            object.__setattr__(self, name, value)
        if self.original_quantity <= 0:
            raise ValueError("original_quantity must be positive.")
        if self.order_price <= 0 and self.average_price <= 0:
            raise ValueError("A forced order needs a positive order or average price.")
        if self.accumulated_filled_quantity > self.original_quantity + 1e-12:
            raise ValueError("Accumulated fill cannot exceed original quantity.")
        if self.metadata.quality_status is not DataQualityStatus.SOURCE_LIMITED:
            raise ValueError("Observed forceOrder records must expose SOURCE_LIMITED quality.")

    @property
    def symbol(self) -> str:
        return self.metadata.symbol

    @property
    def trade_time(self) -> datetime:
        return self.metadata.event_time

    @property
    def observed_filled_quantity(self) -> float:
        return max(self.accumulated_filled_quantity, self.last_filled_quantity)

    @property
    def observed_execution_price(self) -> float | None:
        if self.average_price > 0:
            return self.average_price
        if self.observed_filled_quantity > 0 and self.order_price > 0:
            return self.order_price
        return None

    @property
    def observed_notional(self) -> float:
        execution_price = self.observed_execution_price
        return (
            0.0
            if execution_price is None
            else self.observed_filled_quantity * execution_price
        )

    @property
    def order_notional(self) -> float:
        price = self.order_price if self.order_price > 0 else self.average_price
        return self.original_quantity * price


def _unwrap_force_order_payload(payload: Mapping[str, object]) -> Mapping[str, object]:
    wrapped = payload.get("data")
    row = wrapped if isinstance(wrapped, Mapping) else payload
    return row


def parse_binance_force_order(
    payload: Mapping[str, object],
    *,
    received_time: datetime,
    stored_time: datetime | None = None,
    dataset_id: str | None = None,
    dataset_version: str | None = None,
    point_in_time_available_at: datetime | None = None,
) -> ObservedLiquidationRecord:
    """Parse a raw or combined-stream Binance USD-M ``forceOrder`` event."""

    row = _unwrap_force_order_payload(payload)
    try:
        if row.get("e") != "forceOrder":
            raise DerivativesValidationError("Payload is not a Binance forceOrder event.")
        symbol_type = row.get("st")
        if symbol_type is not None and int(symbol_type) != 1:
            raise DerivativesValidationError("forceOrder payload is not a USD-M event.")
        order = row["o"]
        if not isinstance(order, Mapping):
            raise DerivativesValidationError("forceOrder payload has no order object.")
        symbol = normalize_symbol(str(order["s"]))
        pair = row.get("ps")
        if pair is not None and normalize_symbol(str(pair)) != symbol:
            raise DerivativesValidationError("forceOrder symbol and pair mismatch.")
        exchange_event_time = from_milliseconds(int(row["E"]))
        trade_time = from_milliseconds(int(order["T"]))
        forced_side = ForcedOrderSide(str(order["S"]).upper())
        original_quantity = float(order["q"])
        order_price = float(order["p"])
        average_price = float(order["ap"])
        last_filled = float(order["l"])
        accumulated_filled = float(order["z"])
        order_type = str(order["o"])
        time_in_force = str(order["f"])
        order_status = str(order["X"])
    except DerivativesValidationError:
        raise
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise DerivativesValidationError("Malformed Binance forceOrder payload.") from exc

    received = utc_datetime(received_time, "received_time")
    stored = utc_datetime(stored_time or received, "stored_time")
    available = utc_datetime(
        point_in_time_available_at or received,
        "point_in_time_available_at",
    )
    version = dataset_version
    if dataset_id is not None and version is None:
        version = LIQUIDATION_STREAM_DATASET_VERSION
    metadata = DerivativesEventMetadata(
        source=BINANCE_USDTM_SOURCE,
        symbol=symbol,
        market_type=MarketType.PERPETUAL,
        event_type="FORCE_ORDER",
        event_time=trade_time,
        received_time=received,
        stored_time=stored,
        point_in_time_available_at=available,
        # forceOrder carries no stable public order/event sequence.
        sequence=None,
        dataset_id=dataset_id,
        dataset_version=version,
        quality_status=DataQualityStatus.SOURCE_LIMITED,
    )
    return ObservedLiquidationRecord(
        metadata=metadata,
        exchange_event_time=exchange_event_time,
        forced_order_side=forced_side,
        liquidated_position_side=liquidated_position_from_forced_order_side(forced_side),
        order_type=order_type,
        time_in_force=time_in_force,
        original_quantity=original_quantity,
        order_price=order_price,
        average_price=average_price,
        order_status=order_status,
        last_filled_quantity=last_filled,
        accumulated_filled_quantity=accumulated_filled,
    )


def parse_binance_force_orders(
    payload: Mapping[str, object] | Iterable[Mapping[str, object]],
    **kwargs: object,
) -> tuple[ObservedLiquidationRecord, ...]:
    """Parse a single symbol event or the array form used by all-market feeds."""

    if isinstance(payload, Mapping):
        raw_data = payload.get("data")
        if isinstance(raw_data, list):
            rows = raw_data
        else:
            rows = [payload]
    else:
        rows = list(payload)
    parsed = tuple(
        parse_binance_force_order(row, **kwargs)
        for row in rows
        if isinstance(row, Mapping)
    )
    if len(parsed) != len(rows):
        raise DerivativesValidationError("Malformed forceOrder array payload.")
    return validate_observed_liquidations(parsed)


def _liquidation_identity(record: ObservedLiquidationRecord) -> tuple[object, ...]:
    return (
        record.symbol,
        record.trade_time,
        record.forced_order_side,
        record.original_quantity,
        record.order_price,
        record.average_price,
    )


def validate_observed_liquidations(
    records: Iterable[ObservedLiquidationRecord],
    *,
    reject_inversions: bool = True,
) -> tuple[ObservedLiquidationRecord, ...]:
    values = tuple(records)
    seen: set[tuple[object, ...]] = set()
    previous: tuple[datetime, datetime] | None = None
    for record in values:
        if not isinstance(record, ObservedLiquidationRecord):
            raise DerivativesValidationError("Unexpected liquidation record type.")
        identity = _liquidation_identity(record)
        if identity in seen:
            raise DuplicateDerivativeRecordError("Duplicate observed forceOrder event.")
        seen.add(identity)
        current = (record.trade_time, record.exchange_event_time)
        if reject_inversions and previous is not None and current < previous:
            raise TimestampInversionError("Observed liquidation events are out of order.")
        previous = current
    return tuple(sorted(values, key=lambda item: (item.trade_time, item.exchange_event_time)))


@dataclass(frozen=True)
class LiquidationCluster:
    start_time: datetime
    end_time: datetime
    event_count: int
    total_observed_notional: float
    long_liquidation_notional: float
    short_liquidation_notional: float
    maximum_event_notional: float
    dominant_liquidated_side: LiquidatedPositionSide
    is_cascade: bool


def cluster_liquidations(
    records: Iterable[ObservedLiquidationRecord],
    *,
    maximum_gap: timedelta = timedelta(seconds=10),
    cascade_min_events: int = 3,
    cascade_min_notional: float = 0.0,
) -> tuple[LiquidationCluster, ...]:
    """Group consecutive observations using declared, transparent thresholds."""

    if maximum_gap <= timedelta(0):
        raise ValueError("maximum_gap must be positive.")
    if cascade_min_events <= 0:
        raise ValueError("cascade_min_events must be positive.")
    if not math.isfinite(cascade_min_notional) or cascade_min_notional < 0:
        raise ValueError("cascade_min_notional must be finite and non-negative.")
    values = validate_observed_liquidations(records, reject_inversions=False)
    if not values:
        return ()
    groups: list[list[ObservedLiquidationRecord]] = [[values[0]]]
    for record in values[1:]:
        if record.trade_time - groups[-1][-1].trade_time <= maximum_gap:
            groups[-1].append(record)
        else:
            groups.append([record])

    clusters: list[LiquidationCluster] = []
    for group in groups:
        long_notional = sum(
            item.observed_notional
            for item in group
            if item.liquidated_position_side is LiquidatedPositionSide.LONG
        )
        short_notional = sum(
            item.observed_notional
            for item in group
            if item.liquidated_position_side is LiquidatedPositionSide.SHORT
        )
        total = long_notional + short_notional
        dominant = (
            LiquidatedPositionSide.LONG
            if long_notional > short_notional
            else LiquidatedPositionSide.SHORT
            if short_notional > long_notional
            else LiquidatedPositionSide.MIXED
        )
        clusters.append(
            LiquidationCluster(
                start_time=group[0].trade_time,
                end_time=group[-1].trade_time,
                event_count=len(group),
                total_observed_notional=total,
                long_liquidation_notional=long_notional,
                short_liquidation_notional=short_notional,
                maximum_event_notional=max(item.observed_notional for item in group),
                dominant_liquidated_side=dominant,
                is_cascade=(
                    len(group) >= cascade_min_events
                    and total >= cascade_min_notional
                ),
            )
        )
    return tuple(clusters)


@dataclass(frozen=True)
class LiquidationFeatures:
    symbol: str
    as_of: datetime
    window_start: datetime
    observed_event_count: int
    observed_liquidation_notional: float
    long_liquidation_notional: float
    short_liquidation_notional: float
    long_short_notional_imbalance: float | None
    observed_notional_per_minute: float
    cluster_count: int
    cascade_count: int
    maximum_cluster_notional: float
    source_limited: bool = True
    coverage_note: str = BINANCE_FORCE_ORDER_COVERAGE_NOTE


def liquidation_features_as_of(
    records: Iterable[ObservedLiquidationRecord],
    *,
    symbol: str,
    as_of: datetime,
    lookback: timedelta = timedelta(minutes=15),
    maximum_cluster_gap: timedelta = timedelta(seconds=10),
    cascade_min_events: int = 3,
    cascade_min_notional: float = 0.0,
) -> LiquidationFeatures:
    """Build source-limited features using only locally available events."""

    if lookback <= timedelta(0):
        raise ValueError("lookback must be positive.")
    normalized_symbol = normalize_symbol(symbol)
    normalized_as_of = utc_datetime(as_of, "as_of")
    window_start = normalized_as_of - lookback
    eligible = tuple(
        item
        for item in validate_observed_liquidations(records, reject_inversions=False)
        if item.symbol == normalized_symbol
        and window_start <= item.trade_time <= normalized_as_of
        and item.metadata.available_as_of(normalized_as_of)
    )
    clusters = cluster_liquidations(
        eligible,
        maximum_gap=maximum_cluster_gap,
        cascade_min_events=cascade_min_events,
        cascade_min_notional=cascade_min_notional,
    )
    long_notional = sum(
        item.observed_notional
        for item in eligible
        if item.liquidated_position_side is LiquidatedPositionSide.LONG
    )
    short_notional = sum(
        item.observed_notional
        for item in eligible
        if item.liquidated_position_side is LiquidatedPositionSide.SHORT
    )
    total = long_notional + short_notional
    minutes = lookback.total_seconds() / 60.0
    return LiquidationFeatures(
        symbol=normalized_symbol,
        as_of=normalized_as_of,
        window_start=window_start,
        observed_event_count=len(eligible),
        observed_liquidation_notional=total,
        long_liquidation_notional=long_notional,
        short_liquidation_notional=short_notional,
        long_short_notional_imbalance=(
            (long_notional - short_notional) / total if total > 0 else None
        ),
        observed_notional_per_minute=total / minutes,
        cluster_count=len(clusters),
        cascade_count=sum(cluster.is_cascade for cluster in clusters),
        maximum_cluster_notional=max(
            (cluster.total_observed_notional for cluster in clusters), default=0.0
        ),
    )


__all__ = [
    "BINANCE_FORCE_ORDER_COVERAGE_NOTE",
    "BINANCE_FORCE_ORDER_RETENTION_NOTE",
    "LIQUIDATION_STREAM_DATASET_VERSION",
    "ForcedOrderSide",
    "LiquidatedPositionSide",
    "LiquidationCluster",
    "LiquidationFeatures",
    "ObservedLiquidationRecord",
    "cluster_liquidations",
    "liquidated_position_from_forced_order_side",
    "liquidation_features_as_of",
    "parse_binance_force_order",
    "parse_binance_force_orders",
    "validate_observed_liquidations",
]
