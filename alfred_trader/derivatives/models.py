"""Typed, exchange-independent contracts for perpetual-market research data.

These records are deliberately separate from spot historical data.  A
``PerpetualCandle`` remains a ``Candle`` subtype so the frozen technical feature
engine can consume it without changing its Phase 1--3 feature signature, while
the explicit ``market_type`` prevents a storage or backtest caller from
mistaking it for spot data.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Generic, Iterable, TypeVar

from ..domain import Candle


class MarketType(str, Enum):
    SPOT = "SPOT"
    PERPETUAL = "PERPETUAL"


class DatasetKind(str, Enum):
    PERPETUAL_CANDLES = "PERPETUAL_CANDLES"
    MARK_PRICE_CANDLES = "MARK_PRICE_CANDLES"
    INDEX_PRICE_CANDLES = "INDEX_PRICE_CANDLES"
    MARK_PRICE_RECORDS = "MARK_PRICE_RECORDS"
    FUNDING_RATES = "FUNDING_RATES"
    PUBLISHED_FUNDING_ESTIMATES = "PUBLISHED_FUNDING_ESTIMATES"
    BASIS = "BASIS"


BINANCE_USDTM_SOURCE = "binance_public_usdt_m_perpetual"
DERIVATIVES_DATASET_VERSION = "derivatives-dataset-v1"


def utc_datetime(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    normalized = value.astimezone(timezone.utc)
    if normalized.microsecond % 1_000:
        raise ValueError(f"{name} must have millisecond precision or coarser.")
    return normalized


def _positive(value: float, name: str) -> None:
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be finite and positive.")


@dataclass(frozen=True)
class PerpetualCandle(Candle):
    market_type: MarketType = MarketType.PERPETUAL

    def __post_init__(self) -> None:
        if self.market_type is not MarketType.PERPETUAL:
            raise ValueError("A PerpetualCandle must use market_type=PERPETUAL.")


@dataclass(frozen=True)
class MarkPriceCandle:
    symbol: str
    timeframe: str
    open_time: datetime
    close_time: datetime
    open: float
    high: float
    low: float
    close: float
    market_type: MarketType = MarketType.PERPETUAL
    source: str = BINANCE_USDTM_SOURCE


@dataclass(frozen=True)
class IndexPriceCandle:
    symbol: str
    timeframe: str
    open_time: datetime
    close_time: datetime
    open: float
    high: float
    low: float
    close: float
    market_type: MarketType = MarketType.PERPETUAL
    source: str = BINANCE_USDTM_SOURCE


@dataclass(frozen=True)
class MarkPriceRecord:
    """Point-in-time mark/index observation derived from matching price bars.

    ``index_price`` and ``estimated_settle_price`` remain optional because the
    source does not always publish them with historical mark data.  They are
    never silently replaced by a trade price.
    """

    symbol: str
    timestamp: datetime
    mark_price: float
    index_price: float | None
    estimated_settle_price: float | None = None
    source: str = BINANCE_USDTM_SOURCE
    market_type: MarketType = MarketType.PERPETUAL


@dataclass(frozen=True)
class FundingRateRecord:
    """A realized funding event, available for accounting at funding_time."""

    symbol: str
    funding_time: datetime
    funding_rate: float
    mark_price_at_funding: float | None
    source: str
    retrieved_at: datetime
    dataset_version: str
    market_type: MarketType = MarketType.PERPETUAL


@dataclass(frozen=True)
class PublishedFundingEstimate:
    """A prediction explicitly published before its target funding event.

    This type is intentionally distinct from ``FundingRateRecord``.  A future
    realized rate must never be relabeled as a decision-time estimate.
    """

    symbol: str
    published_at: datetime
    funding_time: datetime
    predicted_funding_rate: float
    source: str
    retrieved_at: datetime
    dataset_version: str
    market_type: MarketType = MarketType.PERPETUAL


@dataclass(frozen=True)
class BasisRecord:
    symbol: str
    timestamp: datetime
    perpetual_price: float
    index_price: float
    basis: float
    basis_pct: float
    source: str = BINANCE_USDTM_SOURCE
    market_type: MarketType = MarketType.PERPETUAL


@dataclass(frozen=True)
class DatasetMetadata:
    dataset_id: str
    dataset_version: str
    kind: DatasetKind
    source: str
    symbol: str
    market_type: MarketType
    timeframe: str | None
    start_time: datetime
    end_time: datetime
    retrieved_at: datetime
    row_count: int
    fingerprint: str

    def __post_init__(self) -> None:
        if not self.dataset_id.strip() or not self.dataset_version.strip():
            raise ValueError("Dataset ID and version cannot be empty.")
        if not self.source.strip() or not self.symbol.strip():
            raise ValueError("Dataset source and symbol cannot be empty.")
        if self.market_type is not MarketType.PERPETUAL:
            raise ValueError("Derivatives datasets must declare PERPETUAL market type.")
        start = utc_datetime(self.start_time, "start_time")
        end = utc_datetime(self.end_time, "end_time")
        retrieved = utc_datetime(self.retrieved_at, "retrieved_at")
        if start >= end:
            raise ValueError("Dataset start_time must precede end_time.")
        if self.row_count < 0:
            raise ValueError("Dataset row_count cannot be negative.")
        if len(self.fingerprint) != 64:
            raise ValueError("Dataset fingerprint must be a SHA-256 hex digest.")
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "start_time", start)
        object.__setattr__(self, "end_time", end)
        object.__setattr__(self, "retrieved_at", retrieved)


T = TypeVar("T")


@dataclass(frozen=True)
class VersionedDataset(Generic[T]):
    metadata: DatasetMetadata
    records: tuple[T, ...]

    def __post_init__(self) -> None:
        if self.metadata.row_count != len(self.records):
            raise ValueError("Dataset metadata row_count does not match its records.")
        if records_fingerprint(self.records) != self.metadata.fingerprint:
            raise ValueError("Dataset fingerprint does not match its records.")


def _canonical(value: object) -> object:
    if isinstance(value, datetime):
        return utc_datetime(value, "record timestamp").isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(key): _canonical(item) for key, item in sorted(value.items())}
    if isinstance(value, (tuple, list)):
        return [_canonical(item) for item in value]
    return value


def records_fingerprint(records: Iterable[object]) -> str:
    """Return a stable SHA-256 over ordered typed record content."""

    rows: list[object] = []
    for record in records:
        try:
            payload = asdict(record)  # type: ignore[arg-type]
        except TypeError as exc:
            raise TypeError("Dataset records must be dataclass instances.") from exc
        rows.append(_canonical(payload))
    encoded = json.dumps(
        rows,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def make_dataset_metadata(
    *,
    dataset_id: str,
    dataset_version: str,
    kind: DatasetKind,
    source: str,
    symbol: str,
    timeframe: str | None,
    start_time: datetime,
    end_time: datetime,
    retrieved_at: datetime,
    records: Iterable[object],
) -> DatasetMetadata:
    materialized = tuple(records)
    return DatasetMetadata(
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        kind=kind,
        source=source,
        symbol=symbol,
        market_type=MarketType.PERPETUAL,
        timeframe=timeframe,
        start_time=start_time,
        end_time=end_time,
        retrieved_at=retrieved_at,
        row_count=len(materialized),
        fingerprint=records_fingerprint(materialized),
    )


__all__ = [
    "BINANCE_USDTM_SOURCE",
    "DERIVATIVES_DATASET_VERSION",
    "BasisRecord",
    "DatasetKind",
    "DatasetMetadata",
    "FundingRateRecord",
    "IndexPriceCandle",
    "MarketType",
    "MarkPriceCandle",
    "MarkPriceRecord",
    "PerpetualCandle",
    "PublishedFundingEstimate",
    "VersionedDataset",
    "make_dataset_metadata",
    "records_fingerprint",
    "utc_datetime",
]
