"""Strict integrity validation for perpetual-market datasets."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Iterable, Sequence, TypeVar

from .models import (
    BasisRecord,
    FundingRateRecord,
    IndexPriceCandle,
    MarketType,
    MarkPriceCandle,
    MarkPriceRecord,
    PerpetualCandle,
    PublishedFundingEstimate,
    utc_datetime,
)


SUPPORTED_PERPETUAL_SYMBOLS = frozenset({"BTCUSDT", "ETHUSDT", "SOLUSDT"})
SUPPORTED_DERIVATIVES_TIMEFRAMES = {
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "4h": timedelta(hours=4),
}
MAX_ABS_FUNDING_RATE = 1.0


class DerivativesDataError(RuntimeError):
    """Base error for public perpetual data ingestion and storage."""


class DerivativesNetworkError(DerivativesDataError):
    pass


class DerivativesValidationError(DerivativesDataError):
    pass


class DuplicateDerivativeRecordError(DerivativesValidationError):
    pass


class MissingDerivativeRecordError(DerivativesValidationError):
    pass


class TimestampInversionError(DerivativesValidationError):
    pass


class DatasetConflictError(DerivativesDataError):
    pass


def normalize_symbol(symbol: str) -> str:
    normalized = symbol.strip().upper()
    if normalized not in SUPPORTED_PERPETUAL_SYMBOLS:
        supported = ", ".join(sorted(SUPPORTED_PERPETUAL_SYMBOLS))
        raise DerivativesValidationError(
            f"Unsupported perpetual symbol {symbol!r}. Supported: {supported}."
        )
    return normalized


def timeframe_delta(timeframe: str) -> timedelta:
    try:
        return SUPPORTED_DERIVATIVES_TIMEFRAMES[timeframe]
    except KeyError as exc:
        supported = ", ".join(SUPPORTED_DERIVATIVES_TIMEFRAMES)
        raise DerivativesValidationError(
            f"Unsupported derivatives timeframe {timeframe!r}. Supported: {supported}."
        ) from exc


def normalize_range(start: datetime, end: datetime) -> tuple[datetime, datetime]:
    try:
        normalized_start = utc_datetime(start, "start")
        normalized_end = utc_datetime(end, "end")
    except ValueError as exc:
        raise DerivativesValidationError(str(exc)) from exc
    if normalized_start >= normalized_end:
        raise DerivativesValidationError("Data range must satisfy start < end.")
    return normalized_start, normalized_end


def milliseconds(value: datetime) -> int:
    normalized = utc_datetime(value, "timestamp")
    return int(normalized.timestamp() * 1_000)


def from_milliseconds(value: int) -> datetime:
    try:
        return datetime.fromtimestamp(value / 1_000, tz=timezone.utc)
    except (OSError, OverflowError, ValueError) as exc:
        raise DerivativesValidationError("Timestamp is outside the supported range.") from exc


def _validate_prices(
    *, open_price: float, high: float, low: float, close: float, label: str
) -> None:
    values = (open_price, high, low, close)
    if any(not math.isfinite(value) or value <= 0 for value in values):
        raise DerivativesValidationError(f"{label} has a non-positive or non-finite price.")
    if high < max(open_price, close) or low > min(open_price, close) or low > high:
        raise DerivativesValidationError(f"{label} has inconsistent OHLC prices.")


C = TypeVar("C", PerpetualCandle, MarkPriceCandle, IndexPriceCandle)


def _validate_price_candles(
    candles: Iterable[C],
    *,
    expected_type: type[C],
    symbol: str,
    timeframe: str,
    start: datetime | None,
    end: datetime | None,
    require_contiguous: bool,
    reject_inversions: bool,
) -> tuple[C, ...]:
    normalized_symbol = normalize_symbol(symbol)
    interval = timeframe_delta(timeframe)
    interval_ms = int(interval.total_seconds() * 1_000)
    values = tuple(candles)
    if reject_inversions and any(
        later.open_time <= earlier.open_time
        for earlier, later in zip(values, values[1:])
    ):
        raise TimestampInversionError("Derivative candles are not strictly chronological.")

    seen: set[int] = set()
    for candle in values:
        if not isinstance(candle, expected_type):
            raise DerivativesValidationError(
                f"Dataset contains {type(candle).__name__}; expected {expected_type.__name__}."
            )
        if candle.market_type is not MarketType.PERPETUAL:
            raise DerivativesValidationError("Spot and perpetual datasets cannot be mixed.")
        if candle.symbol != normalized_symbol or candle.timeframe != timeframe:
            raise DerivativesValidationError("Candle symbol/timeframe does not match the dataset.")
        try:
            open_time = utc_datetime(candle.open_time, "open_time")
            close_time = utc_datetime(candle.close_time, "close_time")
        except ValueError as exc:
            raise DerivativesValidationError(str(exc)) from exc
        open_ms = milliseconds(open_time)
        close_ms = milliseconds(close_time)
        if open_ms % interval_ms:
            raise DerivativesValidationError("Candle open timestamp is off its timeframe boundary.")
        if close_ms not in {open_ms + interval_ms - 1, open_ms + interval_ms}:
            raise DerivativesValidationError("Candle close timestamp is inconsistent with timeframe.")
        if open_ms in seen:
            raise DuplicateDerivativeRecordError(
                f"Duplicate {normalized_symbol} {timeframe} candle at {open_time.isoformat()}."
            )
        seen.add(open_ms)
        _validate_prices(
            open_price=float(candle.open),
            high=float(candle.high),
            low=float(candle.low),
            close=float(candle.close),
            label=f"Candle at {open_time.isoformat()}",
        )
        if isinstance(candle, PerpetualCandle) and (
            not math.isfinite(candle.volume) or candle.volume < 0
        ):
            raise DerivativesValidationError("Perpetual candle volume must be finite and non-negative.")

    ordered = tuple(sorted(values, key=lambda item: item.open_time))
    if (start is None) != (end is None):
        raise DerivativesValidationError("start and end must be supplied together.")
    if start is not None and end is not None:
        range_start, range_end = normalize_range(start, end)
        start_ms = milliseconds(range_start)
        end_ms = milliseconds(range_end)
        first_expected = -(-start_ms // interval_ms) * interval_ms
        expected = range(first_expected, end_ms, interval_ms)
        expected_set = set(expected)
        actual = {milliseconds(item.open_time) for item in ordered}
        if any(value not in expected_set for value in actual):
            raise DerivativesValidationError("Derivative candle lies outside requested [start, end).")
        if require_contiguous:
            missing = next((value for value in expected if value not in actual), None)
            if missing is not None:
                raise MissingDerivativeRecordError(
                    "Missing derivative candle at "
                    f"{from_milliseconds(missing).isoformat()}; no data was fabricated."
                )
    elif require_contiguous:
        for previous, current in zip(ordered, ordered[1:]):
            if milliseconds(current.open_time) - milliseconds(previous.open_time) != interval_ms:
                raise MissingDerivativeRecordError(
                    "Missing derivative candle after "
                    f"{previous.open_time.astimezone(timezone.utc).isoformat()}."
                )
    return ordered


def validate_perpetual_candles(
    candles: Iterable[PerpetualCandle],
    *,
    symbol: str,
    timeframe: str,
    start: datetime | None = None,
    end: datetime | None = None,
    require_contiguous: bool = True,
    reject_inversions: bool = False,
) -> tuple[PerpetualCandle, ...]:
    return _validate_price_candles(
        candles,
        expected_type=PerpetualCandle,
        symbol=symbol,
        timeframe=timeframe,
        start=start,
        end=end,
        require_contiguous=require_contiguous,
        reject_inversions=reject_inversions,
    )


def validate_mark_price_candles(
    candles: Iterable[MarkPriceCandle],
    *,
    symbol: str,
    timeframe: str,
    start: datetime | None = None,
    end: datetime | None = None,
    require_contiguous: bool = True,
    reject_inversions: bool = False,
) -> tuple[MarkPriceCandle, ...]:
    return _validate_price_candles(
        candles,
        expected_type=MarkPriceCandle,
        symbol=symbol,
        timeframe=timeframe,
        start=start,
        end=end,
        require_contiguous=require_contiguous,
        reject_inversions=reject_inversions,
    )


def validate_index_price_candles(
    candles: Iterable[IndexPriceCandle],
    *,
    symbol: str,
    timeframe: str,
    start: datetime | None = None,
    end: datetime | None = None,
    require_contiguous: bool = True,
    reject_inversions: bool = False,
) -> tuple[IndexPriceCandle, ...]:
    return _validate_price_candles(
        candles,
        expected_type=IndexPriceCandle,
        symbol=symbol,
        timeframe=timeframe,
        start=start,
        end=end,
        require_contiguous=require_contiguous,
        reject_inversions=reject_inversions,
    )


def validate_funding_records(
    records: Iterable[FundingRateRecord],
    *,
    symbol: str,
    start: datetime | None = None,
    end: datetime | None = None,
    expected_interval: timedelta | None = timedelta(hours=8),
    reject_inversions: bool = True,
) -> tuple[FundingRateRecord, ...]:
    normalized_symbol = normalize_symbol(symbol)
    values = tuple(records)
    if reject_inversions and any(
        later.funding_time <= earlier.funding_time
        for earlier, later in zip(values, values[1:])
    ):
        raise TimestampInversionError("Funding records are not strictly chronological.")
    seen: set[datetime] = set()
    for record in values:
        if record.market_type is not MarketType.PERPETUAL:
            raise DerivativesValidationError("A funding record cannot use SPOT market type.")
        if record.symbol != normalized_symbol:
            raise DerivativesValidationError("Funding symbol does not match its dataset.")
        try:
            event_time = utc_datetime(record.funding_time, "funding_time")
            utc_datetime(record.retrieved_at, "retrieved_at")
        except ValueError as exc:
            raise DerivativesValidationError(str(exc)) from exc
        if event_time in seen:
            raise DuplicateDerivativeRecordError(
                f"Duplicate funding event at {event_time.isoformat()}."
            )
        seen.add(event_time)
        if not math.isfinite(record.funding_rate) or abs(record.funding_rate) > MAX_ABS_FUNDING_RATE:
            raise DerivativesValidationError("Funding rate is malformed or impossible.")
        if record.mark_price_at_funding is not None and (
            not math.isfinite(record.mark_price_at_funding)
            or record.mark_price_at_funding <= 0
        ):
            raise DerivativesValidationError("Funding mark price must be finite and positive.")
        if not record.source.strip() or not record.dataset_version.strip():
            raise DerivativesValidationError("Funding source/version cannot be empty.")
    ordered = tuple(sorted(values, key=lambda item: item.funding_time))
    if (start is None) != (end is None):
        raise DerivativesValidationError("start and end must be supplied together.")
    if start is not None and end is not None:
        range_start, range_end = normalize_range(start, end)
        if any(not range_start <= item.funding_time < range_end for item in ordered):
            raise DerivativesValidationError("Funding event lies outside requested [start, end).")
    if expected_interval is not None:
        if expected_interval <= timedelta(0):
            raise DerivativesValidationError("expected_interval must be positive.")
        for previous, current in zip(ordered, ordered[1:]):
            if current.funding_time - previous.funding_time > expected_interval + timedelta(seconds=1):
                raise MissingDerivativeRecordError(
                    "Missing funding event between "
                    f"{previous.funding_time.isoformat()} and {current.funding_time.isoformat()}."
                )
        # When an explicit range is supplied, validate the expected UTC grid at
        # both boundaries as well as gaps between returned rows.  Callers can
        # pass ``expected_interval=None`` for instruments/periods whose venue
        # schedule is known to be variable; missing data is then disclosed
        # rather than guessed or fabricated.
        if start is not None and end is not None:
            interval_ms = int(expected_interval.total_seconds() * 1_000)
            start_ms = milliseconds(range_start)
            end_ms = milliseconds(range_end)
            first_expected = -(-start_ms // interval_ms) * interval_ms
            actual = tuple(milliseconds(item.funding_time) for item in ordered)
            missing = next(
                (
                    value
                    for value in range(first_expected, end_ms, interval_ms)
                    # Binance historical funding timestamps occasionally carry
                    # a one-millisecond settlement offset.  Treat a record
                    # within one second of the published UTC grid as that real
                    # event while preserving its original source timestamp.
                    if not any(abs(observed - value) <= 1_000 for observed in actual)
                ),
                None,
            )
            if missing is not None:
                raise MissingDerivativeRecordError(
                    "Missing expected funding event at "
                    f"{from_milliseconds(missing).isoformat()}; no data was fabricated."
                )
    return ordered


def validate_published_funding_estimates(
    records: Iterable[PublishedFundingEstimate], *, symbol: str
) -> tuple[PublishedFundingEstimate, ...]:
    normalized_symbol = normalize_symbol(symbol)
    values = tuple(records)
    seen: set[tuple[datetime, datetime]] = set()
    for record in values:
        if record.symbol != normalized_symbol or record.market_type is not MarketType.PERPETUAL:
            raise DerivativesValidationError("Published funding estimate identity mismatch.")
        try:
            published_at = utc_datetime(record.published_at, "published_at")
            funding_time = utc_datetime(record.funding_time, "funding_time")
            utc_datetime(record.retrieved_at, "retrieved_at")
        except ValueError as exc:
            raise DerivativesValidationError(str(exc)) from exc
        if published_at > funding_time:
            raise DerivativesValidationError("A prediction cannot be published after its target funding time.")
        key = (published_at, funding_time)
        if key in seen:
            raise DuplicateDerivativeRecordError("Duplicate published funding estimate.")
        seen.add(key)
        if (
            not math.isfinite(record.predicted_funding_rate)
            or abs(record.predicted_funding_rate) > MAX_ABS_FUNDING_RATE
        ):
            raise DerivativesValidationError("Predicted funding rate is malformed or impossible.")
    return tuple(sorted(values, key=lambda item: (item.published_at, item.funding_time)))


def validate_mark_price_records(
    records: Iterable[MarkPriceRecord], *, symbol: str
) -> tuple[MarkPriceRecord, ...]:
    normalized_symbol = normalize_symbol(symbol)
    values = tuple(records)
    seen: set[datetime] = set()
    for record in values:
        if record.symbol != normalized_symbol or record.market_type is not MarketType.PERPETUAL:
            raise DerivativesValidationError("Mark-price record identity mismatch.")
        try:
            timestamp = utc_datetime(record.timestamp, "timestamp")
        except ValueError as exc:
            raise DerivativesValidationError(str(exc)) from exc
        if timestamp in seen:
            raise DuplicateDerivativeRecordError("Duplicate mark-price timestamp.")
        seen.add(timestamp)
        if not math.isfinite(record.mark_price) or record.mark_price <= 0:
            raise DerivativesValidationError("Mark price must be finite and positive.")
        for name, value in (
            ("index_price", record.index_price),
            ("estimated_settle_price", record.estimated_settle_price),
        ):
            if value is not None and (not math.isfinite(value) or value <= 0):
                raise DerivativesValidationError(f"{name} must be finite and positive when supplied.")
    return tuple(sorted(values, key=lambda item: item.timestamp))


def validate_basis_records(
    records: Iterable[BasisRecord], *, symbol: str
) -> tuple[BasisRecord, ...]:
    normalized_symbol = normalize_symbol(symbol)
    values = tuple(records)
    seen: set[datetime] = set()
    for record in values:
        if record.symbol != normalized_symbol or record.market_type is not MarketType.PERPETUAL:
            raise DerivativesValidationError("Basis record identity mismatch.")
        timestamp = utc_datetime(record.timestamp, "timestamp")
        if timestamp in seen:
            raise DuplicateDerivativeRecordError("Duplicate basis timestamp.")
        seen.add(timestamp)
        if record.perpetual_price <= 0 or record.index_price <= 0:
            raise DerivativesValidationError("Basis prices must be positive.")
        if not all(math.isfinite(value) for value in (record.perpetual_price, record.index_price, record.basis, record.basis_pct)):
            raise DerivativesValidationError("Basis values must be finite.")
        expected = record.perpetual_price - record.index_price
        expected_pct = expected / record.index_price
        if not math.isclose(record.basis, expected, rel_tol=1e-12, abs_tol=1e-12):
            raise DerivativesValidationError("Basis amount does not reconcile with prices.")
        if not math.isclose(record.basis_pct, expected_pct, rel_tol=1e-12, abs_tol=1e-12):
            raise DerivativesValidationError("Basis percent does not reconcile with prices.")
    return tuple(sorted(values, key=lambda item: item.timestamp))


__all__ = [
    "MAX_ABS_FUNDING_RATE",
    "SUPPORTED_DERIVATIVES_TIMEFRAMES",
    "SUPPORTED_PERPETUAL_SYMBOLS",
    "DatasetConflictError",
    "DerivativesDataError",
    "DerivativesNetworkError",
    "DerivativesValidationError",
    "DuplicateDerivativeRecordError",
    "MissingDerivativeRecordError",
    "TimestampInversionError",
    "from_milliseconds",
    "milliseconds",
    "normalize_range",
    "normalize_symbol",
    "timeframe_delta",
    "validate_basis_records",
    "validate_funding_records",
    "validate_index_price_candles",
    "validate_mark_price_candles",
    "validate_mark_price_records",
    "validate_perpetual_candles",
    "validate_published_funding_estimates",
]
