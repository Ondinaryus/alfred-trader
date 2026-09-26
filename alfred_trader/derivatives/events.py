"""Common provenance and data-quality contracts for derivatives events.

The event clock is deliberately separate from the point-in-time availability
clock.  Historical records can describe an earlier market interval while only
becoming usable by a replay after the source published (and ALFRED received)
them.  Consumers must gate on ``point_in_time_available_at``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from .models import MarketType, utc_datetime


class DataQualityStatus(str, Enum):
    """Explicit quality state; unavailable data is never encoded as zero."""

    VALID = "VALID"
    LATE = "LATE"
    DUPLICATE = "DUPLICATE"
    OUT_OF_ORDER = "OUT_OF_ORDER"
    GAP_DETECTED = "GAP_DETECTED"
    RESYNCED = "RESYNCED"
    PARTIAL = "PARTIAL"
    SOURCE_LIMITED = "SOURCE_LIMITED"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class DerivativesEventMetadata:
    """Identity, lineage, clocks, and quality shared by Phase 4B events.

    ``dataset_id`` and ``dataset_version`` are both present for archived
    datasets or both absent for an as-yet-unarchived live observation.
    ``sequence`` is optional because several public REST series are keyed only
    by timestamp.
    """

    source: str
    symbol: str
    market_type: MarketType
    event_type: str
    event_time: datetime
    received_time: datetime
    stored_time: datetime
    point_in_time_available_at: datetime
    sequence: int | None = None
    dataset_id: str | None = None
    dataset_version: str | None = None
    quality_status: DataQualityStatus = DataQualityStatus.VALID

    def __post_init__(self) -> None:
        source = self.source.strip()
        symbol = self.symbol.strip().upper()
        event_type = self.event_type.strip().upper()
        if not source or not symbol or not event_type:
            raise ValueError("Event source, symbol, and event_type cannot be empty.")
        try:
            market_type = MarketType(self.market_type)
        except ValueError as exc:
            raise ValueError("Derivatives event market_type is invalid.") from exc
        if market_type is not MarketType.PERPETUAL:
            raise ValueError("Derivatives events must declare PERPETUAL market type.")
        event_time = utc_datetime(self.event_time, "event_time")
        received_time = utc_datetime(self.received_time, "received_time")
        stored_time = utc_datetime(self.stored_time, "stored_time")
        available_at = utc_datetime(
            self.point_in_time_available_at, "point_in_time_available_at"
        )
        if received_time > stored_time:
            raise ValueError("received_time cannot be after stored_time.")
        if available_at > stored_time:
            raise ValueError("point_in_time_available_at cannot be after stored_time.")
        if self.sequence is not None and self.sequence < 0:
            raise ValueError("sequence must be non-negative when supplied.")
        dataset_id = self.dataset_id.strip() if self.dataset_id is not None else None
        dataset_version = (
            self.dataset_version.strip() if self.dataset_version is not None else None
        )
        if bool(dataset_id) != bool(dataset_version):
            raise ValueError(
                "dataset_id and dataset_version must either both be set or both be absent."
            )
        try:
            quality = DataQualityStatus(self.quality_status)
        except ValueError as exc:
            raise ValueError("Unknown derivatives event quality status.") from exc
        object.__setattr__(self, "source", source)
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "market_type", market_type)
        object.__setattr__(self, "event_type", event_type)
        object.__setattr__(self, "event_time", event_time)
        object.__setattr__(self, "received_time", received_time)
        object.__setattr__(self, "stored_time", stored_time)
        object.__setattr__(self, "point_in_time_available_at", available_at)
        object.__setattr__(self, "dataset_id", dataset_id)
        object.__setattr__(self, "dataset_version", dataset_version)
        object.__setattr__(self, "quality_status", quality)

    def available_as_of(self, as_of: datetime) -> bool:
        """Return whether this event may enter a decision at ``as_of``."""

        return self.point_in_time_available_at <= utc_datetime(as_of, "as_of")


__all__ = ["DataQualityStatus", "DerivativesEventMetadata"]
