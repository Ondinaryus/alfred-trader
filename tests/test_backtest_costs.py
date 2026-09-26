from datetime import datetime, timezone

import pytest

from alfred_trader.backtest.costs import (
    FUNDING_COSTS_NOT_MODELED,
    UnmodeledFundingCostModel,
    apply_execution_costs,
    calculate_fee,
)
from alfred_trader.backtest.models import CostAssumptions
from alfred_trader.domain import Action


def test_directional_execution_costs_are_always_adverse():
    assumptions = CostAssumptions(spread_bps=4.0, slippage_bps=3.0)

    long_entry = apply_execution_costs(
        100.0, direction=Action.LONG, is_entry=True, assumptions=assumptions
    )
    long_exit = apply_execution_costs(
        100.0, direction=Action.LONG, is_entry=False, assumptions=assumptions
    )
    short_entry = apply_execution_costs(
        100.0, direction=Action.SHORT, is_entry=True, assumptions=assumptions
    )
    short_exit = apply_execution_costs(
        100.0, direction=Action.SHORT, is_entry=False, assumptions=assumptions
    )

    assert long_entry.execution_price > 100.0
    assert long_exit.execution_price < 100.0
    assert short_entry.execution_price < 100.0
    assert short_exit.execution_price > 100.0
    assert long_entry.spread_cost_per_unit > 0
    assert long_entry.slippage_cost_per_unit > 0


def test_execution_price_embeds_spread_and_slippage_without_double_subtraction():
    assumptions = CostAssumptions(
        maker_fee_rate=0.0,
        taker_fee_rate=0.001,
        spread_bps=2.0,
        slippage_bps=3.0,
    )
    quantity = 10.0
    entry = apply_execution_costs(
        100.0, direction=Action.LONG, is_entry=True, assumptions=assumptions
    )
    exit_fill = apply_execution_costs(
        110.0, direction=Action.LONG, is_entry=False, assumptions=assumptions
    )

    theoretical_gross = (110.0 - 100.0) * quantity
    actual_gross = (exit_fill.execution_price - entry.execution_price) * quantity
    diagnostic_cost = (
        entry.total_cost_per_unit + exit_fill.total_cost_per_unit
    ) * quantity
    fees = calculate_fee(
        entry.execution_price * quantity, assumptions=assumptions
    ) + calculate_fee(exit_fill.execution_price * quantity, assumptions=assumptions)

    assert actual_gross == pytest.approx(theoretical_gross - diagnostic_cost)
    assert actual_gross - fees < actual_gross
    # Diagnostic costs have already reduced actual_gross and are not deducted again.
    assert actual_gross - fees != pytest.approx(actual_gross - fees - diagnostic_cost)


def test_maker_and_taker_fees_are_configurable():
    assumptions = CostAssumptions(maker_fee_rate=0.0002, taker_fee_rate=0.0005)
    assert calculate_fee(10_000, assumptions=assumptions, fee_type="maker") == pytest.approx(2)
    assert calculate_fee(10_000, assumptions=assumptions, fee_type="taker") == pytest.approx(5)


def test_unmodeled_funding_is_explicitly_unknown_not_silent_zero():
    model = UnmodeledFundingCostModel()
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert model.status == FUNDING_COSTS_NOT_MODELED
    assert not model.modeled
    assert (
        model.calculate_cost(
            notional=1_000,
            direction=Action.LONG,
            opened_at=now,
            closed_at=now,
        )
        is None
    )


def test_wait_has_no_execution_price():
    with pytest.raises(ValueError, match="WAIT"):
        apply_execution_costs(
            100.0,
            direction=Action.WAIT,
            is_entry=True,
            assumptions=CostAssumptions(),
        )

