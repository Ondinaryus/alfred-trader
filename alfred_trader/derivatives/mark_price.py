"""Strict mark-price alignment without trade-price substitution."""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Sequence

from .models import (
    IndexPriceCandle,
    MarkPriceCandle,
    MarkPriceRecord,
    PerpetualCandle,
    utc_datetime,
)
from .validation import (
    DerivativesValidationError,
    MissingDerivativeRecordError,
    validate_index_price_candles,
    validate_mark_price_candles,
    validate_mark_price_records,
    validate_perpetual_candles,
)


def _identity(candles: Sequence[object]) -> tuple[str, str]:
    first = candles[0]
    try:
        return str(getattr(first, "symbol")), str(getattr(first, "timeframe"))
    except (AttributeError, TypeError) as exc:
        raise DerivativesValidationError("Price alignment received an invalid candle.") from exc


def align_mark_price_candles(
    perpetual_candles: Iterable[PerpetualCandle],
    mark_price_candles: Iterable[MarkPriceCandle],
    *,
    require_complete: bool = True,
    reject_unmatched: bool = True,
) -> tuple[MarkPriceCandle, ...]:
    """Order marks one-for-one with perpetual trade candles by bar open time.

    A missing mark is never replaced with the perpetual trade price.  Matching
    bars must also have the same close timestamp, symbol, and timeframe.
    """

    perpetual_values = tuple(perpetual_candles)
    mark_values = tuple(mark_price_candles)
    if not perpetual_values:
        if mark_values and reject_unmatched:
            raise DerivativesValidationError(
                "Mark-price candles were supplied without reference perpetual candles."
            )
        return ()
    symbol, timeframe = _identity(perpetual_values)
    references = validate_perpetual_candles(
        perpetual_values,
        symbol=symbol,
        timeframe=timeframe,
        require_contiguous=False,
        reject_inversions=True,
    )
    marks = validate_mark_price_candles(
        mark_values,
        symbol=symbol,
        timeframe=timeframe,
        require_contiguous=False,
        reject_inversions=True,
    )
    by_open = {item.open_time: item for item in marks}
    reference_times = {item.open_time for item in references}
    if reject_unmatched:
        extra = next((item for item in marks if item.open_time not in reference_times), None)
        if extra is not None:
            raise DerivativesValidationError(
                f"Mark-price candle at {extra.open_time.isoformat()} has no perpetual candle."
            )

    aligned: list[MarkPriceCandle] = []
    for reference in references:
        mark = by_open.get(reference.open_time)
        if mark is None:
            if require_complete:
                raise MissingDerivativeRecordError(
                    "Historical mark price unavailable at "
                    f"{reference.open_time.isoformat()}; trade price was not substituted."
                )
            continue
        if mark.close_time != reference.close_time:
            raise DerivativesValidationError(
                f"Mark-price candle at {mark.open_time.isoformat()} has a mismatched close time."
            )
        aligned.append(mark)
    return tuple(aligned)


def build_mark_price_records(
    mark_price_candles: Iterable[MarkPriceCandle],
    index_price_candles: Iterable[IndexPriceCandle] | None = None,
    *,
    require_complete: bool = True,
    reject_unmatched: bool = True,
) -> tuple[MarkPriceRecord, ...]:
    """Create close-time observations from matching mark and index bars.

    Passing ``None`` for index candles explicitly creates mark-only records.
    Passing a collection asserts that index history was requested; a missing
    match then raises by default instead of silently substituting another price.
    """

    mark_values = tuple(mark_price_candles)
    index_values = None if index_price_candles is None else tuple(index_price_candles)
    if not mark_values:
        if index_values and reject_unmatched:
            raise DerivativesValidationError(
                "Index-price candles were supplied without mark-price candles."
            )
        return ()
    symbol, timeframe = _identity(mark_values)
    marks = validate_mark_price_candles(
        mark_values,
        symbol=symbol,
        timeframe=timeframe,
        require_contiguous=False,
        reject_inversions=True,
    )

    indexes_by_open: dict[datetime, IndexPriceCandle] = {}
    if index_values is not None:
        indexes = validate_index_price_candles(
            index_values,
            symbol=symbol,
            timeframe=timeframe,
            require_contiguous=False,
            reject_inversions=True,
        )
        indexes_by_open = {item.open_time: item for item in indexes}
        mark_times = {item.open_time for item in marks}
        if reject_unmatched:
            extra = next((item for item in indexes if item.open_time not in mark_times), None)
            if extra is not None:
                raise DerivativesValidationError(
                    f"Index-price candle at {extra.open_time.isoformat()} has no mark-price candle."
                )

    result: list[MarkPriceRecord] = []
    for mark in marks:
        index = indexes_by_open.get(mark.open_time)
        if index_values is not None and index is None and require_complete:
            raise MissingDerivativeRecordError(
                f"Index price unavailable for mark bar at {mark.open_time.isoformat()}."
            )
        if index is not None and index.close_time != mark.close_time:
            raise DerivativesValidationError(
                f"Index and mark bars at {mark.open_time.isoformat()} close at different times."
            )
        result.append(
            MarkPriceRecord(
                symbol=symbol,
                timestamp=utc_datetime(mark.close_time, "mark close_time"),
                mark_price=float(mark.close),
                index_price=None if index is None else float(index.close),
                source=mark.source,
            )
        )
    return validate_mark_price_records(result, symbol=symbol)


def mark_price_as_of(
    records: Iterable[MarkPriceRecord],
    at: datetime,
) -> MarkPriceRecord | None:
    """Return the newest complete mark observation available by ``at``."""

    values = tuple(records)
    try:
        cutoff = utc_datetime(at, "as_of")
    except (AttributeError, TypeError, ValueError) as exc:
        raise DerivativesValidationError(str(exc)) from exc
    if not values:
        return None
    if any(not isinstance(item, MarkPriceRecord) for item in values):
        raise DerivativesValidationError("mark_price_as_of requires MarkPriceRecord values.")
    validated = validate_mark_price_records(values, symbol=values[0].symbol)
    eligible = (item for item in validated if item.timestamp <= cutoff)
    return max(eligible, key=lambda item: item.timestamp, default=None)


def mark_value_as_of(records: Iterable[MarkPriceRecord], at: datetime) -> float | None:
    """Return just the point-in-time mark value, if one is available."""

    record = mark_price_as_of(records, at)
    return None if record is None else record.mark_price


align_mark_prices = align_mark_price_candles
align_mark_and_index_prices = build_mark_price_records
align_mark_price_records = build_mark_price_records


__all__ = [
    "align_mark_and_index_prices",
    "align_mark_price_candles",
    "align_mark_price_records",
    "align_mark_prices",
    "build_mark_price_records",
    "mark_price_as_of",
    "mark_value_as_of",
]
