from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.derivatives.events import DataQualityStatus
from alfred_trader.derivatives.trade_flow import (
    BINANCE_AGGREGATE_TRADE_RETENTION_NOTE,
    AggressorSide,
    BinanceAggregateTradeClient,
    aggregate_trade_flow,
    aggressor_side_from_buyer_is_maker,
    parse_binance_aggregate_trade,
    trade_flow_features_as_of,
    validate_aggregate_trades,
)
from alfred_trader.derivatives.validation import (
    DerivativesValidationError,
    DuplicateDerivativeRecordError,
    TimestampInversionError,
)


UTC = timezone.utc
START = datetime(2026, 1, 2, 0, 0, tzinfo=UTC)
RECEIVED = START + timedelta(hours=1)


def _payload(
    trade_id: int,
    offset: timedelta,
    *,
    price: float = 100.0,
    quantity: float = 1.0,
    buyer_is_maker: bool = False,
) -> dict[str, object]:
    when = START + offset
    return {
        "e": "aggTrade",
        "E": int(when.timestamp() * 1_000) + 2,
        "s": "BTCUSDT",
        "a": trade_id,
        "p": str(price),
        "q": str(quantity),
        "f": trade_id * 10,
        "l": trade_id * 10,
        "T": int(when.timestamp() * 1_000),
        "m": buyer_is_maker,
        "st": 1,
    }


def _record(
    trade_id: int,
    offset: timedelta,
    *,
    price: float = 100.0,
    quantity: float = 1.0,
    buyer_is_maker: bool = False,
    received_time: datetime = RECEIVED,
    available_at: datetime | None = None,
):
    return parse_binance_aggregate_trade(
        _payload(
            trade_id,
            offset,
            price=price,
            quantity=quantity,
            buyer_is_maker=buyer_is_maker,
        ),
        received_time=received_time,
        point_in_time_available_at=available_at,
    )


def test_buyer_is_maker_mapping_is_not_reversed():
    assert aggressor_side_from_buyer_is_maker(True) is AggressorSide.SELL
    assert aggressor_side_from_buyer_is_maker(False) is AggressorSide.BUY
    with pytest.raises(TypeError):
        aggressor_side_from_buyer_is_maker(1)  # type: ignore[arg-type]


def test_aggregate_trade_parser_preserves_quantity_notional_and_lineage():
    record = parse_binance_aggregate_trade(
        {"stream": "btcusdt@aggTrade", "data": _payload(7, timedelta(seconds=2), price=101, quantity=3)},
        received_time=RECEIVED,
        dataset_id="agg-btc-1",
    )
    assert record.aggregate_trade_id == 7
    assert record.aggressor_side is AggressorSide.BUY
    assert record.notional == pytest.approx(303.0)
    assert record.signed_quantity == pytest.approx(3.0)
    assert record.signed_notional == pytest.approx(303.0)
    assert record.metadata.dataset_version == "aggregate-trades-v1"
    assert record.metadata.sequence == 7
    assert record.metadata.quality_status is DataQualityStatus.VALID


def test_sell_aggressor_has_negative_signed_flow():
    record = _record(1, timedelta(seconds=1), quantity=2.5, buyer_is_maker=True)
    assert record.aggressor_side is AggressorSide.SELL
    assert record.signed_quantity == pytest.approx(-2.5)
    assert record.signed_notional == pytest.approx(-250.0)


def test_aggregate_validation_rejects_duplicate_and_out_of_order_events():
    first = _record(1, timedelta(seconds=1))
    second = _record(2, timedelta(seconds=2))
    with pytest.raises(DuplicateDerivativeRecordError):
        validate_aggregate_trades((first, first))
    with pytest.raises(TimestampInversionError):
        validate_aggregate_trades((second, first))


def test_trade_flow_bars_calculate_buy_sell_delta_imbalance_and_cvd():
    records = (
        _record(1, timedelta(seconds=5), quantity=2, price=100, buyer_is_maker=False),
        _record(2, timedelta(seconds=10), quantity=1, price=100, buyer_is_maker=True),
        _record(3, timedelta(minutes=1, seconds=1), quantity=4, price=100, buyer_is_maker=True),
    )
    bars = aggregate_trade_flow(records, "1m", rolling_window_bars=2)
    assert len(bars) == 2
    first, second = bars
    assert first.aggressive_buy_quantity == pytest.approx(2)
    assert first.aggressive_sell_quantity == pytest.approx(1)
    assert first.delta_quantity == pytest.approx(1)
    assert first.quantity_imbalance == pytest.approx(1 / 3)
    assert first.aggressive_buy_share == pytest.approx(2 / 3)
    assert first.continuous_cvd_quantity == pytest.approx(1)
    assert second.delta_quantity == pytest.approx(-4)
    assert second.continuous_cvd_quantity == pytest.approx(-3)
    assert second.rolling_cvd_quantity == pytest.approx(-3)


@pytest.mark.parametrize("timeframe", ("1m", "5m", "15m", "1h"))
def test_required_cvd_timeframes_are_supported(timeframe):
    bar = aggregate_trade_flow((_record(1, timedelta(seconds=1)),), timeframe)[0]
    assert bar.timeframe == timeframe
    assert bar.trade_count == 1


def test_session_cvd_resets_at_utc_day_boundary_but_continuous_does_not():
    before_midnight = _record(
        1,
        timedelta(hours=23, minutes=59, seconds=2),
        quantity=2,
        received_time=START + timedelta(days=2),
    )
    after_midnight = _record(
        2,
        timedelta(days=1, seconds=2),
        quantity=3,
        received_time=START + timedelta(days=2),
    )
    bars = aggregate_trade_flow((before_midnight, after_midnight), "1m")
    assert bars[-1].session_cvd_quantity == pytest.approx(3)
    assert bars[-1].continuous_cvd_quantity == pytest.approx(5)


def test_rolling_cvd_uses_declared_bar_count():
    records = tuple(
        _record(index + 1, timedelta(minutes=index, seconds=1), quantity=index + 1)
        for index in range(3)
    )
    bars = aggregate_trade_flow(records, "1m", rolling_window_bars=2)
    assert bars[-1].rolling_cvd_quantity == pytest.approx(2 + 3)
    assert bars[-1].continuous_cvd_quantity == pytest.approx(1 + 2 + 3)


def test_trade_flow_as_of_requires_closed_and_locally_available_bar():
    delayed = _record(
        1,
        timedelta(seconds=1),
        received_time=START + timedelta(minutes=2),
    )
    bar = aggregate_trade_flow((delayed,), "1m")[0]
    assert trade_flow_features_as_of((bar,), START + timedelta(minutes=1)) is None
    features = trade_flow_features_as_of((bar,), START + timedelta(minutes=2))
    assert features is not None
    assert features.source_bar_end == START + timedelta(minutes=1)


def test_future_trade_cannot_change_current_point_in_time_features():
    current = _record(
        1,
        timedelta(seconds=1),
        available_at=START + timedelta(seconds=1),
    )
    future = _record(
        2,
        timedelta(minutes=1, seconds=1),
        quantity=1000,
        buyer_is_maker=True,
        available_at=START + timedelta(minutes=1, seconds=1),
    )
    as_of = START + timedelta(minutes=1)
    first = trade_flow_features_as_of(aggregate_trade_flow((current,), "1m"), as_of)
    with_future = trade_flow_features_as_of(
        aggregate_trade_flow((current, future), "1m"), as_of
    )
    assert first == with_future


def test_aggregate_trade_parser_rejects_coin_m_or_wrong_event_type():
    with pytest.raises(DerivativesValidationError, match="USD-M"):
        parse_binance_aggregate_trade(
            {**_payload(1, timedelta()), "st": 2}, received_time=RECEIVED
        )
    with pytest.raises(DerivativesValidationError, match="not a Binance"):
        parse_binance_aggregate_trade(
            {**_payload(1, timedelta()), "e": "trade"}, received_time=RECEIVED
        )


class _FakeHistoricalClient:
    def __init__(self, pages):
        self.pages = iter(pages)
        self.calls = []

    def get_json(self, path, params, *, weight):
        self.calls.append((path, params, weight))
        return next(self.pages)


def _rest_payload(trade_id: int, when: datetime) -> dict[str, object]:
    payload = _payload(trade_id, when - START)
    payload.pop("e")
    payload.pop("E")
    payload.pop("s")
    payload.pop("st")
    return payload


def test_rest_collector_paginates_full_page_by_aggregate_id():
    now = START + timedelta(hours=2)
    rows = [
        _rest_payload(1, START + timedelta(seconds=1)),
        _rest_payload(2, START + timedelta(seconds=2)),
        _rest_payload(3, START + timedelta(seconds=3)),
    ]
    fake = _FakeHistoricalClient((rows[:2], rows[2:]))
    client = BinanceAggregateTradeClient(fake, clock=lambda: now)  # type: ignore[arg-type]
    client.limit = 2
    result = client.fetch(  # type: ignore[arg-type]
        "BTCUSDT", START, START + timedelta(minutes=1), dataset_id="agg-test"
    )
    assert [item.aggregate_trade_id for item in result] == [1, 2, 3]
    assert fake.calls[0][0] == "/fapi/v1/aggTrades"
    assert "startTime" in fake.calls[0][1]
    assert fake.calls[1][1]["fromId"] == 3
    assert all(call[2] == 20 for call in fake.calls)
    assert all(item.metadata.point_in_time_available_at == item.trade_time for item in result)


def test_rest_collector_rejects_range_outside_documented_48_hour_retention():
    now = START + timedelta(days=3)
    client = BinanceAggregateTradeClient(
        _FakeHistoricalClient(()), clock=lambda: now  # type: ignore[arg-type]
    )
    with pytest.raises(DerivativesValidationError, match="48 hours") as exc:
        client.fetch("BTCUSDT", START, START + timedelta(hours=1))
    assert str(exc.value) == BINANCE_AGGREGATE_TRADE_RETENTION_NOTE
