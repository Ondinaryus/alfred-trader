from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.backtest.costs import CostAssumptions
from alfred_trader.backtest.engine import BacktestEngine
from alfred_trader.backtest.models import BacktestConfig
from alfred_trader.domain import Action, Candle, TradeIdea
from alfred_trader.features import build_market_snapshot


START = datetime(2024, 1, 1, tzinfo=timezone.utc)
INTERVAL = timedelta(minutes=5)


def candles(count: int = 42) -> list[Candle]:
    result = []
    for index in range(count):
        open_time = START + INTERVAL * index
        result.append(
            Candle(
                symbol="TESTUSDT",
                timeframe="5m",
                open_time=open_time,
                close_time=open_time + INTERVAL,
                open=100.0,
                high=100.2,
                low=99.8,
                close=100.0,
                volume=1_000.0,
            )
        )
    return result


def replace_bar(
    series: list[Candle], index: int, *, high: float, low: float, close: float = 100.0
) -> None:
    old = series[index]
    series[index] = Candle(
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


def config(
    series: list[Candle], *, costs: CostAssumptions | None = None, max_leverage: int = 10
) -> BacktestConfig:
    return BacktestConfig(
        symbol="TESTUSDT",
        timeframe="5m",
        start=series[0].open_time,
        end=series[-1].close_time,
        starting_equity=10_000.0,
        risk_per_trade=0.005,
        hard_max_leverage=max_leverage,
        execution_delay_bars=1,
        warmup_bars=30,
        costs=costs or CostAssumptions(0.0, 0.0, 0.0, 0.0),
    )


def idea_for(
    snapshot,
    action: Action,
    *,
    stop: float,
    targets: tuple[float, ...],
    leverage: int = 5,
    expiry_bars: int = 20,
) -> TradeIdea:
    return TradeIdea(
        symbol=snapshot.symbol,
        action=action,
        confidence=0.9,
        entry=snapshot.price,
        stop=stop,
        targets=targets,
        requested_leverage=leverage,
        reasons=("deterministic test signal",),
        signal_expiry=snapshot.timestamp + INTERVAL * expiry_bars,
    )


def one_shot(action: Action, *, stop: float, targets: tuple[float, ...], leverage: int = 5):
    emitted = False

    def decide(snapshot):
        nonlocal emitted
        if emitted:
            return idea_for(snapshot, Action.WAIT, stop=stop, targets=())
        emitted = True
        return idea_for(snapshot, action, stop=stop, targets=targets, leverage=leverage)

    return decide


def test_long_pnl_and_equity_update():
    series = candles()
    replace_bar(series, 31, high=102.0, low=99.5, close=101.0)
    result = BacktestEngine(
        config(series),
        decision_maker=one_shot(Action.LONG, stop=99.0, targets=(101.0,)),
    ).run(series)

    trade = result.trades[0]
    assert trade.gross_pnl == pytest.approx(50.0)
    assert trade.net_pnl == pytest.approx(50.0)
    assert trade.exit_reason == "TP1"
    assert result.metrics.ending_equity == pytest.approx(10_050.0)
    assert result.metrics.ending_equity == pytest.approx(
        result.metrics.starting_equity + sum(item.net_pnl for item in result.trades)
    )


def test_short_pnl():
    series = candles()
    replace_bar(series, 31, high=100.5, low=98.0, close=99.0)
    result = BacktestEngine(
        config(series),
        decision_maker=one_shot(Action.SHORT, stop=101.0, targets=(99.0,)),
    ).run(series)
    assert result.trades[0].gross_pnl == pytest.approx(50.0)
    assert result.trades[0].exit_reason == "TP1"


def test_fees_and_slippage_reduce_net_pnl():
    series = candles()
    replace_bar(series, 31, high=102.0, low=99.5, close=101.0)
    no_cost = BacktestEngine(
        config(series),
        decision_maker=one_shot(Action.LONG, stop=99.0, targets=(101.0,)),
    ).run(series)
    costly = BacktestEngine(
        config(
            series,
            costs=CostAssumptions(
                maker_fee_rate=0.001,
                taker_fee_rate=0.001,
                spread_bps=0.0,
                slippage_bps=10.0,
            ),
        ),
        decision_maker=one_shot(Action.LONG, stop=99.0, targets=(101.0,)),
    ).run(series)

    assert costly.trades[0].fees > 0
    assert costly.trades[0].slippage_cost > 0
    assert costly.trades[0].net_pnl < no_cost.trades[0].net_pnl


def test_stop_and_ambiguous_candle_use_adverse_first():
    stop_series = candles()
    replace_bar(stop_series, 31, high=100.5, low=98.0)
    stopped = BacktestEngine(
        config(stop_series),
        decision_maker=one_shot(Action.LONG, stop=99.0, targets=(101.0,)),
    ).run(stop_series)
    assert stopped.trades[0].exit_reason == "STOP"
    assert stopped.trades[0].net_pnl < 0

    ambiguous_series = candles()
    replace_bar(ambiguous_series, 31, high=102.0, low=98.0)
    ambiguous = BacktestEngine(
        config(ambiguous_series),
        decision_maker=one_shot(Action.LONG, stop=99.0, targets=(101.0,)),
    ).run(ambiguous_series)
    assert ambiguous.trades[0].exit_reason == "AMBIGUOUS_STOP_FIRST"
    assert ambiguous.trades[0].net_pnl < 0


def test_all_three_targets_are_partial_exits():
    series = candles()
    replace_bar(series, 31, high=104.0, low=99.5, close=103.0)
    result = BacktestEngine(
        config(series),
        decision_maker=one_shot(
            Action.LONG, stop=99.0, targets=(101.0, 102.0, 103.0)
        ),
    ).run(series)
    assert result.trades[0].exit_reason == "TP3"
    assert result.trades[0].gross_pnl == pytest.approx(100.0)


def test_leverage_cap_and_insufficient_margin_rejection():
    series = candles()
    replace_bar(series, 31, high=102.0, low=99.5, close=101.0)
    capped = BacktestEngine(
        config(series, max_leverage=3),
        decision_maker=one_shot(
            Action.LONG, stop=99.0, targets=(101.0,), leverage=10
        ),
    ).run(series)
    assert capped.trades[0].approved_leverage == 3

    rejected = BacktestEngine(
        config(series, max_leverage=1),
        decision_maker=one_shot(
            Action.LONG, stop=99.9, targets=(101.0,), leverage=10
        ),
    ).run(series)
    assert not rejected.trades
    assert any(event.event_type == "INSUFFICIENT_MARGIN" for event in rejected.events)


def test_drawdown_reduces_risk_on_later_trade():
    series = candles(48)
    replace_bar(series, 30, high=100.2, low=98.0)
    costly = CostAssumptions(
        maker_fee_rate=0.03,
        taker_fee_rate=0.03,
        spread_bps=0.0,
        slippage_bps=0.0,
    )

    def repeated(snapshot):
        return idea_for(
            snapshot,
            Action.LONG,
            stop=99.0,
            targets=(101.0,),
            expiry_bars=2,
        )

    result = BacktestEngine(config(series, costs=costly), decision_maker=repeated).run(series)
    assert len(result.trades) >= 2
    assert result.trades[0].net_pnl < -300
    assert result.trades[1].account_risk_pct == pytest.approx(0.0035)
    assert result.trades[1].approved_leverage <= 3


def test_future_candles_never_reach_current_features():
    original = candles(45)
    mutated = candles(45)
    for index in range(36, len(mutated)):
        old = mutated[index]
        mutated[index] = Candle(
            symbol=old.symbol,
            timeframe=old.timeframe,
            open_time=old.open_time,
            close_time=old.close_time,
            open=1_000.0,
            high=1_100.0,
            low=900.0,
            close=1_050.0,
            volume=9_999_999.0,
        )

    def collect(series):
        observed = []

        def snapshot_builder(data):
            assert data.candles[-1].close_time == data.fetched_at
            assert all(item.close_time <= data.fetched_at for item in data.candles)
            snapshot = build_market_snapshot(data)
            observed.append((snapshot.timestamp, snapshot.technical_score, snapshot.ema_fast))
            return snapshot

        def wait(snapshot):
            return TradeIdea(
                symbol=snapshot.symbol,
                action=Action.WAIT,
                confidence=1.0,
                entry=None,
                stop=None,
                targets=(),
                requested_leverage=1,
                reasons=("wait",),
                signal_expiry=snapshot.timestamp + INTERVAL,
            )

        BacktestEngine(
            config(series), snapshot_builder=snapshot_builder, decision_maker=wait
        ).run(series)
        return observed

    before_cut_original = [item for item in collect(original) if item[0] <= original[35].close_time]
    before_cut_mutated = [item for item in collect(mutated) if item[0] <= mutated[35].close_time]
    assert before_cut_original == before_cut_mutated


def test_minimum_warmup_plus_delay_candle_count_is_supported():
    series = candles(31)
    result = BacktestEngine(
        config(series),
        decision_maker=one_shot(Action.LONG, stop=99.0, targets=(101.0,)),
    ).run(series)
    assert len(result.equity_curve) == 31
    assert len(result.trades) == 1


def test_naive_candle_timestamp_gets_clear_backtest_error():
    from alfred_trader.backtest.engine import BacktestDataError

    series = candles()
    first = series[0]
    series[0] = Candle(
        symbol=first.symbol,
        timeframe=first.timeframe,
        open_time=first.open_time.replace(tzinfo=None),
        close_time=first.close_time,
        open=first.open,
        high=first.high,
        low=first.low,
        close=first.close,
        volume=first.volume,
    )
    with pytest.raises(BacktestDataError, match="timezone-aware UTC"):
        BacktestEngine(config(candles())).run(series)


def test_journal_preserves_signal_next_open_and_execution_prices():
    series = candles()
    old = series[30]
    series[30] = Candle(
        symbol=old.symbol,
        timeframe=old.timeframe,
        open_time=old.open_time,
        close_time=old.close_time,
        open=101.0,
        high=101.2,
        low=100.8,
        close=101.0,
        volume=old.volume,
    )
    replace_bar(series, 31, high=103.0, low=99.8, close=102.0)
    result = BacktestEngine(
        config(series, costs=CostAssumptions(0.0, 0.0, 2.0, 1.0)),
        decision_maker=one_shot(Action.LONG, stop=99.0, targets=(102.0,)),
    ).run(series)
    trade = result.trades[0]
    assert trade.entry_price == 100.0
    assert trade.theoretical_entry_price == 101.0
    assert trade.execution_price > trade.theoretical_entry_price
