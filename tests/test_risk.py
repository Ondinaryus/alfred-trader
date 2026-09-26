from alfred_trader.domain import Action, TradeIdea
from alfred_trader.risk import assess_risk


def _idea(action=Action.LONG, requested_leverage=10, entry=100.0, stop=99.0):
    return TradeIdea(
        symbol="TEST",
        action=action,
        confidence=0.8,
        entry=entry,
        stop=stop,
        targets=(102.0,),
        requested_leverage=requested_leverage,
        reasons=(),
    )


def test_position_size_uses_risk_and_stop_distance():
    result = assess_risk(_idea(), equity=10_000, requested_risk_pct=0.005, volatility=0.01)
    assert result.dollar_risk == 50.0
    assert round(result.position_notional, 2) == 5000.0


def test_high_volatility_reduces_leverage():
    result = assess_risk(_idea(requested_leverage=10), equity=10_000, volatility=0.07)
    assert result.approved_leverage == 2


def test_hard_leverage_cap_is_enforced():
    result = assess_risk(
        _idea(requested_leverage=10),
        equity=10_000,
        volatility=0.01,
        hard_max_leverage=5,
    )
    assert result.approved_leverage == 5


def test_drawdown_reduces_leverage():
    result = assess_risk(_idea(requested_leverage=10), equity=10_000, volatility=0.01, current_drawdown=0.04)
    assert result.approved_leverage == 3
    assert result.account_risk_pct == 0.0035


def test_severe_drawdown_rejects_trade():
    result = assess_risk(_idea(), equity=10_000, volatility=0.01, current_drawdown=0.08)
    assert not result.approved


def test_wait_has_zero_position():
    result = assess_risk(
        _idea(action=Action.WAIT, requested_leverage=1, entry=None, stop=None),
        equity=10_000,
        volatility=0.01,
    )
    assert result.position_notional == 0
    assert result.dollar_risk == 0


def test_invalid_stop_is_rejected():
    result = assess_risk(_idea(entry=100.0, stop=100.0), equity=10_000, volatility=0.01)
    assert not result.approved


def test_stop_on_wrong_side_is_rejected():
    result = assess_risk(_idea(entry=100.0, stop=101.0), equity=10_000, volatility=0.01)
    assert not result.approved


def test_position_notional_does_not_increase_with_leverage():
    low = assess_risk(
        _idea(requested_leverage=2), equity=10_000, requested_risk_pct=0.005, volatility=0.01
    )
    high = assess_risk(
        _idea(requested_leverage=10), equity=10_000, requested_risk_pct=0.005, volatility=0.01
    )
    assert low.position_notional == high.position_notional
    assert low.required_margin > high.required_margin
