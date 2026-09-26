from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.backtest import (
    BASELINE_A_VERSION,
    CHALLENGER_B_VERSION,
    BacktestConfig,
    BacktestEngine,
    ChallengerBEngine,
    ChallengerCEngine,
    CostAssumptions,
)
from alfred_trader.backtest.adaptive import AdaptiveBacktestEngine
from alfred_trader.domain import Action, Candle, TradeIdea
from alfred_trader.position import (
    PositionAction,
    PositionDecision,
    PositionRiskAssessment,
)


START = datetime(2024, 1, 1, tzinfo=timezone.utc)
BAR = timedelta(minutes=5)


def candles(count: int = 45) -> list[Candle]:
    return [
        Candle(
            symbol="TESTUSDT",
            timeframe="5m",
            open_time=START + index * BAR,
            close_time=START + (index + 1) * BAR,
            open=100.0,
            high=100.3,
            low=99.7,
            close=100.0,
            volume=1_000.0,
        )
        for index in range(count)
    ]


def set_bar(
    series: list[Candle],
    index: int,
    *,
    open_price: float,
    high: float,
    low: float,
    close: float,
) -> None:
    old = series[index]
    series[index] = Candle(
        old.symbol,
        old.timeframe,
        old.open_time,
        old.close_time,
        open_price,
        high,
        low,
        close,
        old.volume,
    )


def config(series: list[Candle], *, fee: float = 0.0) -> BacktestConfig:
    return BacktestConfig(
        symbol="TESTUSDT",
        timeframe="5m",
        start=series[0].open_time,
        end=series[-1].close_time,
        costs=CostAssumptions(fee, fee, 0.0, 0.0),
    )


def one_shot(action: Action = Action.LONG, *, target: float = 110.0):
    emitted = False

    def decide(snapshot):
        nonlocal emitted
        if emitted:
            return TradeIdea(
                snapshot.symbol,
                Action.WAIT,
                1.0,
                None,
                None,
                (),
                1,
                ("wait",),
                snapshot.timestamp + BAR,
            )
        emitted = True
        stop = 99.0 if action == Action.LONG else 101.0
        targets = (target,) if action == Action.LONG else (target,)
        return TradeIdea(
            snapshot.symbol,
            action,
            0.9,
            snapshot.price,
            stop,
            targets,
            5,
            ("fixed test entry",),
            snapshot.timestamp + 10 * BAR,
        )

    return decide


def management_decision(state, action: PositionAction, *, fraction=0.0, new_stop=None):
    return PositionDecision(
        action=action,
        confidence=0.8,
        close_fraction=fraction,
        new_stop=new_stop,
        reason_codes=("TEST",),
        human_readable_reasons=("point-in-time test",),
        timestamp=state.last_evaluation_time,
        model_version="exit-test-v1",
        continuation_probability=0.3 if action == PositionAction.EXIT_FULL else 0.7,
        retracement_probability=0.7 if action == PositionAction.EXIT_FULL else 0.2,
        expected_remaining_return=-0.01 if action == PositionAction.EXIT_FULL else 0.01,
    )


def test_adaptive_exit_can_close_profit_before_fixed_target():
    series = candles()
    set_bar(series, 30, open_price=100, high=106, low=99.5, close=105)
    set_bar(series, 31, open_price=106, high=107, low=105, close=106)
    called = 0

    def exit_now(state, data, snapshot):
        nonlocal called
        called += 1
        return management_decision(state, PositionAction.EXIT_FULL, fraction=1.0)

    result = AdaptiveBacktestEngine(
        config(series),
        position_manager=exit_now,
        strategy_variant=CHALLENGER_B_VERSION,
        decision_maker=one_shot(target=110.0),
    ).run(series)
    trade = result.trades[0]
    assert called >= 1
    assert trade.exit_reason == "EXIT_FULL"
    assert trade.exit_price < 110.0
    assert trade.net_pnl > 0


def test_profitable_position_can_be_held_when_remaining_edge_is_positive():
    series = candles()
    set_bar(series, 30, open_price=100, high=104, low=99.5, close=103)
    held_profitable = False

    def hold(state, data, snapshot):
        nonlocal held_profitable
        held_profitable = held_profitable or state.unrealized_pnl > 0
        return management_decision(state, PositionAction.HOLD)

    result = AdaptiveBacktestEngine(
        config(series),
        position_manager=hold,
        strategy_variant=CHALLENGER_B_VERSION,
        decision_maker=one_shot(target=110.0),
    ).run(series)
    assert held_profitable
    assert any(
        event.event_type == "POSITION_EVALUATED"
        and event.message.endswith("HOLD.")
        for event in result.events
    )


def test_adaptive_partial_exit_keeps_remainder_and_accounts_for_every_fee():
    series = candles()
    set_bar(series, 30, open_price=100, high=105, low=99.5, close=104)
    set_bar(series, 31, open_price=110, high=111, low=109, close=110)
    set_bar(series, 32, open_price=110, high=111, low=109, close=110)
    evaluations = 0

    def partial_then_exit(state, data, snapshot):
        nonlocal evaluations
        evaluations += 1
        if evaluations == 1:
            return management_decision(
                state, PositionAction.TAKE_PARTIAL_PROFIT, fraction=0.4
            )
        return management_decision(state, PositionAction.EXIT_FULL, fraction=1.0)

    result = AdaptiveBacktestEngine(
        config(series, fee=0.001),
        position_manager=partial_then_exit,
        strategy_variant=CHALLENGER_B_VERSION,
        decision_maker=one_shot(target=120.0),
    ).run(series)
    trade = result.trades[0]
    assert trade.partial_exit_count == 1
    assert trade.gross_pnl == pytest.approx(500.0)
    assert trade.fees == pytest.approx(10.5)
    assert trade.net_pnl == pytest.approx(489.5)
    partial_events = [event for event in result.events if event.event_type == "ADAPTIVE_PARTIAL_EXIT"]
    assert len(partial_events) == 1
    assert partial_events[0].details["fee"] == pytest.approx(2.2)


def test_risk_engine_veto_overrides_exit_brain():
    series = candles()

    def exit_now(state, data, snapshot):
        return management_decision(state, PositionAction.EXIT_FULL, fraction=1.0)

    def veto(state, decision):
        return PositionRiskAssessment(False, ("hard veto",))

    result = AdaptiveBacktestEngine(
        config(series),
        position_manager=exit_now,
        position_risk_assessor=veto,
        strategy_variant=CHALLENGER_B_VERSION,
        decision_maker=one_shot(target=110.0),
    ).run(series)
    assert result.trades[0].exit_reason != "EXIT_FULL"
    assert result.trades[0].risk_engine_veto_count > 0
    assert any(event.event_type == "POSITION_RISK_VETO" for event in result.events)


def test_exit_brain_is_chronological_and_future_mutation_cannot_change_prior_decision():
    original = candles(50)
    mutated = candles(50)
    for index in range(38, 50):
        set_bar(mutated, index, open_price=150, high=160, low=140, close=155)

    def run(series):
        observed = []

        def manager(state, data, snapshot):
            assert all(candle.close_time <= snapshot.timestamp for candle in data.candles)
            observed.append((snapshot.timestamp, state.current_price, state.mfe, state.mae))
            return management_decision(state, PositionAction.HOLD)

        AdaptiveBacktestEngine(
            config(series),
            position_manager=manager,
            strategy_variant=CHALLENGER_B_VERSION,
            decision_maker=one_shot(target=200.0),
        ).run(series)
        return observed

    cutoff = original[37].close_time
    assert [item for item in run(original) if item[0] <= cutoff] == [
        item for item in run(mutated) if item[0] <= cutoff
    ]


def test_challenger_b_forbids_replacing_frozen_entry_logic():
    series = candles()

    def hold(state, data, snapshot):
        return management_decision(state, PositionAction.HOLD)

    with pytest.raises(TypeError, match="frozen Baseline A"):
        ChallengerBEngine(
            config(series), position_manager=hold, decision_maker=one_shot()
        )


def test_challenger_c_uses_supplied_ml_entry_logic():
    series = candles()

    def hold(state, data, snapshot):
        return management_decision(state, PositionAction.HOLD)

    result = ChallengerCEngine(
        config(series),
        position_manager=hold,
        ml_entry_decision_maker=one_shot(Action.SHORT, target=90.0),
    ).run(series)
    assert result.trades
    assert result.trades[0].direction == Action.SHORT
    assert "challenger-c" in result.strategy_variant


def test_baseline_a_version_and_accounting_remain_unchanged():
    series = candles()
    set_bar(series, 31, open_price=100, high=102, low=99.5, close=101)
    result = BacktestEngine(
        config(series), decision_maker=one_shot(Action.LONG, target=101.0)
    ).run(series)
    assert result.strategy_variant == BASELINE_A_VERSION
    assert result.trades[0].gross_pnl == pytest.approx(50.0)
    assert result.metrics.ending_equity == pytest.approx(10_050.0)


def test_exit_efficiency_is_added_after_manager_decisions_only():
    series = candles()
    saw_diagnostic = False

    def manager(state, data, snapshot):
        nonlocal saw_diagnostic
        saw_diagnostic = saw_diagnostic or hasattr(state, "exit_efficiency")
        return management_decision(state, PositionAction.EXIT_FULL, fraction=1.0)

    result = AdaptiveBacktestEngine(
        config(series),
        position_manager=manager,
        strategy_variant=CHALLENGER_B_VERSION,
        decision_maker=one_shot(target=110.0),
    ).run(series)
    assert not saw_diagnostic
    assert result.trades[0].exit_efficiency is not None or result.trades[0].net_pnl <= 0
