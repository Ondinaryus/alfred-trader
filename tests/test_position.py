from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.domain import Action
from alfred_trader.position import (
    PositionAction,
    PositionDecision,
    PositionState,
    apply_position_decision,
    atr_trailing_stop,
    update_position_state,
)
from alfred_trader.risk import assess_position_management


NOW = datetime(2025, 1, 1, tzinfo=timezone.utc)


def state(direction: Action = Action.LONG, *, price: float = 100.0) -> PositionState:
    stop = 95.0 if direction == Action.LONG else 105.0
    targets = (110.0, 115.0, 120.0) if direction == Action.LONG else (90.0, 85.0, 80.0)
    return PositionState(
        trade_id="trade-1",
        symbol="TESTUSDT",
        direction=direction,
        entry_time=NOW,
        entry_price=100.0,
        current_price=price,
        initial_stop=stop,
        current_stop=stop,
        targets=targets,
        initial_confidence=0.7,
        current_confidence=0.7,
        position_size=10.0,
        remaining_position_size=10.0,
        approved_leverage=3,
        unrealized_pnl=(price - 100.0) * 10 * (1 if direction == Action.LONG else -1),
        realized_pnl=0.0,
        current_r=0.0,
        mfe=0.0,
        mae=0.0,
        bars_in_trade=0,
        original_reasons=("entry",),
        current_reasons=("entry",),
        last_position_action=PositionAction.HOLD,
        last_evaluation_time=NOW,
    )


def decision(
    action: PositionAction,
    *,
    fraction: float = 0.0,
    new_stop: float | None = None,
) -> PositionDecision:
    return PositionDecision(
        action=action,
        confidence=0.8,
        close_fraction=fraction,
        new_stop=new_stop,
        reason_codes=("TEST",),
        human_readable_reasons=("test decision",),
        timestamp=NOW,
        model_version="test-model",
    )


def test_position_state_updates_mfe_without_resetting_history():
    first = update_position_state(
        state(), current_price=104, high=106, low=99, timestamp=NOW + timedelta(minutes=15)
    )
    second = update_position_state(
        first,
        current_price=103,
        high=105,
        low=101,
        timestamp=NOW + timedelta(minutes=30),
    )
    assert first.mfe == pytest.approx(60.0)
    assert second.mfe == pytest.approx(60.0)


def test_position_state_updates_mae_for_short_symmetrically():
    updated = update_position_state(
        state(Action.SHORT),
        current_price=101,
        high=104,
        low=98,
        timestamp=NOW + timedelta(minutes=15),
    )
    assert updated.mfe == pytest.approx(20.0)
    assert updated.mae == pytest.approx(-40.0)


def test_long_stop_cannot_move_farther_down():
    bad = decision(PositionAction.MOVE_STOP, new_stop=94.0)
    with pytest.raises(ValueError, match="LONG stop cannot move downward"):
        bad.validate_for(state(price=102.0))


def test_short_stop_cannot_move_farther_up():
    bad = decision(PositionAction.MOVE_STOP, new_stop=106.0)
    with pytest.raises(ValueError, match="SHORT stop cannot move upward"):
        bad.validate_for(state(Action.SHORT, price=98.0))


def test_risk_engine_approves_only_risk_reducing_stop_move():
    current = state(price=104.0)
    good = decision(PositionAction.MOVE_STOP, new_stop=101.0)
    assessment = assess_position_management(current, good)
    assert assessment.approved
    assert "does not increase" in assessment.reasons[0]


def test_partial_exit_updates_quantity_pnl_and_fees():
    current = state(price=110.0)
    partial = decision(PositionAction.TAKE_PARTIAL_PROFIT, fraction=0.4)
    result = apply_position_decision(
        current, partial, execution_price=110.0, fee_rate=0.001
    )
    assert result.closed_quantity == pytest.approx(4.0)
    assert result.state.remaining_position_size == pytest.approx(6.0)
    assert result.gross_pnl == pytest.approx(40.0)
    assert result.fee == pytest.approx(0.44)
    assert result.state.realized_pnl == pytest.approx(39.56)
    assert result.state.mfe == current.mfe
    assert result.state.mae == current.mae


def test_hold_does_not_change_position_quantity():
    current = state(price=103.0)
    held = apply_position_decision(current, decision(PositionAction.HOLD))
    assert held.state.remaining_position_size == current.remaining_position_size
    assert held.closed_quantity == 0


def test_exit_full_closes_all_remaining_exposure():
    current = state(price=108.0)
    exited = apply_position_decision(
        current,
        decision(PositionAction.EXIT_FULL, fraction=1.0),
        execution_price=108.0,
    )
    assert exited.state.remaining_position_size == 0
    assert not exited.state.is_open


def test_position_decision_payload_cannot_combine_hold_and_close():
    with pytest.raises(ValueError, match="Invalid payload"):
        decision(PositionAction.HOLD, fraction=0.5)


def test_atr_trailing_stop_is_deterministic_and_monotonic():
    long_state = state(price=110.0)
    short_state = state(Action.SHORT, price=90.0)
    assert atr_trailing_stop(long_state, atr=2.0, multiplier=2.0) == pytest.approx(106.0)
    assert atr_trailing_stop(short_state, atr=2.0, multiplier=2.0) == pytest.approx(94.0)
