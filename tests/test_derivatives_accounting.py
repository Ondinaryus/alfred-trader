from datetime import datetime, timezone

import pytest

from alfred_trader.derivatives.accounting import (
    FundingCashFlow,
    PerpetualAccount,
    accumulate_funding,
    funding_cash_flow,
    linear_quantity,
    trading_pnl,
)
from alfred_trader.derivatives.liquidation import (
    estimated_liquidation_price,
    mark_crossed_liquidation,
    validate_liquidation_buffer,
)
from alfred_trader.derivatives.margin import (
    ApproximateMaintenanceMarginModel,
    IsolatedMarginConfig,
    initial_margin,
)
from alfred_trader.domain import Action, TradeIdea
from alfred_trader.ml.features import ENTRY_FEATURE_NAMES, EXIT_FEATURE_NAMES
from alfred_trader.risk import assess_perpetual_risk, assess_risk


NOW = datetime(2024, 1, 1, 8, tzinfo=timezone.utc)


def _idea(*, stop: float, leverage: int = 10) -> TradeIdea:
    return TradeIdea(
        symbol="BTCUSDT",
        action=Action.LONG,
        confidence=0.9,
        entry=100.0,
        stop=stop,
        targets=(110.0,),
        requested_leverage=leverage,
        reasons=("test",),
    )


def test_linear_quantity_and_long_short_trading_pnl_are_direction_aware():
    quantity = linear_quantity(1_000.0, 100.0)
    assert quantity == pytest.approx(10.0)
    assert trading_pnl(Action.LONG, quantity, 100.0, 110.0) == pytest.approx(100.0)
    assert trading_pnl(Action.SHORT, quantity, 100.0, 90.0) == pytest.approx(100.0)
    assert trading_pnl(Action.LONG, quantity, 100.0, 90.0) == pytest.approx(-100.0)
    assert trading_pnl(Action.SHORT, quantity, 100.0, 110.0) == pytest.approx(-100.0)


@pytest.mark.parametrize(
    ("direction", "rate", "expected"),
    (
        (Action.LONG, 0.001, -1.0),
        (Action.SHORT, 0.001, 1.0),
        (Action.LONG, -0.001, 1.0),
        (Action.SHORT, -0.001, -1.0),
    ),
)
def test_funding_cash_flow_sign_convention(direction, rate, expected):
    assert funding_cash_flow(direction, 10.0, 100.0, rate) == pytest.approx(expected)


def test_multiple_funding_events_accumulate_paid_received_and_net_separately():
    events = (
        FundingCashFlow.calculate(
            funding_time=NOW,
            funding_rate=0.001,
            mark_price=100.0,
            quantity=10.0,
            direction=Action.LONG,
        ),
        FundingCashFlow.calculate(
            funding_time=NOW.replace(hour=16),
            funding_rate=-0.002,
            mark_price=100.0,
            quantity=10.0,
            direction=Action.LONG,
        ),
    )
    summary = accumulate_funding(events)
    assert summary.event_count == 2
    assert summary.funding_paid == pytest.approx(1.0)
    assert summary.funding_received == pytest.approx(2.0)
    assert summary.net_funding == pytest.approx(1.0)


def test_perpetual_account_keeps_fees_funding_and_trading_pnl_separate():
    account = PerpetualAccount(10_000.0)
    position = account.open(
        Action.LONG,
        entry_price=100.0,
        position_notional=1_000.0,
        leverage=5,
        entry_fee_rate=0.001,
    )
    assert position.fees == pytest.approx(1.0)
    funding = account.apply_funding(
        funding_time=NOW, funding_rate=0.001, mark_price=100.0
    )
    result = account.close(110.0, exit_fee_rate=0.001)

    assert funding.funding_paid == pytest.approx(1.0)
    assert result.gross_trading_pnl == pytest.approx(100.0)
    assert result.exit_fee == pytest.approx(1.1)
    assert result.funding_paid == pytest.approx(1.0)
    assert result.funding_received == 0.0
    assert result.net_pnl == pytest.approx(96.9)
    assert account.wallet_balance == pytest.approx(10_096.9)


def test_funding_cash_flow_updates_estimated_isolated_liquidation_threshold():
    account = PerpetualAccount(10_000.0)
    opened = account.open(
        Action.LONG,
        entry_price=100.0,
        position_notional=1_000.0,
        leverage=10,
    )
    initial_liquidation = opened.estimated_liquidation_price
    account.apply_funding(
        funding_time=NOW,
        funding_rate=0.001,
        mark_price=100.0,
    )
    assert account.position is not None
    assert account.position.estimated_liquidation_price > initial_liquidation


def test_mark_to_market_snapshot_tracks_wallet_equity_margin_and_available_balance():
    account = PerpetualAccount(10_000.0)
    account.open(
        Action.LONG,
        entry_price=100.0,
        position_notional=5_000.0,
        leverage=5,
    )
    snapshot = account.mark_to_market(110.0)
    assert snapshot.wallet_balance == pytest.approx(10_000.0)
    assert snapshot.unrealized_pnl == pytest.approx(500.0)
    assert snapshot.equity == pytest.approx(10_500.0)
    assert snapshot.margin_used == pytest.approx(1_000.0)
    assert snapshot.available_balance == pytest.approx(9_500.0)
    assert snapshot.margin_utilization == pytest.approx(1_000.0 / 10_500.0)
    assert snapshot.maintenance_margin == pytest.approx(27.5)


def test_initial_margin_and_insufficient_margin_rejection():
    assert initial_margin(5_000.0, 5) == pytest.approx(1_000.0)
    account = PerpetualAccount(1_000.0)
    with pytest.raises(ValueError, match="Insufficient"):
        account.open(
            Action.LONG,
            entry_price=100.0,
            position_notional=5_000.0,
            leverage=5,
            entry_fee_rate=0.001,
        )


def test_estimated_long_and_short_liquidation_prices_use_approximation():
    model = ApproximateMaintenanceMarginModel(maintenance_margin_rate=0.005)
    long_price = estimated_liquidation_price(
        Action.LONG, 10.0, 100.0, 200.0, maintenance_model=model
    )
    short_price = estimated_liquidation_price(
        Action.SHORT, 10.0, 100.0, 200.0, maintenance_model=model
    )
    assert long_price == pytest.approx(800.0 / 9.95)
    assert short_price == pytest.approx(1_200.0 / 10.05)
    assert long_price < 100.0 < short_price
    assert model.status == "APPROXIMATED"


def test_liquidation_buffer_validation_and_crossing_are_direction_specific():
    model = ApproximateMaintenanceMarginModel()
    long_liquidation = estimated_liquidation_price(
        Action.LONG, 10.0, 100.0, 200.0, maintenance_model=model
    )
    safe = validate_liquidation_buffer(
        Action.LONG,
        entry_price=100.0,
        mark_price=100.0,
        stop_price=90.0,
        liquidation_price=long_liquidation,
        minimum_buffer_pct=0.01,
        maintenance_model=model,
    )
    unsafe = validate_liquidation_buffer(
        Action.LONG,
        entry_price=100.0,
        mark_price=100.0,
        stop_price=80.0,
        liquidation_price=long_liquidation,
        minimum_buffer_pct=0.01,
        maintenance_model=model,
    )
    assert safe.approved
    assert not unsafe.approved
    assert mark_crossed_liquidation(
        Action.LONG,
        mark_low=long_liquidation - 0.01,
        mark_high=100.0,
        liquidation_price=long_liquidation,
    )
    assert mark_crossed_liquidation(
        Action.SHORT,
        mark_low=100.0,
        mark_high=121.0,
        liquidation_price=120.0,
    )


def test_perpetual_risk_helper_preserves_core_size_and_vetoes_unsafe_buffer():
    idea = _idea(stop=90.0, leverage=10)
    base = assess_risk(idea, equity=10_000.0, volatility=0.01)
    result = assess_perpetual_risk(
        idea,
        base,
        execution_price=100.0,
        available_margin=10_000.0,
        margin_config=IsolatedMarginConfig(minimum_liquidation_buffer_pct=0.01),
    )
    assert not result.approved
    assert result.base_decision.position_notional == base.position_notional
    assert result.base_decision.approved_leverage == base.approved_leverage
    assert any("liquidation safety" in reason.lower() for reason in result.reasons)


def test_phase3_feature_signatures_do_not_absorb_phase4_fields():
    assert ENTRY_FEATURE_NAMES == (
        "return_1",
        "ema_gap_pct",
        "price_fast_ema_gap_pct",
        "rsi",
        "atr_pct",
        "rolling_volatility",
        "volume_change",
        "technical_score",
        "trend_code",
    )
    assert "funding_paid" not in EXIT_FEATURE_NAMES
    assert "mark_price" not in EXIT_FEATURE_NAMES
    assert "distance_to_liquidation_pct" not in EXIT_FEATURE_NAMES
