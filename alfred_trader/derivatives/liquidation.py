"""Conservative liquidation estimates for linear isolated perpetuals.

These formulas intentionally omit venue-specific tier ladders, insurance-fund
mechanics, fee timing, and liquidation-engine discretion. Results are estimates
and carry the maintenance model's explicit ``APPROXIMATED`` status.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..domain import Action
from .margin import ApproximateMaintenanceMarginModel, MaintenanceMarginModel


def _positive(value: float, name: str) -> float:
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0:
        raise ValueError(f"{name} must be finite and positive.")
    return numeric


def _direction(direction: Action) -> Action:
    if direction not in (Action.LONG, Action.SHORT):
        raise ValueError("A perpetual position direction must be LONG or SHORT.")
    return direction


def estimated_liquidation_price(
    direction: Action,
    quantity: float,
    entry_price: float,
    isolated_margin: float,
    *,
    maintenance_model: MaintenanceMarginModel | None = None,
) -> float:
    """Estimate the mark price where isolated equity meets maintenance margin.

    For quantity ``q``, entry ``E``, isolated collateral ``M`` and flat
    maintenance rate ``r``:

    * LONG: ``(qE - M) / (q(1-r))``
    * SHORT: ``(qE + M) / (q(1+r))``
    """

    side = _direction(direction)
    qty = _positive(abs(quantity), "quantity")
    entry = _positive(entry_price, "entry_price")
    collateral = _positive(isolated_margin, "isolated_margin")
    model = maintenance_model or ApproximateMaintenanceMarginModel()
    rate = model.rate_for_notional(qty * entry)
    if side == Action.LONG:
        price = (qty * entry - collateral) / (qty * (1.0 - rate))
        # At sufficiently over-collateralized leverage there is no positive
        # modeled liquidation threshold.
        return max(0.0, price)
    return (qty * entry + collateral) / (qty * (1.0 + rate))


def distance_to_liquidation_pct(
    direction: Action,
    mark_price: float,
    liquidation_price: float,
) -> float:
    """Signed distance from current mark; positive means liquidation is away."""

    side = _direction(direction)
    mark = _positive(mark_price, "mark_price")
    liquidation = float(liquidation_price)
    if not math.isfinite(liquidation) or liquidation < 0:
        raise ValueError("liquidation_price must be finite and non-negative.")
    if side == Action.LONG:
        return (mark - liquidation) / mark
    return (liquidation - mark) / mark


def liquidation_buffer_to_stop(
    direction: Action,
    entry_price: float,
    stop_price: float,
    liquidation_price: float,
) -> float:
    """Return normalized price room between the stop and liquidation estimate."""

    side = _direction(direction)
    entry = _positive(entry_price, "entry_price")
    stop = _positive(stop_price, "stop_price")
    liquidation = float(liquidation_price)
    if not math.isfinite(liquidation) or liquidation < 0:
        raise ValueError("liquidation_price must be finite and non-negative.")
    raw = stop - liquidation if side == Action.LONG else liquidation - stop
    return raw / entry


@dataclass(frozen=True)
class LiquidationSafetyAssessment:
    approved: bool
    estimated_liquidation_price: float
    distance_to_liquidation_pct: float
    liquidation_buffer_to_stop: float
    minimum_required_buffer_pct: float
    maintenance_margin_model: str
    maintenance_margin_model_version: str
    reasons: tuple[str, ...]


def validate_liquidation_buffer(
    direction: Action,
    *,
    entry_price: float,
    mark_price: float,
    stop_price: float,
    liquidation_price: float,
    minimum_buffer_pct: float,
    maintenance_model: MaintenanceMarginModel | None = None,
) -> LiquidationSafetyAssessment:
    """Require the intended stop to remain safely before liquidation."""

    side = _direction(direction)
    entry = _positive(entry_price, "entry_price")
    mark = _positive(mark_price, "mark_price")
    stop = _positive(stop_price, "stop_price")
    liquidation = float(liquidation_price)
    if not math.isfinite(liquidation) or liquidation < 0:
        raise ValueError("liquidation_price must be finite and non-negative.")
    if not math.isfinite(minimum_buffer_pct) or not 0 <= minimum_buffer_pct < 1:
        raise ValueError("minimum_buffer_pct must be within [0, 1).")
    model = maintenance_model or ApproximateMaintenanceMarginModel()
    distance = distance_to_liquidation_pct(side, mark, liquidation)
    buffer = liquidation_buffer_to_stop(side, entry, stop, liquidation)
    ordering_ok = (
        liquidation < stop < entry
        if side == Action.LONG
        else entry < stop < liquidation
    )
    approved = ordering_ok and buffer + 1e-12 >= minimum_buffer_pct
    reasons: list[str] = []
    if not ordering_ok:
        reasons.append("The intended stop is not positioned before estimated liquidation.")
    if buffer + 1e-12 < minimum_buffer_pct:
        reasons.append(
            "The stop-to-liquidation buffer is below the configured minimum."
        )
    if approved:
        reasons.append(
            "The intended stop precedes estimated liquidation with the required buffer."
        )
    reasons.append(
        f"Maintenance margin model is {model.status}; liquidation is not an exact venue quote."
    )
    return LiquidationSafetyAssessment(
        approved=approved,
        estimated_liquidation_price=liquidation,
        distance_to_liquidation_pct=distance,
        liquidation_buffer_to_stop=buffer,
        minimum_required_buffer_pct=minimum_buffer_pct,
        maintenance_margin_model=model.status,
        maintenance_margin_model_version=model.version,
        reasons=tuple(reasons),
    )


def mark_crossed_liquidation(
    direction: Action,
    *,
    mark_low: float,
    mark_high: float,
    liquidation_price: float,
) -> bool:
    """Return whether an observed mark-price interval crossed liquidation."""

    side = _direction(direction)
    low = _positive(mark_low, "mark_low")
    high = _positive(mark_high, "mark_high")
    if low > high:
        raise ValueError("mark_low cannot exceed mark_high.")
    liquidation = float(liquidation_price)
    if not math.isfinite(liquidation) or liquidation < 0:
        raise ValueError("liquidation_price must be finite and non-negative.")
    return low <= liquidation if side == Action.LONG else high >= liquidation


__all__ = [
    "LiquidationSafetyAssessment",
    "distance_to_liquidation_pct",
    "estimated_liquidation_price",
    "liquidation_buffer_to_stop",
    "mark_crossed_liquidation",
    "validate_liquidation_buffer",
]
