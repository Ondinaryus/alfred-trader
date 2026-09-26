from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.backtest.costs import CostAssumptions
from alfred_trader.backtest.engine import BacktestDataError
from alfred_trader.backtest.models import BacktestConfig
from alfred_trader.backtest.perpetual import PerpetualBacktestEngine
from alfred_trader.derivatives.models import (
    BINANCE_USDTM_SOURCE,
    DERIVATIVES_DATASET_VERSION,
    FundingRateRecord,
    MarkPriceCandle,
    PerpetualCandle,
)
from alfred_trader.domain import Action, TradeIdea
from alfred_trader.position import PositionAction, PositionDecision


START = datetime(2024, 1, 1, tzinfo=timezone.utc)
STEP = timedelta(minutes=5)


def _candles(count: int = 42) -> list[PerpetualCandle]:
    return [
        PerpetualCandle(
            symbol="BTCUSDT",
            timeframe="5m",
            open_time=START + index * STEP,
            close_time=START + (index + 1) * STEP,
            open=100.0,
            high=100.2,
            low=99.8,
            close=100.0,
            volume=1_000.0,
        )
        for index in range(count)
    ]


def _marks(candles: list[PerpetualCandle]) -> list[MarkPriceCandle]:
    return [
        MarkPriceCandle(
            symbol=item.symbol,
            timeframe=item.timeframe,
            open_time=item.open_time,
            close_time=item.close_time,
            open=item.open,
            high=item.high,
            low=item.low,
            close=item.close,
        )
        for item in candles
    ]


def _replace_trade_bar(
    candles: list[PerpetualCandle], index: int, *, high: float, low: float, close: float
) -> None:
    old = candles[index]
    candles[index] = PerpetualCandle(
        symbol=old.symbol,
        timeframe=old.timeframe,
        open_time=old.open_time,
        close_time=old.close_time,
        open=old.open,
        high=high,
        low=low,
        close=close,
        volume=old.volume,
    )


def _replace_mark_bar(
    marks: list[MarkPriceCandle], index: int, *, high: float, low: float, close: float
) -> None:
    old = marks[index]
    marks[index] = MarkPriceCandle(
        symbol=old.symbol,
        timeframe=old.timeframe,
        open_time=old.open_time,
        close_time=old.close_time,
        open=old.open,
        high=high,
        low=low,
        close=close,
    )


def _config(candles: list[PerpetualCandle]) -> BacktestConfig:
    return BacktestConfig(
        symbol="BTCUSDT",
        timeframe="5m",
        start=candles[0].open_time,
        end=candles[-1].close_time,
        warmup_bars=30,
        execution_delay_bars=1,
        hard_max_leverage=10,
        costs=CostAssumptions(0.0, 0.0, 0.0, 0.0),
        market_type="PERPETUAL",
    )


def _one_shot(action: Action, *, stop: float, targets: tuple[float, ...]):
    emitted = False

    def decide(snapshot):
        nonlocal emitted
        chosen = action if not emitted else Action.WAIT
        emitted = True
        return TradeIdea(
            symbol=snapshot.symbol,
            action=chosen,
            confidence=0.90,
            entry=snapshot.price if chosen != Action.WAIT else None,
            stop=stop if chosen != Action.WAIT else None,
            targets=targets if chosen != Action.WAIT else (),
            requested_leverage=10,
            reasons=("deterministic perpetual test",),
            signal_expiry=snapshot.timestamp + STEP * 20,
        )

    return decide


def _funding(timestamp: datetime, rate: float, mark: float = 100.0) -> FundingRateRecord:
    return FundingRateRecord(
        symbol="BTCUSDT",
        funding_time=timestamp,
        funding_rate=rate,
        mark_price_at_funding=mark,
        source=BINANCE_USDTM_SOURCE,
        retrieved_at=START + timedelta(days=100),
        dataset_version=DERIVATIVES_DATASET_VERSION,
    )


def test_perpetual_long_funding_and_mark_to_market_reconcile():
    candles = _candles()
    marks = _marks(candles)
    _replace_trade_bar(candles, 32, high=111.0, low=99.0, close=110.0)
    _replace_mark_bar(marks, 31, high=102.0, low=99.5, close=102.0)
    funding = _funding(candles[31].open_time, 0.001)

    result = PerpetualBacktestEngine(
        _config(candles),
        decision_maker=_one_shot(Action.LONG, stop=95.0, targets=(110.0,)),
    ).run(candles, mark_price_candles=marks, funding_rates=(funding,))

    trade = result.trades[0]
    assert trade.market_type == "PERPETUAL"
    assert trade.funding_paid > 0
    assert trade.funding_received == 0
    assert trade.net_pnl == pytest.approx(
        trade.gross_pnl - trade.fees + trade.net_funding - trade.liquidation_fee
    )
    assert result.metrics.net_funding == pytest.approx(trade.net_funding)
    assert result.metrics.mark_to_market_max_drawdown is not None
    assert any(point.unrealized_pnl != 0 for point in result.equity_curve)
    assert result.metrics.ending_equity == pytest.approx(
        result.metrics.starting_equity + trade.net_pnl
    )


def test_positive_funding_short_receives_and_ordering_precedes_exit():
    candles = _candles()
    marks = _marks(candles)
    _replace_trade_bar(candles, 31, high=100.5, low=89.0, close=90.0)
    funding = _funding(candles[31].open_time, 0.001)
    result = PerpetualBacktestEngine(
        _config(candles),
        decision_maker=_one_shot(Action.SHORT, stop=105.0, targets=(90.0,)),
    ).run(candles, mark_price_candles=marks, funding_rates=(funding,))
    trade = result.trades[0]
    assert trade.funding_received > 0
    applied = next(i for i, event in enumerate(result.events) if event.event_type == "FUNDING_APPLIED")
    closed = next(i for i, event in enumerate(result.events) if event.event_type == "POSITION_CLOSED")
    assert applied < closed


def test_same_timestamp_entry_does_not_receive_just_settled_funding():
    candles = _candles(35)
    marks = _marks(candles)
    entry_time = candles[30].open_time
    result = PerpetualBacktestEngine(
        _config(candles),
        decision_maker=_one_shot(Action.LONG, stop=95.0, targets=(110.0,)),
    ).run(
        candles,
        mark_price_candles=marks,
        funding_rates=(_funding(entry_time, 0.001),),
    )
    assert result.trades[0].funding_paid == 0
    assert not any(event.event_type == "FUNDING_APPLIED" for event in result.events)


def test_mark_price_liquidation_is_distinct_from_trade_stop_and_counted():
    candles = _candles()
    marks = _marks(candles)
    _replace_trade_bar(candles, 31, high=100.2, low=96.0, close=99.0)
    _replace_mark_bar(marks, 31, high=100.2, low=89.0, close=91.0)
    result = PerpetualBacktestEngine(
        _config(candles),
        decision_maker=_one_shot(Action.LONG, stop=95.0, targets=(110.0,)),
    ).run(candles, mark_price_candles=marks, funding_rates=())
    trade = result.trades[0]
    assert trade.exit_reason == "LIQUIDATION"
    assert trade.liquidation_fee > 0
    assert result.metrics.liquidation_count == 1
    assert trade.exit_mark_price == 91.0
    assert trade.exit_price != trade.exit_mark_price


def test_missing_mark_price_never_falls_back_to_trade_price():
    candles = _candles()
    marks = _marks(candles)
    del marks[10]
    with pytest.raises(BacktestDataError, match="mark price unavailable"):
        PerpetualBacktestEngine(_config(candles)).run(
            candles, mark_price_candles=marks, funding_rates=()
        )


def test_spot_candle_cannot_enter_perpetual_engine():
    from alfred_trader.domain import Candle

    perpetual = _candles()
    first = perpetual[0]
    mixed = list(perpetual)
    mixed[0] = Candle(
        symbol=first.symbol,
        timeframe=first.timeframe,
        open_time=first.open_time,
        close_time=first.close_time,
        open=first.open,
        high=first.high,
        low=first.low,
        close=first.close,
        volume=first.volume,
    )
    with pytest.raises(BacktestDataError, match="explicitly typed"):
        PerpetualBacktestEngine(_config(perpetual)).run(
            mixed, mark_price_candles=_marks(perpetual), funding_rates=()
        )


def test_future_realized_funding_does_not_change_prior_decisions():
    candles = _candles(45)
    marks = _marks(candles)

    def observations(future_rate: float):
        result = PerpetualBacktestEngine(
            _config(candles),
            decision_maker=_one_shot(Action.LONG, stop=95.0, targets=(110.0,)),
        ).run(
            candles,
            mark_price_candles=marks,
            funding_rates=(_funding(candles[40].open_time, future_rate),),
        )
        cutoff = candles[39].close_time
        return tuple(
            (event.timestamp, event.event_type, event.message)
            for event in result.events
            if event.timestamp <= cutoff
        )

    assert observations(0.001) == observations(-0.004)


def test_adaptive_exit_receives_futures_state_without_phase3_signature_change():
    candles = _candles(36)
    marks = _marks(candles)
    states = []

    def hold(state, data, snapshot):
        del data, snapshot
        states.append(state)
        return PositionDecision(
            action=PositionAction.HOLD,
            confidence=0.8,
            close_fraction=0.0,
            new_stop=None,
            reason_codes=("EDGE_REMAINS",),
            human_readable_reasons=("Remaining edge is still positive.",),
            timestamp=state.last_evaluation_time,
            model_version="phase3-exit-test",
        )

    PerpetualBacktestEngine(
        _config(candles),
        decision_maker=_one_shot(Action.LONG, stop=95.0, targets=(110.0,)),
        position_manager=hold,
    ).run(candles, mark_price_candles=marks, funding_rates=())
    assert states
    assert states[0].market_type == "PERPETUAL"
    assert states[0].mark_price is not None
    assert states[0].estimated_liquidation_price is not None
    assert states[0].margin_utilization is not None

