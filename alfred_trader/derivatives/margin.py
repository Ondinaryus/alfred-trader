"""Isolated-margin primitives for linear USDT perpetual simulations.

The maintenance-margin model in this module is deliberately an approximation.
It is versioned and labelled so callers cannot mistake it for point-in-time
Binance risk-tier data.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol


def _positive(value: float, name: str) -> float:
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0:
        raise ValueError(f"{name} must be finite and positive.")
    return numeric


@dataclass(frozen=True)
class IsolatedMarginConfig:
    """Versioned conservative assumptions for isolated-margin simulation."""

    minimum_liquidation_buffer_pct: float = 0.01
    liquidation_fee_rate: float = 0.005
    version: str = "isolated-margin-v1"
    margin_mode: str = "ISOLATED"

    def __post_init__(self) -> None:
        if not self.version.strip():
            raise ValueError("Margin configuration version cannot be empty.")
        if self.margin_mode != "ISOLATED":
            raise ValueError("Phase 4 supports ISOLATED margin only.")
        for name in ("minimum_liquidation_buffer_pct", "liquidation_fee_rate"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value < 0 or value >= 1:
                raise ValueError(f"{name} must be within [0, 1).")


class MaintenanceMarginModel(Protocol):
    """Replaceable maintenance-margin contract."""

    version: str
    status: str

    def rate_for_notional(self, notional: float) -> float: ...

    def calculate(self, notional: float) -> float: ...


@dataclass(frozen=True)
class ApproximateMaintenanceMarginModel:
    """Flat-rate approximation, not an exact Binance historical risk tier."""

    maintenance_margin_rate: float = 0.005
    version: str = "maintenance-margin-approx-v1"
    status: str = "APPROXIMATED"

    def __post_init__(self) -> None:
        rate = float(self.maintenance_margin_rate)
        if not math.isfinite(rate) or rate < 0 or rate >= 1:
            raise ValueError("maintenance_margin_rate must be within [0, 1).")
        if not self.version.strip():
            raise ValueError("Maintenance-margin model version cannot be empty.")
        if self.status != "APPROXIMATED":
            raise ValueError("The flat maintenance-margin model must be labelled APPROXIMATED.")

    def rate_for_notional(self, notional: float) -> float:
        _positive(notional, "notional")
        return float(self.maintenance_margin_rate)

    def calculate(self, notional: float) -> float:
        amount = _positive(notional, "notional")
        return amount * self.rate_for_notional(amount)


def initial_margin(position_notional: float, leverage: int) -> float:
    """Return isolated initial margin; leverage never changes position risk."""

    notional = _positive(position_notional, "position_notional")
    if isinstance(leverage, bool) or int(leverage) != leverage or leverage <= 0:
        raise ValueError("leverage must be a positive integer.")
    return notional / int(leverage)


def maintenance_margin(
    position_notional: float,
    model: MaintenanceMarginModel | None = None,
) -> float:
    selected = model or ApproximateMaintenanceMarginModel()
    return selected.calculate(_positive(position_notional, "position_notional"))


__all__ = [
    "ApproximateMaintenanceMarginModel",
    "IsolatedMarginConfig",
    "MaintenanceMarginModel",
    "initial_margin",
    "maintenance_margin",
]
