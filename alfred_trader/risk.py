from __future__ import annotations

import math
from dataclasses import dataclass

from .domain import Action, RiskDecision, TradeIdea
from .position import PositionDecision, PositionRiskAssessment, PositionState
from .derivatives.liquidation import (
    LiquidationSafetyAssessment,
    estimated_liquidation_price,
    validate_liquidation_buffer,
)
from .derivatives.margin import (
    ApproximateMaintenanceMarginModel,
    IsolatedMarginConfig,
    MaintenanceMarginModel,
    initial_margin,
)

ALLOWED_LEVERAGE = (1, 2, 3, 5, 7, 10)


@dataclass(frozen=True)
class PerpetualRiskAssessment:
    """Additional futures veto applied after the unchanged sizing decision."""

    approved: bool
    base_decision: RiskDecision
    initial_margin: float
    maintenance_margin_estimate: float
    liquidation: LiquidationSafetyAssessment | None
    reasons: tuple[str, ...]


def _nearest_allowed_at_or_below(value: int) -> int:
    choices = [item for item in ALLOWED_LEVERAGE if item <= max(value, 1)]
    return max(choices, default=1)


def assess_risk(
    idea: TradeIdea,
    *,
    equity: float,
    requested_risk_pct: float = 0.005,
    volatility: float,
    current_drawdown: float = 0.0,
    hard_max_leverage: int = 10,
) -> RiskDecision:
    reasons: list[str] = []

    if not math.isfinite(equity) or equity <= 0:
        return RiskDecision(False, 1, 0.0, 0.0, 0.0, 0.0, ("Equity must be positive.",))

    if idea.action == Action.WAIT:
        return RiskDecision(True, 1, 0.0, 0.0, 0.0, 0.0, ("WAIT signal: no exposure.",))

    if (
        idea.entry is None
        or idea.stop is None
        or not math.isfinite(idea.entry)
        or not math.isfinite(idea.stop)
        or idea.entry <= 0
        or idea.stop <= 0
    ):
        return RiskDecision(False, 1, 0.0, 0.0, 0.0, 0.0, ("Trade has no valid entry/stop.",))

    if idea.action == Action.LONG and idea.stop >= idea.entry:
        return RiskDecision(
            False, 1, 0.0, 0.0, 0.0, 0.0, ("A LONG stop must be below entry.",)
        )
    if idea.action == Action.SHORT and idea.stop <= idea.entry:
        return RiskDecision(
            False, 1, 0.0, 0.0, 0.0, 0.0, ("A SHORT stop must be above entry.",)
        )

    stop_distance_pct = abs(idea.entry - idea.stop) / idea.entry
    if stop_distance_pct <= 0:
        return RiskDecision(False, 1, 0.0, 0.0, 0.0, 0.0, ("Stop distance must be positive.",))

    if not math.isfinite(requested_risk_pct) or requested_risk_pct < 0:
        return RiskDecision(
            False, 1, 0.0, 0.0, 0.0, 0.0, ("Requested account risk is invalid.",)
        )
    if not math.isfinite(volatility) or volatility < 0:
        return RiskDecision(
            False, 1, 0.0, 0.0, 0.0, 0.0, ("Volatility input is invalid.",)
        )
    if not math.isfinite(current_drawdown) or current_drawdown < 0:
        return RiskDecision(
            False, 1, 0.0, 0.0, 0.0, 0.0, ("Drawdown input is invalid.",)
        )

    allowed_risk_pct = min(requested_risk_pct, 0.005)
    if requested_risk_pct > 0.005:
        reasons.append("Account risk capped at the hard default of 0.50%.")

    if current_drawdown >= 0.07:
        return RiskDecision(
            False, 1, 0.0, 0.0, 0.0, 0.0,
            ("Drawdown is 7% or greater; new leveraged exposure is disabled.",)
        )
    if current_drawdown >= 0.05:
        allowed_risk_pct = min(allowed_risk_pct, 0.0025)
        reasons.append("Risk reduced because drawdown is at least 5%.")
    elif current_drawdown >= 0.03:
        allowed_risk_pct = min(allowed_risk_pct, 0.0035)
        reasons.append("Risk reduced because drawdown is at least 3%.")

    leverage_cap = max(1, min(hard_max_leverage, 10))
    if idea.requested_leverage > leverage_cap:
        reasons.append(f"Leverage is capped at {leverage_cap}x by the configured hard limit.")

    if volatility >= 0.06:
        leverage_cap = min(leverage_cap, 2)
        reasons.append("Leverage capped at 2x due to extreme volatility.")
    elif volatility >= 0.04:
        leverage_cap = min(leverage_cap, 3)
        reasons.append("Leverage capped at 3x due to high volatility.")
    elif volatility >= 0.025:
        leverage_cap = min(leverage_cap, 5)
        reasons.append("Leverage capped at 5x due to elevated volatility.")

    if current_drawdown >= 0.05:
        leverage_cap = min(leverage_cap, 2)
        reasons.append("Leverage reduced further because of drawdown.")
    elif current_drawdown >= 0.03:
        leverage_cap = min(leverage_cap, 3)
        reasons.append("Leverage reduced because of drawdown.")

    if idea.confidence < 0.60:
        allowed_risk_pct = min(allowed_risk_pct, 0.0025)
        leverage_cap = min(leverage_cap, 2)
        reasons.append("Risk and leverage reduced because confidence is below 60%.")
    elif idea.confidence < 0.70:
        allowed_risk_pct = min(allowed_risk_pct, 0.0035)
        leverage_cap = min(leverage_cap, 3)
        reasons.append("Risk and leverage reduced because confidence is below 70%.")
    elif idea.confidence < 0.80:
        leverage_cap = min(leverage_cap, 5)
        reasons.append("Leverage capped at 5x because confidence is below 80%.")

    approved_leverage = _nearest_allowed_at_or_below(
        min(max(idea.requested_leverage, 1), leverage_cap)
    )

    if approved_leverage < idea.requested_leverage:
        reasons.append(
            f"Requested {idea.requested_leverage}x was reduced to {approved_leverage}x by Risk Engine."
        )

    dollar_risk = equity * allowed_risk_pct
    position_notional = dollar_risk / stop_distance_pct
    required_margin = position_notional / approved_leverage

    reasons.append(
        "Position size is based on dollar risk and stop distance; leverage only changes required margin."
    )

    return RiskDecision(
        approved=True,
        approved_leverage=approved_leverage,
        account_risk_pct=allowed_risk_pct,
        dollar_risk=dollar_risk,
        position_notional=position_notional,
        required_margin=required_margin,
        reasons=tuple(reasons),
    )


def assess_position_management(
    state: PositionState,
    decision: PositionDecision,
    *,
    kill_switch_active: bool = False,
    data_is_fresh: bool = True,
) -> PositionRiskAssessment:
    """Give the deterministic Risk Engine final veto over position actions."""

    reasons: list[str] = []
    if kill_switch_active:
        return PositionRiskAssessment(
            False,
            ("Kill switch is active; model-requested management is preempted.",),
        )
    if not data_is_fresh:
        return PositionRiskAssessment(
            False,
            ("Market data is stale; model-requested management is rejected.",),
        )
    if not state.is_open:
        return PositionRiskAssessment(False, ("The position has no remaining exposure.",))

    try:
        decision.validate_for(state)
    except ValueError as exc:
        return PositionRiskAssessment(False, (str(exc),))

    if decision.new_stop is not None:
        original_risk = abs(state.entry_price - state.initial_stop)
        managed_risk = max(
            0.0,
            (state.entry_price - decision.new_stop)
            if state.direction == Action.LONG
            else (decision.new_stop - state.entry_price),
        )
        if managed_risk > original_risk + 1e-12:
            return PositionRiskAssessment(
                False,
                ("Requested stop would increase the original maximum loss.",),
            )
        reasons.append("Stop change is monotonic and does not increase original risk.")
    elif decision.close_fraction > 0:
        reasons.append("Requested action reduces or closes exposure; it cannot add risk.")
    else:
        reasons.append("HOLD preserves the existing Risk Engine boundary.")

    return PositionRiskAssessment(True, tuple(reasons))


def assess_perpetual_risk(
    idea: TradeIdea,
    base_decision: RiskDecision,
    *,
    execution_price: float,
    available_margin: float,
    margin_config: IsolatedMarginConfig | None = None,
    maintenance_model: MaintenanceMarginModel | None = None,
) -> PerpetualRiskAssessment:
    """Apply margin and liquidation vetoes without changing spot risk sizing.

    Callers first obtain ``base_decision`` from :func:`assess_risk`; this helper
    cannot increase its position notional, leverage, or account-risk budget.
    """

    config = margin_config or IsolatedMarginConfig()
    model = maintenance_model or ApproximateMaintenanceMarginModel()
    reasons = list(base_decision.reasons)
    if not base_decision.approved:
        return PerpetualRiskAssessment(
            False,
            base_decision,
            0.0,
            0.0,
            None,
            tuple(reasons + ["The core Risk Engine rejected the setup."]),
        )
    if idea.action == Action.WAIT:
        return PerpetualRiskAssessment(
            True, base_decision, 0.0, 0.0, None, tuple(reasons)
        )
    if idea.stop is None:
        return PerpetualRiskAssessment(
            False,
            base_decision,
            0.0,
            0.0,
            None,
            tuple(reasons + ["A perpetual setup requires a hard stop."]),
        )
    if not math.isfinite(execution_price) or execution_price <= 0:
        raise ValueError("execution_price must be finite and positive.")
    if not math.isfinite(available_margin) or available_margin < 0:
        raise ValueError("available_margin must be finite and non-negative.")

    margin = initial_margin(
        base_decision.position_notional, base_decision.approved_leverage
    )
    maintenance = model.calculate(base_decision.position_notional)
    if margin > available_margin + 1e-12:
        return PerpetualRiskAssessment(
            False,
            base_decision,
            margin,
            maintenance,
            None,
            tuple(reasons + ["Required isolated initial margin exceeds available margin."]),
        )
    quantity = base_decision.position_notional / execution_price
    liquidation_price = estimated_liquidation_price(
        idea.action,
        quantity,
        execution_price,
        margin,
        maintenance_model=model,
    )
    liquidation = validate_liquidation_buffer(
        idea.action,
        entry_price=execution_price,
        mark_price=execution_price,
        stop_price=float(idea.stop),
        liquidation_price=liquidation_price,
        minimum_buffer_pct=config.minimum_liquidation_buffer_pct,
        maintenance_model=model,
    )
    reasons.extend(liquidation.reasons)
    if not liquidation.approved:
        reasons.append("Risk Engine veto: liquidation safety is insufficient.")
    return PerpetualRiskAssessment(
        liquidation.approved,
        base_decision,
        margin,
        maintenance,
        liquidation,
        tuple(reasons),
    )
