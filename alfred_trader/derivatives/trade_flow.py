"""Point-in-time aggregate-trade, taker-flow, and CVD primitives.

Binance's ``m`` flag means *buyer is maker*.  Therefore ``m=True`` is an
aggressive SELL (the seller crossed the resting buyer), while ``m=False`` is
an aggressive BUY.  This mapping is deliberately centralized here because
reversing it would invert every flow and CVD feature.

The public USD-M ``/fapi/v1/aggTrades`` endpoint currently documents only the
most recent 48 hours and time-bounded requests shorter than one hour.  The
client below enforces that boundary and uses the existing read-only Binance
retry adapter.  Longer retention requires ALFRED's own forward archive; this
module never claims that unavailable history is zero.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any

from .events import DataQualityStatus, DerivativesEventMetadata
from .models import BINANCE_USDTM_SOURCE, MarketType, utc_datetime
from .transport import BinancePublicRestTransport
from .validation import (
    DerivativesValidationError,
    DuplicateDerivativeRecordError,
    TimestampInversionError,
    from_milliseconds,
    milliseconds,
    normalize_range,
    normalize_symbol,
)


AGGREGATE_TRADE_DATASET_VERSION = "aggregate-trades-v1"
BINANCE_AGGREGATE_TRADE_REST_RETENTION = timedelta(hours=48)
BINANCE_AGGREGATE_TRADE_RETENTION_NOTE = (
    "Binance public USD-M aggregate-trade REST history is source-limited to "
    "the most recent 48 hours; durable history begins when ALFRED archives it."
)
SUPPORTED_CVD_TIMEFRAMES = {
    "1m": timedelta(minutes=1),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
}


def _utc_now_milliseconds() -> datetime:
    value = datetime.now(timezone.utc)
    return value.replace(microsecond=(value.microsecond // 1_000) * 1_000)


class AggressorSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


def aggressor_side_from_buyer_is_maker(buyer_is_maker: bool) -> AggressorSide:
    """Map Binance maker semantics to the side that crossed the spread."""

    if not isinstance(buyer_is_maker, bool):
        raise TypeError("buyer_is_maker must be a boolean.")
    return AggressorSide.SELL if buyer_is_maker else AggressorSide.BUY


@dataclass(frozen=True)
class AggregateTradeRecord:
    metadata: DerivativesEventMetadata
    aggregate_trade_id: int
    price: float
    quantity: float
    first_trade_id: int
    last_trade_id: int
    buyer_is_maker: bool
    aggressor_side: AggressorSide
    normal_quantity: float | None = None

    def __post_init__(self) -> None:
        if self.metadata.event_type != "AGGREGATE_TRADE":
            raise ValueError("Aggregate trades require event_type=AGGREGATE_TRADE.")
        for name in ("aggregate_trade_id", "first_trade_id", "last_trade_id"):
            value = getattr(self, name)
            if not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer.")
        if self.first_trade_id > self.last_trade_id:
            raise ValueError("first_trade_id cannot exceed last_trade_id.")
        for name in ("price", "quantity"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive.")
            object.__setattr__(self, name, value)
        if self.normal_quantity is not None:
            normal = float(self.normal_quantity)
            if not math.isfinite(normal) or normal < 0:
                raise ValueError("normal_quantity must be finite and non-negative.")
            object.__setattr__(self, "normal_quantity", normal)
        expected = aggressor_side_from_buyer_is_maker(self.buyer_is_maker)
        if AggressorSide(self.aggressor_side) is not expected:
            raise ValueError("Aggressor side conflicts with Binance buyer-is-maker semantics.")
        object.__setattr__(self, "aggressor_side", expected)
        if (
            self.metadata.sequence is not None
            and self.metadata.sequence != self.aggregate_trade_id
        ):
            raise ValueError("Event sequence must match aggregate_trade_id when supplied.")

    @property
    def symbol(self) -> str:
        return self.metadata.symbol

    @property
    def trade_time(self) -> datetime:
        return self.metadata.event_time

    @property
    def notional(self) -> float:
        return self.price * self.quantity

    @property
    def signed_quantity(self) -> float:
        return self.quantity if self.aggressor_side is AggressorSide.BUY else -self.quantity

    @property
    def signed_notional(self) -> float:
        return self.notional if self.aggressor_side is AggressorSide.BUY else -self.notional


def _unwrap_stream_payload(payload: Mapping[str, object]) -> Mapping[str, object]:
    data = payload.get("data")
    if isinstance(data, Mapping):
        return data
    return payload


def parse_binance_aggregate_trade(
    payload: Mapping[str, object],
    *,
    received_time: datetime,
    stored_time: datetime | None = None,
    symbol: str | None = None,
    dataset_id: str | None = None,
    dataset_version: str | None = None,
    point_in_time_available_at: datetime | None = None,
) -> AggregateTradeRecord:
    """Parse one REST or websocket aggregate trade into a typed event.

    Websocket replays should leave ``point_in_time_available_at`` unset so the
    local receive clock gates decisions.  A historical REST archive may pass
    the exchange trade time explicitly because the trade was public then; the
    choice remains visible in metadata rather than being inferred silently.
    """

    row = _unwrap_stream_payload(payload)
    try:
        event_kind = row.get("e")
        if event_kind is not None and event_kind != "aggTrade":
            raise DerivativesValidationError("Payload is not a Binance aggregate trade.")
        symbol_value = row.get("s", symbol)
        if not isinstance(symbol_value, str):
            raise DerivativesValidationError("Aggregate trade symbol is missing.")
        normalized_symbol = normalize_symbol(symbol_value)
        if symbol is not None and normalized_symbol != normalize_symbol(symbol):
            raise DerivativesValidationError("Aggregate trade symbol mismatch.")
        symbol_type = row.get("st")
        if symbol_type is not None and int(symbol_type) != 1:
            raise DerivativesValidationError("Aggregate trade is not a USD-M event.")
        trade_time = from_milliseconds(int(row["T"]))
        aggregate_id = int(row["a"])
        buyer_is_maker = row["m"]
        if not isinstance(buyer_is_maker, bool):
            raise DerivativesValidationError("Aggregate trade maker flag must be boolean.")
        normal_raw = row.get("nq")
        normal_quantity = None if normal_raw in (None, "") else float(normal_raw)
        price = float(row["p"])
        quantity = float(row["q"])
        first_trade_id = int(row["f"])
        last_trade_id = int(row["l"])
    except DerivativesValidationError:
        raise
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise DerivativesValidationError("Malformed Binance aggregate-trade payload.") from exc

    received = utc_datetime(received_time, "received_time")
    stored = utc_datetime(stored_time or received, "stored_time")
    available = utc_datetime(
        point_in_time_available_at or received,
        "point_in_time_available_at",
    )
    version = dataset_version
    if dataset_id is not None and version is None:
        version = AGGREGATE_TRADE_DATASET_VERSION
    metadata = DerivativesEventMetadata(
        source=BINANCE_USDTM_SOURCE,
        symbol=normalized_symbol,
        market_type=MarketType.PERPETUAL,
        event_type="AGGREGATE_TRADE",
        event_time=trade_time,
        received_time=received,
        stored_time=stored,
        point_in_time_available_at=available,
        sequence=aggregate_id,
        dataset_id=dataset_id,
        dataset_version=version,
        quality_status=DataQualityStatus.VALID,
    )
    return AggregateTradeRecord(
        metadata=metadata,
        aggregate_trade_id=aggregate_id,
        price=price,
        quantity=quantity,
        normal_quantity=normal_quantity,
        first_trade_id=first_trade_id,
        last_trade_id=last_trade_id,
        buyer_is_maker=buyer_is_maker,
        aggressor_side=aggressor_side_from_buyer_is_maker(buyer_is_maker),
    )


def validate_aggregate_trades(
    records: Iterable[AggregateTradeRecord],
    *,
    symbol: str | None = None,
    reject_inversions: bool = True,
) -> tuple[AggregateTradeRecord, ...]:
    values = tuple(records)
    expected_symbol = normalize_symbol(symbol) if symbol is not None else None
    seen: set[int] = set()
    previous_key: tuple[datetime, int] | None = None
    for record in values:
        if not isinstance(record, AggregateTradeRecord):
            raise DerivativesValidationError("Unexpected aggregate-trade record type.")
        if expected_symbol is None:
            expected_symbol = record.symbol
        if record.symbol != expected_symbol:
            raise DerivativesValidationError("Aggregate trades mix symbols.")
        if record.aggregate_trade_id in seen:
            raise DuplicateDerivativeRecordError(
                f"Duplicate aggregate trade ID {record.aggregate_trade_id}."
            )
        seen.add(record.aggregate_trade_id)
        key = (record.trade_time, record.aggregate_trade_id)
        if reject_inversions and previous_key is not None and key <= previous_key:
            raise TimestampInversionError("Aggregate trades are not strictly chronological.")
        previous_key = key
    return tuple(sorted(values, key=lambda item: (item.trade_time, item.aggregate_trade_id)))


class BinanceAggregateTradeClient:
    """Bounded public REST collector with explicit 48-hour source retention."""

    limit = 1_000
    maximum_time_query = timedelta(hours=1) - timedelta(milliseconds=1)

    def __init__(
        self,
        transport: BinancePublicRestTransport | None = None,
        *,
        clock: Any = _utc_now_milliseconds,
    ) -> None:
        self._transport = transport or BinancePublicRestTransport()
        self._clock = clock

    @property
    def source(self) -> str:
        return BINANCE_USDTM_SOURCE

    def fetch(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        *,
        dataset_id: str | None = None,
        dataset_version: str = AGGREGATE_TRADE_DATASET_VERSION,
    ) -> tuple[AggregateTradeRecord, ...]:
        normalized_symbol = normalize_symbol(symbol)
        normalized_start, normalized_end = normalize_range(start, end)
        requested_at = utc_datetime(self._clock(), "clock")
        if normalized_end > requested_at:
            raise DerivativesValidationError("Aggregate-trade range cannot end in the future.")
        if normalized_start < requested_at - BINANCE_AGGREGATE_TRADE_REST_RETENTION:
            raise DerivativesValidationError(BINANCE_AGGREGATE_TRADE_RETENTION_NOTE)

        rows: list[Mapping[str, object]] = []
        cursor = normalized_start
        while cursor < normalized_end:
            chunk_end = min(cursor + self.maximum_time_query, normalized_end)
            page = self._request_time_page(normalized_symbol, cursor, chunk_end)
            rows.extend(self._rows_before(page, chunk_end))
            if len(page) >= self.limit and page:
                last_id = self._aggregate_id(page[-1])
                while True:
                    next_page = self._request_id_page(normalized_symbol, last_id + 1)
                    if not next_page:
                        break
                    in_chunk = self._rows_before(next_page, chunk_end)
                    rows.extend(in_chunk)
                    last_id = self._aggregate_id(next_page[-1])
                    if len(next_page) < self.limit or len(in_chunk) < len(next_page):
                        break
            cursor = chunk_end

        received = utc_datetime(self._clock(), "clock")
        parsed = tuple(
            parse_binance_aggregate_trade(
                row,
                received_time=received,
                stored_time=received,
                symbol=normalized_symbol,
                dataset_id=dataset_id,
                dataset_version=dataset_version if dataset_id is not None else None,
                # Public market trades were observable at their exchange time.
                point_in_time_available_at=from_milliseconds(int(row["T"])),
            )
            for row in rows
            if normalized_start <= from_milliseconds(int(row["T"])) < normalized_end
        )
        return validate_aggregate_trades(parsed, symbol=normalized_symbol)

    def _request_time_page(
        self, symbol: str, start: datetime, end: datetime
    ) -> list[Mapping[str, object]]:
        payload = self._transport.get_json(
            "/fapi/v1/aggTrades",
            {
                "symbol": symbol,
                "startTime": milliseconds(start),
                "endTime": milliseconds(end) - 1,
                "limit": self.limit,
            },
            weight=20,
        )
        return self._validate_page(payload)

    def _request_id_page(self, symbol: str, from_id: int) -> list[Mapping[str, object]]:
        payload = self._transport.get_json(
            "/fapi/v1/aggTrades",
            {"symbol": symbol, "fromId": from_id, "limit": self.limit},
            weight=20,
        )
        return self._validate_page(payload)

    @staticmethod
    def _validate_page(payload: object) -> list[Mapping[str, object]]:
        if not isinstance(payload, list) or any(not isinstance(row, Mapping) for row in payload):
            raise DerivativesValidationError("Binance returned malformed aggregate trades.")
        return list(payload)

    @staticmethod
    def _aggregate_id(row: Mapping[str, object]) -> int:
        try:
            return int(row["a"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise DerivativesValidationError("Aggregate trade ID is malformed.") from exc

    @staticmethod
    def _rows_before(
        rows: Iterable[Mapping[str, object]], end: datetime
    ) -> list[Mapping[str, object]]:
        end_ms = milliseconds(end)
        result: list[Mapping[str, object]] = []
        for row in rows:
            try:
                event_ms = int(row["T"])
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise DerivativesValidationError("Aggregate trade timestamp is malformed.") from exc
            if event_ms < end_ms:
                result.append(row)
        return result


@dataclass(frozen=True)
class TradeFlowBar:
    symbol: str
    timeframe: str
    start_time: datetime
    end_time: datetime
    available_at: datetime
    trade_count: int
    aggressive_buy_quantity: float
    aggressive_sell_quantity: float
    aggressive_buy_notional: float
    aggressive_sell_notional: float
    delta_quantity: float
    delta_notional: float
    quantity_imbalance: float | None
    notional_imbalance: float | None
    continuous_cvd_quantity: float
    continuous_cvd_notional: float
    session_cvd_quantity: float
    session_cvd_notional: float
    rolling_cvd_quantity: float
    rolling_cvd_notional: float
    rolling_window_bars: int

    def __post_init__(self) -> None:
        normalize_symbol(self.symbol)
        if self.timeframe not in SUPPORTED_CVD_TIMEFRAMES:
            raise ValueError("Unsupported CVD timeframe.")
        start = utc_datetime(self.start_time, "start_time")
        end = utc_datetime(self.end_time, "end_time")
        available = utc_datetime(self.available_at, "available_at")
        if end <= start or available < end:
            raise ValueError("Trade-flow bar clocks are invalid.")
        if self.trade_count <= 0 or self.rolling_window_bars <= 0:
            raise ValueError("Trade-flow bar counts must be positive.")

    @property
    def aggressive_buy_share(self) -> float | None:
        total = self.aggressive_buy_notional + self.aggressive_sell_notional
        return None if total <= 0 else self.aggressive_buy_notional / total


def _bar_start(value: datetime, interval: timedelta) -> datetime:
    timestamp_ms = milliseconds(value)
    interval_ms = int(interval.total_seconds() * 1_000)
    return from_milliseconds((timestamp_ms // interval_ms) * interval_ms)


def aggregate_trade_flow(
    records: Iterable[AggregateTradeRecord],
    timeframe: str,
    *,
    rolling_window_bars: int = 12,
) -> tuple[TradeFlowBar, ...]:
    """Aggregate observed trades without fabricating empty intervals."""

    try:
        interval = SUPPORTED_CVD_TIMEFRAMES[timeframe]
    except KeyError as exc:
        raise DerivativesValidationError(
            f"CVD timeframe must be one of {tuple(SUPPORTED_CVD_TIMEFRAMES)}."
        ) from exc
    if rolling_window_bars <= 0:
        raise ValueError("rolling_window_bars must be positive.")
    values = validate_aggregate_trades(records)
    if not values:
        return ()

    grouped: dict[datetime, list[AggregateTradeRecord]] = defaultdict(list)
    for record in values:
        grouped[_bar_start(record.trade_time, interval)].append(record)

    continuous_quantity = 0.0
    continuous_notional = 0.0
    session_day = None
    session_quantity = 0.0
    session_notional = 0.0
    rolling_quantity: deque[float] = deque(maxlen=rolling_window_bars)
    rolling_notional: deque[float] = deque(maxlen=rolling_window_bars)
    bars: list[TradeFlowBar] = []
    for start_time in sorted(grouped):
        trades = grouped[start_time]
        buy_quantity = sum(
            item.quantity for item in trades if item.aggressor_side is AggressorSide.BUY
        )
        sell_quantity = sum(
            item.quantity for item in trades if item.aggressor_side is AggressorSide.SELL
        )
        buy_notional = sum(
            item.notional for item in trades if item.aggressor_side is AggressorSide.BUY
        )
        sell_notional = sum(
            item.notional for item in trades if item.aggressor_side is AggressorSide.SELL
        )
        delta_quantity = buy_quantity - sell_quantity
        delta_notional = buy_notional - sell_notional
        continuous_quantity += delta_quantity
        continuous_notional += delta_notional
        current_day = start_time.date()
        if current_day != session_day:
            session_day = current_day
            session_quantity = 0.0
            session_notional = 0.0
        session_quantity += delta_quantity
        session_notional += delta_notional
        rolling_quantity.append(delta_quantity)
        rolling_notional.append(delta_notional)
        total_quantity = buy_quantity + sell_quantity
        total_notional = buy_notional + sell_notional
        end_time = start_time + interval
        available_at = max(
            end_time,
            max(item.metadata.point_in_time_available_at for item in trades),
        )
        bars.append(
            TradeFlowBar(
                symbol=values[0].symbol,
                timeframe=timeframe,
                start_time=start_time,
                end_time=end_time,
                available_at=available_at,
                trade_count=len(trades),
                aggressive_buy_quantity=buy_quantity,
                aggressive_sell_quantity=sell_quantity,
                aggressive_buy_notional=buy_notional,
                aggressive_sell_notional=sell_notional,
                delta_quantity=delta_quantity,
                delta_notional=delta_notional,
                quantity_imbalance=(
                    delta_quantity / total_quantity if total_quantity > 0 else None
                ),
                notional_imbalance=(
                    delta_notional / total_notional if total_notional > 0 else None
                ),
                continuous_cvd_quantity=continuous_quantity,
                continuous_cvd_notional=continuous_notional,
                session_cvd_quantity=session_quantity,
                session_cvd_notional=session_notional,
                rolling_cvd_quantity=sum(rolling_quantity),
                rolling_cvd_notional=sum(rolling_notional),
                rolling_window_bars=rolling_window_bars,
            )
        )
    return tuple(bars)


@dataclass(frozen=True)
class TradeFlowFeatures:
    symbol: str
    as_of: datetime
    timeframe: str
    source_bar_end: datetime
    aggressive_buy_quantity: float
    aggressive_sell_quantity: float
    aggressive_buy_notional: float
    aggressive_sell_notional: float
    aggressive_buy_share: float | None
    quantity_imbalance: float | None
    notional_imbalance: float | None
    continuous_cvd_quantity: float
    continuous_cvd_notional: float
    session_cvd_quantity: float
    session_cvd_notional: float
    rolling_cvd_quantity: float
    rolling_cvd_notional: float


def trade_flow_features_as_of(
    bars: Iterable[TradeFlowBar], as_of: datetime
) -> TradeFlowFeatures | None:
    """Return only a fully closed bar available at the decision timestamp."""

    normalized_as_of = utc_datetime(as_of, "as_of")
    eligible = tuple(
        bar
        for bar in bars
        if bar.end_time <= normalized_as_of and bar.available_at <= normalized_as_of
    )
    if not eligible:
        return None
    bar = max(eligible, key=lambda item: (item.end_time, item.available_at))
    return TradeFlowFeatures(
        symbol=bar.symbol,
        as_of=normalized_as_of,
        timeframe=bar.timeframe,
        source_bar_end=bar.end_time,
        aggressive_buy_quantity=bar.aggressive_buy_quantity,
        aggressive_sell_quantity=bar.aggressive_sell_quantity,
        aggressive_buy_notional=bar.aggressive_buy_notional,
        aggressive_sell_notional=bar.aggressive_sell_notional,
        aggressive_buy_share=bar.aggressive_buy_share,
        quantity_imbalance=bar.quantity_imbalance,
        notional_imbalance=bar.notional_imbalance,
        continuous_cvd_quantity=bar.continuous_cvd_quantity,
        continuous_cvd_notional=bar.continuous_cvd_notional,
        session_cvd_quantity=bar.session_cvd_quantity,
        session_cvd_notional=bar.session_cvd_notional,
        rolling_cvd_quantity=bar.rolling_cvd_quantity,
        rolling_cvd_notional=bar.rolling_cvd_notional,
    )


__all__ = [
    "AGGREGATE_TRADE_DATASET_VERSION",
    "BINANCE_AGGREGATE_TRADE_REST_RETENTION",
    "BINANCE_AGGREGATE_TRADE_RETENTION_NOTE",
    "SUPPORTED_CVD_TIMEFRAMES",
    "AggressorSide",
    "AggregateTradeRecord",
    "BinanceAggregateTradeClient",
    "TradeFlowBar",
    "TradeFlowFeatures",
    "aggregate_trade_flow",
    "aggressor_side_from_buyer_is_maker",
    "parse_binance_aggregate_trade",
    "trade_flow_features_as_of",
    "validate_aggregate_trades",
]
