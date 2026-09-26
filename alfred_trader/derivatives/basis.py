"""Point-in-time perpetual/index basis construction."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Iterable

from .models import (
    BINANCE_USDTM_SOURCE,
    BasisRecord,
    IndexPriceCandle,
    MarkPriceCandle,
    MarkPriceRecord,
    PerpetualCandle,
    utc_datetime,
)
from .validation import (
    DerivativesValidationError,
    MissingDerivativeRecordError,
    validate_basis_records,
    validate_index_price_candles,
    validate_mark_price_candles,
    validate_mark_price_records,
    validate_perpetual_candles,
)


def calculate_basis(perpetual_price: float, index_price: float) -> tuple[float, float]:
    """Return ``(absolute_basis, basis_fraction)`` for two positive prices."""

    perpetual = float(perpetual_price)
    index = float(index_price)
    if not math.isfinite(perpetual) or perpetual <= 0:
        raise DerivativesValidationError("Perpetual price must be finite and positive.")
    if not math.isfinite(index) or index <= 0:
        raise DerivativesValidationError("Index price must be finite and positive.")
    amount = perpetual - index
    return amount, amount / index


def build_basis_records(
    perpetual_candles: Iterable[PerpetualCandle | MarkPriceCandle],
    index_price_candles: Iterable[IndexPriceCandle],
    *,
    require_complete: bool = True,
    reject_unmatched: bool = True,
) -> tuple[BasisRecord, ...]:
    """Align perpetual/mark closes to index closes and calculate basis.

    The timestamp is the shared bar close, so the value cannot enter a feature
    view before both bars are complete.  Missing index prices are never filled
    with trade or mark prices.
    """

    perpetual_values = tuple(perpetual_candles)
    index_values = tuple(index_price_candles)
    if not perpetual_values:
        if index_values and reject_unmatched:
            raise DerivativesValidationError(
                "Index-price candles were supplied without perpetual price candles."
            )
        return ()
    first = perpetual_values[0]
    symbol = first.symbol
    timeframe = first.timeframe
    if isinstance(first, PerpetualCandle):
        if any(not isinstance(item, PerpetualCandle) for item in perpetual_values):
            raise DerivativesValidationError("Basis input cannot mix perpetual and mark candles.")
        perpetual = validate_perpetual_candles(
            perpetual_values,  # type: ignore[arg-type]
            symbol=symbol,
            timeframe=timeframe,
            require_contiguous=False,
            reject_inversions=True,
        )
        source = BINANCE_USDTM_SOURCE
    elif isinstance(first, MarkPriceCandle):
        if any(not isinstance(item, MarkPriceCandle) for item in perpetual_values):
            raise DerivativesValidationError("Basis input cannot mix perpetual and mark candles.")
        perpetual = validate_mark_price_candles(
            perpetual_values,  # type: ignore[arg-type]
            symbol=symbol,
            timeframe=timeframe,
            require_contiguous=False,
            reject_inversions=True,
        )
        source = first.source
    else:
        raise DerivativesValidationError(
            "Basis requires PerpetualCandle or MarkPriceCandle inputs."
        )

    indexes = validate_index_price_candles(
        index_values,
        symbol=symbol,
        timeframe=timeframe,
        require_contiguous=False,
        reject_inversions=True,
    )
    indexes_by_open = {item.open_time: item for item in indexes}
    perpetual_times = {item.open_time for item in perpetual}
    if reject_unmatched:
        extra = next((item for item in indexes if item.open_time not in perpetual_times), None)
        if extra is not None:
            raise DerivativesValidationError(
                f"Index-price candle at {extra.open_time.isoformat()} has no perpetual price candle."
            )

    records: list[BasisRecord] = []
    for price_candle in perpetual:
        index_candle = indexes_by_open.get(price_candle.open_time)
        if index_candle is None:
            if require_complete:
                raise MissingDerivativeRecordError(
                    f"Index price unavailable at {price_candle.open_time.isoformat()}; "
                    "basis was not fabricated."
                )
            continue
        if price_candle.close_time != index_candle.close_time:
            raise DerivativesValidationError(
                f"Perpetual and index bars at {price_candle.open_time.isoformat()} "
                "close at different times."
            )
        amount, fraction = calculate_basis(price_candle.close, index_candle.close)
        records.append(
            BasisRecord(
                symbol=symbol,
                timestamp=utc_datetime(price_candle.close_time, "basis timestamp"),
                perpetual_price=float(price_candle.close),
                index_price=float(index_candle.close),
                basis=amount,
                basis_pct=fraction,
                source=source,
            )
        )
    return validate_basis_records(records, symbol=symbol)


def basis_from_mark_price_records(
    records: Iterable[MarkPriceRecord], *, require_index: bool = True
) -> tuple[BasisRecord, ...]:
    """Calculate basis from already aligned mark/index observations."""

    values = tuple(records)
    if not values:
        return ()
    validated = validate_mark_price_records(values, symbol=values[0].symbol)
    result: list[BasisRecord] = []
    for record in validated:
        if record.index_price is None:
            if require_index:
                raise MissingDerivativeRecordError(
                    f"Index price unavailable at {record.timestamp.isoformat()}; basis was not fabricated."
                )
            continue
        amount, fraction = calculate_basis(record.mark_price, record.index_price)
        result.append(
            BasisRecord(
                symbol=record.symbol,
                timestamp=record.timestamp,
                perpetual_price=record.mark_price,
                index_price=record.index_price,
                basis=amount,
                basis_pct=fraction,
                source=record.source,
            )
        )
    return validate_basis_records(result, symbol=values[0].symbol)


def basis_as_of(records: Iterable[BasisRecord], at: datetime) -> BasisRecord | None:
    """Return the latest completed basis observation available by ``at``."""

    values = tuple(records)
    try:
        cutoff = utc_datetime(at, "as_of")
    except (AttributeError, TypeError, ValueError) as exc:
        raise DerivativesValidationError(str(exc)) from exc
    if not values:
        return None
    if any(not isinstance(item, BasisRecord) for item in values):
        raise DerivativesValidationError("basis_as_of requires BasisRecord values.")
    validated = validate_basis_records(values, symbol=values[0].symbol)
    return max(
        (item for item in validated if item.timestamp <= cutoff),
        key=lambda item: item.timestamp,
        default=None,
    )


calculate_basis_records = build_basis_records
align_basis_records = build_basis_records


__all__ = [
    "align_basis_records",
    "basis_as_of",
    "basis_from_mark_price_records",
    "build_basis_records",
    "calculate_basis",
    "calculate_basis_records",
]
