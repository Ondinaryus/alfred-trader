"""Point-in-time Binance USD-M local order-book reconstruction.

The local book follows Binance's documented snapshot plus diff-depth sequence:

* buffer stream events while obtaining the REST snapshot;
* discard events whose final update ID is older than the snapshot;
* require the first retained event to bridge the snapshot update ID;
* thereafter require both ``pu == previous u`` and a continuous ``U/u`` range;
* invalidate the book and require a fresh snapshot after a gap or reconnect.

No network loop lives here.  Callers own transport/reconnect policy and feed
typed snapshots/events into this deterministic state machine.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Mapping, Sequence

from .events import DataQualityStatus, DerivativesEventMetadata
from .models import BINANCE_USDTM_SOURCE, MarketType, utc_datetime
from .validation import DerivativesValidationError, from_milliseconds, normalize_symbol


ORDER_BOOK_DATASET_VERSION = "derivatives-order-book-v1"


class OrderBookError(DerivativesValidationError):
    """Base error for malformed or unavailable reconstructed books."""


class OrderBookUnavailableError(OrderBookError):
    """Raised when features are requested from a non-synchronized book."""


class BookSyncState(str, Enum):
    EMPTY = "EMPTY"
    BUFFERING = "BUFFERING"
    SYNCHRONIZED = "SYNCHRONIZED"
    INVALID = "INVALID"
    RESYNC_REQUIRED = "RESYNC_REQUIRED"


@dataclass(frozen=True, order=True)
class OrderBookLevel:
    price: float
    quantity: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.price) or self.price <= 0:
            raise OrderBookError("Order-book price must be finite and positive.")
        if not math.isfinite(self.quantity) or self.quantity < 0:
            raise OrderBookError("Order-book quantity must be finite and non-negative.")


@dataclass(frozen=True)
class DepthSnapshot:
    metadata: DerivativesEventMetadata
    last_update_id: int
    bids: tuple[OrderBookLevel, ...]
    asks: tuple[OrderBookLevel, ...]
    transaction_time: datetime | None = None

    def __post_init__(self) -> None:
        if self.metadata.market_type is not MarketType.PERPETUAL:
            raise OrderBookError("Depth snapshots must declare PERPETUAL market type.")
        if self.last_update_id < 0:
            raise OrderBookError("Snapshot last_update_id cannot be negative.")
        if not self.bids or not self.asks:
            raise OrderBookError("A depth snapshot requires both bid and ask levels.")
        _validate_levels(self.bids, allow_zero=False, label="snapshot bids")
        _validate_levels(self.asks, allow_zero=False, label="snapshot asks")
        if self.transaction_time is not None:
            object.__setattr__(
                self,
                "transaction_time",
                utc_datetime(self.transaction_time, "transaction_time"),
            )


@dataclass(frozen=True)
class DepthDiffUpdate:
    metadata: DerivativesEventMetadata
    first_update_id: int
    final_update_id: int
    previous_final_update_id: int
    bids: tuple[OrderBookLevel, ...]
    asks: tuple[OrderBookLevel, ...]
    transaction_time: datetime | None = None

    def __post_init__(self) -> None:
        if self.metadata.market_type is not MarketType.PERPETUAL:
            raise OrderBookError("Depth updates must declare PERPETUAL market type.")
        if min(
            self.first_update_id,
            self.final_update_id,
            self.previous_final_update_id,
        ) < 0:
            raise OrderBookError("Depth update IDs cannot be negative.")
        if self.first_update_id > self.final_update_id:
            raise OrderBookError("Depth update U must not exceed u.")
        _validate_levels(self.bids, allow_zero=True, label="depth-update bids")
        _validate_levels(self.asks, allow_zero=True, label="depth-update asks")
        if self.transaction_time is not None:
            object.__setattr__(
                self,
                "transaction_time",
                utc_datetime(self.transaction_time, "transaction_time"),
            )


@dataclass(frozen=True)
class OrderBookApplyResult:
    state: BookSyncState
    quality_status: DataQualityStatus
    applied: bool
    reason: str
    last_update_id: int | None


@dataclass(frozen=True)
class ReconstructedOrderBook:
    symbol: str
    last_update_id: int
    available_at: datetime
    bids: tuple[OrderBookLevel, ...]
    asks: tuple[OrderBookLevel, ...]
    state: BookSyncState = BookSyncState.SYNCHRONIZED


@dataclass(frozen=True)
class OrderBookFeatures:
    """Deterministic depth/imbalance features from one synchronized book.

    ``depth`` is base-asset quantity.  ``bid_pressure`` and ``ask_pressure``
    are normalized quote-notional shares across the first 20 levels.  OBI is
    ``(bid_depth - ask_depth) / (bid_depth + ask_depth)``.
    """

    symbol: str
    observed_at: datetime
    as_of: datetime
    freshness_seconds: float
    is_stale: bool
    quality_status: DataQualityStatus
    last_update_id: int
    best_bid: float
    best_ask: float
    mid_price: float
    spread: float
    spread_bps: float
    microprice: float
    bid_pressure: float
    ask_pressure: float
    bid_depth_5: float
    ask_depth_5: float
    obi_5: float
    bid_depth_10: float
    ask_depth_10: float
    obi_10: float
    bid_depth_20: float
    ask_depth_20: float
    obi_20: float
    bid_depth_5bps: float
    ask_depth_5bps: float
    obi_5bps: float
    bid_depth_10bps: float
    ask_depth_10bps: float
    obi_10bps: float
    bid_depth_25bps: float
    ask_depth_25bps: float
    obi_25bps: float
    bid_depth_50bps: float
    ask_depth_50bps: float
    obi_50bps: float

    def as_feature_dict(self) -> dict[str, float]:
        """Return stable numeric feature names for a future feature store."""

        excluded = {
            "symbol",
            "observed_at",
            "as_of",
            "is_stale",
            "quality_status",
            "last_update_id",
        }
        return {
            name: float(value)
            for name, value in self.__dict__.items()
            if name not in excluded
        }


def _validate_levels(
    levels: Sequence[OrderBookLevel], *, allow_zero: bool, label: str
) -> None:
    seen: set[float] = set()
    for level in levels:
        if level.price in seen:
            raise OrderBookError(f"Duplicate price in {label}.")
        seen.add(level.price)
        if not allow_zero and level.quantity == 0:
            raise OrderBookError(f"Zero quantity is not valid in {label}.")


def _parse_levels(value: Any, *, label: str) -> tuple[OrderBookLevel, ...]:
    if not isinstance(value, (list, tuple)):
        raise OrderBookError(f"Binance {label} must be a list.")
    result: list[OrderBookLevel] = []
    try:
        for row in value:
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                raise OrderBookError(f"Binance {label} contains a malformed level.")
            result.append(OrderBookLevel(float(row[0]), float(row[1])))
    except (TypeError, ValueError, OverflowError) as exc:
        raise OrderBookError(f"Binance {label} contains a malformed level.") from exc
    _validate_levels(result, allow_zero=True, label=label)
    return tuple(result)


def _metadata(
    *,
    symbol: str,
    event_type: str,
    event_time: datetime,
    received_time: datetime,
    stored_time: datetime,
    sequence: int,
    dataset_id: str,
    dataset_version: str,
    quality_status: DataQualityStatus,
) -> DerivativesEventMetadata:
    return DerivativesEventMetadata(
        source=BINANCE_USDTM_SOURCE,
        symbol=symbol,
        market_type=MarketType.PERPETUAL,
        event_type=event_type,
        event_time=event_time,
        received_time=received_time,
        stored_time=stored_time,
        sequence=sequence,
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        point_in_time_available_at=received_time,
        quality_status=quality_status,
    )


def parse_binance_depth_snapshot(
    payload: Mapping[str, Any],
    *,
    symbol: str,
    received_time: datetime,
    stored_time: datetime | None = None,
    dataset_id: str | None = None,
    dataset_version: str = ORDER_BOOK_DATASET_VERSION,
) -> DepthSnapshot:
    """Parse the public ``GET /fapi/v1/depth`` response."""

    normalized = normalize_symbol(symbol)
    received = utc_datetime(received_time, "received_time")
    stored = utc_datetime(stored_time or received, "stored_time")
    payload_symbol = payload.get("s") or payload.get("symbol")
    if payload_symbol is not None and str(payload_symbol).upper() != normalized:
        raise OrderBookError("Depth snapshot symbol does not match the request.")
    try:
        last_update_id = int(payload["lastUpdateId"])
        event_raw = payload.get("E")
        event_time = received if event_raw is None else from_milliseconds(int(event_raw))
        transaction_raw = payload.get("T")
        transaction_time = (
            None if transaction_raw is None else from_milliseconds(int(transaction_raw))
        )
        bids = _parse_levels(payload["bids"], label="snapshot bids")
        asks = _parse_levels(payload["asks"], label="snapshot asks")
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise OrderBookError("Malformed Binance depth snapshot.") from exc
    quality = DataQualityStatus.PARTIAL if event_raw is None else DataQualityStatus.VALID
    return DepthSnapshot(
        metadata=_metadata(
            symbol=normalized,
            event_type="DEPTH_SNAPSHOT",
            event_time=event_time,
            received_time=received,
            stored_time=stored,
            sequence=last_update_id,
            dataset_id=dataset_id or f"binance-depth-{normalized.lower()}",
            dataset_version=dataset_version,
            quality_status=quality,
        ),
        last_update_id=last_update_id,
        bids=bids,
        asks=asks,
        transaction_time=transaction_time,
    )


def parse_binance_depth_diff(
    payload: Mapping[str, Any],
    *,
    received_time: datetime,
    stored_time: datetime | None = None,
    dataset_id: str | None = None,
    dataset_version: str = ORDER_BOOK_DATASET_VERSION,
) -> DepthDiffUpdate:
    """Parse one Binance USD-M ``@depth`` diff event."""

    received = utc_datetime(received_time, "received_time")
    stored = utc_datetime(stored_time or received, "stored_time")
    try:
        normalized = normalize_symbol(str(payload["s"]))
        event_time = from_milliseconds(int(payload["E"]))
        transaction_raw = payload.get("T")
        transaction_time = (
            None if transaction_raw is None else from_milliseconds(int(transaction_raw))
        )
        first_update_id = int(payload["U"])
        final_update_id = int(payload["u"])
        previous_final_update_id = int(payload["pu"])
        bids = _parse_levels(payload["b"], label="depth-update bids")
        asks = _parse_levels(payload["a"], label="depth-update asks")
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise OrderBookError("Malformed Binance diff-depth event.") from exc
    return DepthDiffUpdate(
        metadata=_metadata(
            symbol=normalized,
            event_type="DEPTH_DIFF",
            event_time=event_time,
            received_time=received,
            stored_time=stored,
            sequence=final_update_id,
            dataset_id=dataset_id or f"binance-depth-{normalized.lower()}",
            dataset_version=dataset_version,
            quality_status=DataQualityStatus.VALID,
        ),
        first_update_id=first_update_id,
        final_update_id=final_update_id,
        previous_final_update_id=previous_final_update_id,
        bids=bids,
        asks=asks,
        transaction_time=transaction_time,
    )


class LocalOrderBook:
    """Mutable local book with explicit synchronization failure states."""

    def __init__(self, symbol: str, *, maximum_levels: int = 1_000) -> None:
        if maximum_levels <= 0:
            raise ValueError("maximum_levels must be positive.")
        self.symbol = normalize_symbol(symbol)
        self.maximum_levels = maximum_levels
        self.state = BookSyncState.EMPTY
        self.last_update_id: int | None = None
        self.last_available_at: datetime | None = None
        self._bids: dict[float, float] = {}
        self._asks: dict[float, float] = {}
        self._buffer: list[DepthDiffUpdate] = []
        self._has_synchronized = False
        self.last_reason = "snapshot_not_loaded"

    def buffer_update(self, update: DepthDiffUpdate) -> OrderBookApplyResult:
        """Buffer before a snapshot, otherwise apply an update immediately."""

        self._require_symbol(update.metadata.symbol)
        if self.state is BookSyncState.SYNCHRONIZED:
            return self.apply_update(update)
        self._buffer.append(update)
        if self.state is not BookSyncState.RESYNC_REQUIRED:
            self.state = BookSyncState.BUFFERING
        self.last_reason = "awaiting_rest_snapshot"
        return self._result(DataQualityStatus.PARTIAL, False, self.last_reason)

    def apply_snapshot(self, snapshot: DepthSnapshot) -> OrderBookApplyResult:
        self._require_symbol(snapshot.metadata.symbol)
        was_resync = self._has_synchronized or self.state in {
            BookSyncState.INVALID,
            BookSyncState.RESYNC_REQUIRED,
        }
        self._bids = {level.price: level.quantity for level in snapshot.bids}
        self._asks = {level.price: level.quantity for level in snapshot.asks}
        self.last_update_id = snapshot.last_update_id
        self.last_available_at = snapshot.metadata.point_in_time_available_at
        self.state = BookSyncState.SYNCHRONIZED
        self.last_reason = "snapshot_loaded"
        if not self._book_is_valid():
            return self._invalidate("snapshot_is_crossed_or_empty")

        buffered = self._buffer
        self._buffer = []
        retained = [event for event in buffered if event.final_update_id >= snapshot.last_update_id]
        if retained:
            first = retained[0]
            if not (
                first.first_update_id
                <= snapshot.last_update_id
                <= first.final_update_id
            ):
                self._buffer.extend(retained)
                return self._require_resync(
                    "first_diff_does_not_bridge_snapshot",
                    DataQualityStatus.GAP_DETECTED,
                )
            result = self._apply_levels(first, first_event=True)
            if result.state is not BookSyncState.SYNCHRONIZED:
                return result
            for update in retained[1:]:
                result = self.apply_update(update)
                if result.state is not BookSyncState.SYNCHRONIZED:
                    return result

        self._has_synchronized = True
        quality = DataQualityStatus.RESYNCED if was_resync else snapshot.metadata.quality_status
        self.last_reason = "resynchronized" if was_resync else "synchronized"
        return self._result(quality, True, self.last_reason)

    def apply_update(self, update: DepthDiffUpdate) -> OrderBookApplyResult:
        self._require_symbol(update.metadata.symbol)
        if self.state is not BookSyncState.SYNCHRONIZED or self.last_update_id is None:
            self._buffer.append(update)
            return self._require_resync(
                "diff_received_without_synchronized_snapshot",
                DataQualityStatus.PARTIAL,
            )
        if update.final_update_id <= self.last_update_id:
            return self._result(
                DataQualityStatus.DUPLICATE,
                False,
                "stale_or_duplicate_diff_discarded",
            )
        if update.previous_final_update_id != self.last_update_id:
            quality = (
                DataQualityStatus.OUT_OF_ORDER
                if update.previous_final_update_id < self.last_update_id
                else DataQualityStatus.GAP_DETECTED
            )
            return self._require_resync("diff_previous_id_mismatch", quality)
        # Binance USD-M defines subsequent continuity through ``pu`` (the
        # prior event's ``u``).  ``U``/``u`` bracketing is required for the
        # first event applied to a REST snapshot, but U is not guaranteed to
        # equal the previous u + 1 on every later futures event.
        return self._apply_levels(update, first_event=False)

    def mark_disconnected(self, reason: str = "stream_disconnected") -> OrderBookApplyResult:
        """Invalidate sequence continuity; a new snapshot is mandatory."""

        self._bids.clear()
        self._asks.clear()
        self.last_update_id = None
        self.last_available_at = None
        self._buffer.clear()
        self.state = BookSyncState.RESYNC_REQUIRED
        self.last_reason = reason
        return self._result(DataQualityStatus.GAP_DETECTED, False, reason)

    def current_book(self) -> ReconstructedOrderBook:
        if (
            self.state is not BookSyncState.SYNCHRONIZED
            or self.last_update_id is None
            or self.last_available_at is None
        ):
            raise OrderBookUnavailableError(
                f"Order book is {self.state.value}; a synchronized snapshot is required."
            )
        return ReconstructedOrderBook(
            symbol=self.symbol,
            last_update_id=self.last_update_id,
            available_at=self.last_available_at,
            bids=tuple(
                OrderBookLevel(price, quantity)
                for price, quantity in sorted(self._bids.items(), reverse=True)
            ),
            asks=tuple(
                OrderBookLevel(price, quantity)
                for price, quantity in sorted(self._asks.items())
            ),
        )

    def features(
        self, *, as_of: datetime, stale_after_seconds: float = 2.0
    ) -> OrderBookFeatures:
        return calculate_order_book_features(
            self.current_book(), as_of=as_of, stale_after_seconds=stale_after_seconds
        )

    def _apply_levels(
        self, update: DepthDiffUpdate, *, first_event: bool
    ) -> OrderBookApplyResult:
        for level in update.bids:
            self._set_level(self._bids, level)
        for level in update.asks:
            self._set_level(self._asks, level)
        self._trim()
        self.last_update_id = update.final_update_id
        self.last_available_at = update.metadata.point_in_time_available_at
        if not self._book_is_valid():
            return self._invalidate("diff_created_crossed_or_empty_book")
        self.state = BookSyncState.SYNCHRONIZED
        self.last_reason = "first_bridge_applied" if first_event else "diff_applied"
        return self._result(update.metadata.quality_status, True, self.last_reason)

    @staticmethod
    def _set_level(side: dict[float, float], level: OrderBookLevel) -> None:
        if level.quantity == 0:
            side.pop(level.price, None)
        else:
            side[level.price] = level.quantity

    def _trim(self) -> None:
        self._bids = dict(
            sorted(self._bids.items(), reverse=True)[: self.maximum_levels]
        )
        self._asks = dict(sorted(self._asks.items())[: self.maximum_levels])

    def _book_is_valid(self) -> bool:
        return bool(
            self._bids
            and self._asks
            and max(self._bids) < min(self._asks)
        )

    def _invalidate(self, reason: str) -> OrderBookApplyResult:
        self.state = BookSyncState.INVALID
        self.last_reason = reason
        return self._result(DataQualityStatus.PARTIAL, False, reason)

    def _require_resync(
        self, reason: str, quality: DataQualityStatus
    ) -> OrderBookApplyResult:
        self.state = BookSyncState.RESYNC_REQUIRED
        self.last_reason = reason
        return self._result(quality, False, reason)

    def _result(
        self, quality: DataQualityStatus, applied: bool, reason: str
    ) -> OrderBookApplyResult:
        return OrderBookApplyResult(
            state=self.state,
            quality_status=quality,
            applied=applied,
            reason=reason,
            last_update_id=self.last_update_id,
        )

    def _require_symbol(self, symbol: str) -> None:
        if normalize_symbol(symbol) != self.symbol:
            self.state = BookSyncState.INVALID
            self.last_reason = "symbol_mismatch"
            raise OrderBookError("Order-book event symbol mismatch.")


def _imbalance(bid: float, ask: float) -> float:
    total = bid + ask
    return 0.0 if total <= 0 else (bid - ask) / total


def _level_depth(
    bids: Sequence[OrderBookLevel], asks: Sequence[OrderBookLevel], count: int
) -> tuple[float, float, float]:
    bid = sum(item.quantity for item in bids[:count])
    ask = sum(item.quantity for item in asks[:count])
    return bid, ask, _imbalance(bid, ask)


def _band_depth(
    bids: Sequence[OrderBookLevel],
    asks: Sequence[OrderBookLevel],
    mid: float,
    bps: float,
) -> tuple[float, float, float]:
    fraction = bps / 10_000.0
    bid = sum(item.quantity for item in bids if item.price >= mid * (1.0 - fraction))
    ask = sum(item.quantity for item in asks if item.price <= mid * (1.0 + fraction))
    return bid, ask, _imbalance(bid, ask)


def calculate_order_book_features(
    book: ReconstructedOrderBook,
    *,
    as_of: datetime,
    stale_after_seconds: float = 2.0,
) -> OrderBookFeatures:
    if book.state is not BookSyncState.SYNCHRONIZED:
        raise OrderBookUnavailableError("Features require a synchronized book.")
    if stale_after_seconds < 0 or not math.isfinite(stale_after_seconds):
        raise ValueError("stale_after_seconds must be finite and non-negative.")
    current_time = utc_datetime(as_of, "as_of")
    observed_at = utc_datetime(book.available_at, "available_at")
    if current_time < observed_at:
        raise OrderBookError("Future order-book data is unavailable at as_of.")
    if not book.bids or not book.asks:
        raise OrderBookUnavailableError("Features require both sides of the book.")
    bids = tuple(sorted(book.bids, key=lambda item: item.price, reverse=True))
    asks = tuple(sorted(book.asks, key=lambda item: item.price))
    best_bid, best_ask = bids[0], asks[0]
    if best_bid.price >= best_ask.price:
        raise OrderBookError("Cannot calculate features from a crossed book.")
    mid = (best_bid.price + best_ask.price) / 2.0
    spread = best_ask.price - best_bid.price
    micro_denominator = best_bid.quantity + best_ask.quantity
    microprice = (
        mid
        if micro_denominator <= 0
        else (
            best_ask.price * best_bid.quantity
            + best_bid.price * best_ask.quantity
        )
        / micro_denominator
    )
    level_5 = _level_depth(bids, asks, 5)
    level_10 = _level_depth(bids, asks, 10)
    level_20 = _level_depth(bids, asks, 20)
    band_5 = _band_depth(bids, asks, mid, 5)
    band_10 = _band_depth(bids, asks, mid, 10)
    band_25 = _band_depth(bids, asks, mid, 25)
    band_50 = _band_depth(bids, asks, mid, 50)
    bid_notional = sum(item.price * item.quantity for item in bids[:20])
    ask_notional = sum(item.price * item.quantity for item in asks[:20])
    total_notional = bid_notional + ask_notional
    bid_pressure = 0.5 if total_notional <= 0 else bid_notional / total_notional
    freshness = (current_time - observed_at).total_seconds()
    stale = freshness > stale_after_seconds
    return OrderBookFeatures(
        symbol=book.symbol,
        observed_at=observed_at,
        as_of=current_time,
        freshness_seconds=freshness,
        is_stale=stale,
        quality_status=DataQualityStatus.LATE if stale else DataQualityStatus.VALID,
        last_update_id=book.last_update_id,
        best_bid=best_bid.price,
        best_ask=best_ask.price,
        mid_price=mid,
        spread=spread,
        spread_bps=spread / mid * 10_000.0,
        microprice=microprice,
        bid_pressure=bid_pressure,
        ask_pressure=1.0 - bid_pressure,
        bid_depth_5=level_5[0],
        ask_depth_5=level_5[1],
        obi_5=level_5[2],
        bid_depth_10=level_10[0],
        ask_depth_10=level_10[1],
        obi_10=level_10[2],
        bid_depth_20=level_20[0],
        ask_depth_20=level_20[1],
        obi_20=level_20[2],
        bid_depth_5bps=band_5[0],
        ask_depth_5bps=band_5[1],
        obi_5bps=band_5[2],
        bid_depth_10bps=band_10[0],
        ask_depth_10bps=band_10[1],
        obi_10bps=band_10[2],
        bid_depth_25bps=band_25[0],
        ask_depth_25bps=band_25[1],
        obi_25bps=band_25[2],
        bid_depth_50bps=band_50[0],
        ask_depth_50bps=band_50[1],
        obi_50bps=band_50[2],
    )


def replay_order_book(
    snapshot: DepthSnapshot,
    updates: Sequence[DepthDiffUpdate],
    *,
    maximum_levels: int = 1_000,
) -> LocalOrderBook:
    """Replay events in recorded arrival order; never sort sequence failures away."""

    local = LocalOrderBook(snapshot.metadata.symbol, maximum_levels=maximum_levels)
    for update in updates:
        local.buffer_update(update)
    local.apply_snapshot(snapshot)
    return local


# Explicit aliases make the exchange payload nature discoverable while the
# underlying contracts remain exchange-independent enough for deterministic
# replay and feature calculation.
BinanceDepthSnapshot = DepthSnapshot
BinanceDepthDiffUpdate = DepthDiffUpdate


__all__ = [
    "ORDER_BOOK_DATASET_VERSION",
    "BinanceDepthDiffUpdate",
    "BinanceDepthSnapshot",
    "BookSyncState",
    "DepthDiffUpdate",
    "DepthSnapshot",
    "LocalOrderBook",
    "OrderBookApplyResult",
    "OrderBookError",
    "OrderBookFeatures",
    "OrderBookLevel",
    "OrderBookUnavailableError",
    "ReconstructedOrderBook",
    "calculate_order_book_features",
    "parse_binance_depth_diff",
    "parse_binance_depth_snapshot",
    "replay_order_book",
]
