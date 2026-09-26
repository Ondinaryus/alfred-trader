"""Replaceable, explicit trading-cost primitives for backtests."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ..domain import Action
from .models import CostAssumptions, FeeType


FUNDING_COSTS_NOT_MODELED = "funding_costs_not_modeled"


@dataclass(frozen=True)
class ExecutionCostBreakdown:
    """Adverse spread/slippage applied to one execution price.

    Per-unit costs are always positive attribution amounts, regardless of trade
    direction. Multiply them by quantity for journal cost totals.
    """

    theoretical_price: float
    execution_price: float
    spread_cost_per_unit: float
    slippage_cost_per_unit: float

    @property
    def total_cost_per_unit(self) -> float:
        return self.spread_cost_per_unit + self.slippage_cost_per_unit


class FundingCostModel(Protocol):
    """Interface for a future point-in-time perpetual-funding implementation."""

    status: str
    modeled: bool

    def calculate_cost(
        self,
        *,
        notional: float,
        direction: Action,
        opened_at: datetime,
        closed_at: datetime,
    ) -> float | None:
        """Return a positive charged cost, negative credit, or ``None`` if unmodeled."""


@dataclass(frozen=True)
class UnmodeledFundingCostModel:
    """Honest Phase 2 placeholder: funding is unknown, not silently zero."""

    status: str = FUNDING_COSTS_NOT_MODELED
    modeled: bool = False

    def calculate_cost(
        self,
        *,
        notional: float,
        direction: Action,
        opened_at: datetime,
        closed_at: datetime,
    ) -> None:
        del notional, direction, opened_at, closed_at
        return None


def apply_execution_costs(
    theoretical_price: float,
    *,
    direction: Action,
    is_entry: bool,
    assumptions: CostAssumptions,
) -> ExecutionCostBreakdown:
    """Return an adversely adjusted executable price.

    Buys pay above the midpoint and sells receive below it. Thus a LONG entry
    and SHORT exit move upward; a SHORT entry and LONG exit move downward.
    Spread is modeled as half the configured round-trip bid/ask spread on each
    fill, while slippage is charged in full on every fill.
    """

    if not math.isfinite(theoretical_price) or theoretical_price <= 0:
        raise ValueError("theoretical_price must be finite and positive.")
    if direction == Action.WAIT:
        raise ValueError("A WAIT decision has no executable direction.")

    spread_cost = theoretical_price * assumptions.spread_bps / 20_000.0
    slippage_cost = theoretical_price * assumptions.slippage_bps / 10_000.0
    is_buy = (direction == Action.LONG and is_entry) or (
        direction == Action.SHORT and not is_entry
    )
    adverse_sign = 1.0 if is_buy else -1.0
    execution_price = theoretical_price + adverse_sign * (spread_cost + slippage_cost)
    if execution_price <= 0:
        raise ValueError("Cost assumptions produce a non-positive execution price.")

    return ExecutionCostBreakdown(
        theoretical_price=theoretical_price,
        execution_price=execution_price,
        spread_cost_per_unit=spread_cost,
        slippage_cost_per_unit=slippage_cost,
    )


def calculate_fee(
    notional: float,
    *,
    assumptions: CostAssumptions,
    fee_type: FeeType = "taker",
) -> float:
    """Calculate a non-negative fee for one fill's absolute notional."""

    if not math.isfinite(notional) or notional < 0:
        raise ValueError("notional must be finite and non-negative.")
    if fee_type == "maker":
        rate = assumptions.maker_fee_rate
    elif fee_type == "taker":
        rate = assumptions.taker_fee_rate
    else:
        raise ValueError("fee_type must be 'maker' or 'taker'.")
    return notional * rate

