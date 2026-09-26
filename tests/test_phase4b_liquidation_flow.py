from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.derivatives.events import DataQualityStatus
from alfred_trader.derivatives.liquidation_flow import (
    BINANCE_FORCE_ORDER_COVERAGE_NOTE,
    BINANCE_FORCE_ORDER_RETENTION_NOTE,
    ForcedOrderSide,
    LiquidatedPositionSide,
    cluster_liquidations,
    liquidated_position_from_forced_order_side,
    liquidation_features_as_of,
    parse_binance_force_order,
    parse_binance_force_orders,
    validate_observed_liquidations,
)
from alfred_trader.derivatives.validation import (
    DerivativesValidationError,
    DuplicateDerivativeRecordError,
    TimestampInversionError,
)


UTC = timezone.utc
START = datetime(2026, 1, 1, tzinfo=UTC)


def _payload(
    offset_seconds: int,
    *,
    side: str = "SELL",
    quantity: float = 2.0,
    price: float = 100.0,
    symbol: str = "BTCUSDT",
) -> dict[str, object]:
    when = START + timedelta(seconds=offset_seconds)
    timestamp = int(when.timestamp() * 1_000)
    return {
        "e": "forceOrder",
        "E": timestamp + 2,
        "o": {
            "s": symbol,
            "S": side,
            "o": "LIMIT",
            "f": "IOC",
            "q": str(quantity),
            "p": str(price),
            "ap": str(price + 1),
            "X": "FILLED",
            "l": str(quantity),
            "z": str(quantity),
            "T": timestamp,
        },
        "ps": symbol,
        "st": 1,
    }


def _record(
    offset_seconds: int,
    *,
    side: str = "SELL",
    quantity: float = 2.0,
    price: float = 100.0,
    received_offset_seconds: int | None = None,
):
    receive_offset = (
        offset_seconds + 1
        if received_offset_seconds is None
        else received_offset_seconds
    )
    return parse_binance_force_order(
        _payload(offset_seconds, side=side, quantity=quantity, price=price),
        received_time=START + timedelta(seconds=receive_offset),
    )


def test_forced_order_side_maps_to_liquidated_position_not_execution_bias():
    assert (
        liquidated_position_from_forced_order_side(ForcedOrderSide.SELL)
        is LiquidatedPositionSide.LONG
    )
    assert (
        liquidated_position_from_forced_order_side(ForcedOrderSide.BUY)
        is LiquidatedPositionSide.SHORT
    )


def test_force_order_parser_marks_stream_source_limited_and_calculates_notional():
    record = parse_binance_force_order(
        {"stream": "!forceOrder@arr", "data": _payload(1, quantity=2, price=100)},
        received_time=START + timedelta(seconds=2),
        dataset_id="observed-liquidations-btc",
    )
    assert record.forced_order_side is ForcedOrderSide.SELL
    assert record.liquidated_position_side is LiquidatedPositionSide.LONG
    assert record.observed_filled_quantity == pytest.approx(2)
    assert record.observed_execution_price == pytest.approx(101)
    assert record.observed_notional == pytest.approx(202)
    assert record.metadata.quality_status is DataQualityStatus.SOURCE_LIMITED
    assert record.metadata.dataset_version == "observed-force-order-v1"


def test_force_buy_is_observed_short_liquidation():
    record = _record(1, side="BUY")
    assert record.liquidated_position_side is LiquidatedPositionSide.SHORT


def test_all_market_array_parser_preserves_chronology():
    records = parse_binance_force_orders(
        {"stream": "!forceOrder@arr", "data": [_payload(1), _payload(2, side="BUY")]},
        received_time=START + timedelta(seconds=3),
    )
    assert len(records) == 2
    assert records[0].trade_time < records[1].trade_time


def test_force_order_rejects_coin_m_and_pair_mismatch():
    with pytest.raises(DerivativesValidationError, match="USD-M"):
        parse_binance_force_order(
            {**_payload(1), "st": 2}, received_time=START + timedelta(seconds=2)
        )
    with pytest.raises(DerivativesValidationError, match="symbol and pair"):
        parse_binance_force_order(
            {**_payload(1), "ps": "ETHUSDT"},
            received_time=START + timedelta(seconds=2),
        )


def test_liquidation_validation_detects_duplicate_and_inversion():
    first = _record(1)
    second = _record(2)
    with pytest.raises(DuplicateDerivativeRecordError):
        validate_observed_liquidations((first, first))
    with pytest.raises(TimestampInversionError):
        validate_observed_liquidations((second, first))


def test_cluster_and_cascade_thresholds_are_explicit():
    records = (
        _record(1, side="SELL", quantity=2, price=100),
        _record(3, side="SELL", quantity=3, price=100),
        _record(5, side="BUY", quantity=1, price=100),
        _record(30, side="BUY", quantity=10, price=100),
    )
    clusters = cluster_liquidations(
        records,
        maximum_gap=timedelta(seconds=10),
        cascade_min_events=3,
        cascade_min_notional=500,
    )
    assert len(clusters) == 2
    assert clusters[0].event_count == 3
    assert clusters[0].is_cascade
    assert clusters[0].dominant_liquidated_side is LiquidatedPositionSide.LONG
    assert not clusters[1].is_cascade


def test_liquidation_features_separate_long_and_short_notional():
    features = liquidation_features_as_of(
        (_record(1, side="SELL", quantity=2), _record(2, side="BUY", quantity=1)),
        symbol="BTCUSDT",
        as_of=START + timedelta(seconds=5),
        lookback=timedelta(minutes=1),
        cascade_min_events=2,
    )
    assert features.observed_event_count == 2
    assert features.long_liquidation_notional == pytest.approx(202)
    assert features.short_liquidation_notional == pytest.approx(101)
    assert features.long_short_notional_imbalance == pytest.approx(1 / 3)
    assert features.cascade_count == 1
    assert features.source_limited


def test_future_or_not_yet_received_liquidation_cannot_enter_features():
    known = _record(1, received_offset_seconds=2)
    late = _record(2, quantity=100, received_offset_seconds=20)
    future = _record(30, quantity=100)
    as_of = START + timedelta(seconds=10)
    base = liquidation_features_as_of(
        (known,), symbol="BTCUSDT", as_of=as_of, lookback=timedelta(minutes=1)
    )
    with_hidden = liquidation_features_as_of(
        (known, late, future),
        symbol="BTCUSDT",
        as_of=as_of,
        lookback=timedelta(minutes=1),
    )
    assert base == with_hidden


def test_observed_liquidation_disclosures_never_claim_complete_history():
    assert "SOURCE_LIMITED" in BINANCE_FORCE_ORDER_COVERAGE_NOTE
    assert "not a complete tape" in BINANCE_FORCE_ORDER_COVERAGE_NOTE
    assert "No public historical" in BINANCE_FORCE_ORDER_RETENTION_NOTE


def test_unfilled_observed_order_does_not_fabricate_executed_notional():
    payload = _payload(1)
    order = payload["o"]
    assert isinstance(order, dict)
    order["ap"] = "0"
    order["l"] = "0"
    order["z"] = "0"
    order["X"] = "NEW"
    record = parse_binance_force_order(
        payload, received_time=START + timedelta(seconds=2)
    )
    assert record.observed_execution_price is None
    assert record.observed_notional == 0.0
    assert record.order_notional == pytest.approx(200.0)

