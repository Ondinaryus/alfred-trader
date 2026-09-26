"""Direction-aware accounting for linear USDT-margined perpetual positions.

Funding cash flows, execution fees, and trading PnL are kept separate so a
trade journal can reconcile every source of return without double counting.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Iterable

from ..domain import Action
from .liquidation import estimated_liquidation_price
from .margin import (
    ApproximateMaintenanceMarginModel,
    IsolatedMarginConfig,
    MaintenanceMarginModel,
    initial_margin,
)


def _positive(value: float, name: str) -> float:
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0:
        raise ValueError(f"{name} must be finite and positive.")
    return numeric


def _non_negative(value: float, name: str) -> float:
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{name} must be finite and non-negative.")
    return numeric


def _direction(direction: Action) -> Action:
    if direction not in (Action.LONG, Action.SHORT):
        raise ValueError("A perpetual position direction must be LONG or SHORT.")
    return direction


def linear_quantity(notional: float, price: float) -> float:
    """Return positive base-asset quantity for a linear USDT contract."""

    return _positive(notional, "notional") / _positive(price, "price")


def trading_pnl(
    direction: Action,
    quantity: float,
    entry_price: float,
    exit_price: float,
) -> float:
    """Calculate fill-to-fill PnL; fees and funding are intentionally excluded."""

    side = _direction(direction)
    qty = _positive(quantity, "quantity")
    entry = _positive(entry_price, "entry_price")
    exit_value = _positive(exit_price, "exit_price")
    multiplier = 1.0 if side == Action.LONG else -1.0
    return multiplier * qty * (exit_value - entry)


def funding_cash_flow(
    direction: Action,
    quantity: float,
    mark_price: float,
    rate: float,
) -> float:
    """Return signed wallet cash flow for one settled funding event.

    Positive means the account receives funding; negative means it pays.
    Positive funding is paid by LONG and received by SHORT. Negative funding
    reverses those roles.
    """

    side = _direction(direction)
    qty = _positive(quantity, "quantity")
    mark = _positive(mark_price, "mark_price")
    funding_rate = float(rate)
    if not math.isfinite(funding_rate):
        raise ValueError("rate must be finite.")
    direction_sign = 1.0 if side == Action.LONG else -1.0
    return -direction_sign * qty * mark * funding_rate


@dataclass(frozen=True)
class FundingCashFlow:
    funding_time: datetime
    funding_rate: float
    mark_price: float
    quantity: float
    direction: Action
    position_notional: float
    cash_flow: float
    funding_paid: float
    funding_received: float

    def __post_init__(self) -> None:
        if self.funding_time.tzinfo is None or self.funding_time.utcoffset() is None:
            raise ValueError("funding_time must be timezone-aware.")
        object.__setattr__(
            self, "funding_time", self.funding_time.astimezone(timezone.utc)
        )

    @classmethod
    def calculate(
        cls,
        *,
        funding_time: datetime,
        funding_rate: float,
        mark_price: float,
        quantity: float,
        direction: Action,
    ) -> "FundingCashFlow":
        qty = _positive(quantity, "quantity")
        mark = _positive(mark_price, "mark_price")
        flow = funding_cash_flow(direction, qty, mark, funding_rate)
        return cls(
            funding_time=funding_time,
            funding_rate=float(funding_rate),
            mark_price=mark,
            quantity=qty,
            direction=_direction(direction),
            position_notional=qty * mark,
            cash_flow=flow,
            funding_paid=max(-flow, 0.0),
            funding_received=max(flow, 0.0),
        )


@dataclass(frozen=True)
class FundingSummary:
    funding_paid: float = 0.0
    funding_received: float = 0.0
    net_funding: float = 0.0
    event_count: int = 0


def accumulate_funding(events: Iterable[FundingCashFlow]) -> FundingSummary:
    items = tuple(events)
    return FundingSummary(
        funding_paid=sum(item.funding_paid for item in items),
        funding_received=sum(item.funding_received for item in items),
        net_funding=sum(item.cash_flow for item in items),
        event_count=len(items),
    )


@dataclass(frozen=True)
class PerpetualPosition:
    direction: Action
    entry_price: float
    quantity: float
    leverage: int
    initial_margin: float
    current_mark_price: float
    estimated_liquidation_price: float
    maintenance_margin_model: str
    maintenance_margin_model_version: str
    realized_trading_pnl: float = 0.0
    fees: float = 0.0
    funding_paid: float = 0.0
    funding_received: float = 0.0
    funding_events: int = 0

    def __post_init__(self) -> None:
        _direction(self.direction)
        for name in (
            "entry_price",
            "quantity",
            "initial_margin",
            "current_mark_price",
        ):
            _positive(float(getattr(self, name)), name)
        if self.estimated_liquidation_price < 0 or not math.isfinite(
            self.estimated_liquidation_price
        ):
            raise ValueError("estimated_liquidation_price must be finite and non-negative.")
        if self.leverage <= 0:
            raise ValueError("leverage must be positive.")
        for name in ("fees", "funding_paid", "funding_received"):
            _non_negative(float(getattr(self, name)), name)

    @property
    def entry_notional(self) -> float:
        return self.quantity * self.entry_price

    @property
    def mark_notional(self) -> float:
        return self.quantity * self.current_mark_price

    @property
    def unrealized_pnl(self) -> float:
        return trading_pnl(
            self.direction,
            self.quantity,
            self.entry_price,
            self.current_mark_price,
        )

    @property
    def net_funding(self) -> float:
        return self.funding_received - self.funding_paid


@dataclass(frozen=True)
class PerpetualAccountSnapshot:
    wallet_balance: float
    unrealized_pnl: float
    equity: float
    margin_used: float
    maintenance_margin: float
    available_balance: float
    margin_utilization: float
    mark_price: float | None
    position_notional: float
    funding_paid: float
    funding_received: float
    net_funding: float
    fees: float


@dataclass(frozen=True)
class PositionCloseResult:
    closed_quantity: float
    exit_price: float
    gross_trading_pnl: float
    exit_fee: float
    total_fees: float
    funding_paid: float
    funding_received: float
    net_funding: float
    net_pnl: float
    remaining_quantity: float


class PerpetualAccount:
    """Single-position isolated-margin account for deterministic simulation."""

    def __init__(
        self,
        wallet_balance: float,
        *,
        margin_config: IsolatedMarginConfig | None = None,
        maintenance_model: MaintenanceMarginModel | None = None,
    ) -> None:
        self.wallet_balance = _positive(wallet_balance, "wallet_balance")
        self.margin_config = margin_config or IsolatedMarginConfig()
        self.maintenance_model = (
            maintenance_model or ApproximateMaintenanceMarginModel()
        )
        self.position: PerpetualPosition | None = None

    def open(
        self,
        direction: Action,
        *,
        entry_price: float,
        position_notional: float,
        leverage: int,
        entry_fee_rate: float = 0.0,
    ) -> PerpetualPosition:
        if self.position is not None:
            raise ValueError("The Phase 4 account supports one isolated position at a time.")
        side = _direction(direction)
        entry = _positive(entry_price, "entry_price")
        notional = _positive(position_notional, "position_notional")
        margin = initial_margin(notional, leverage)
        fee_rate = _non_negative(entry_fee_rate, "entry_fee_rate")
        entry_fee = notional * fee_rate
        if margin + entry_fee > self.wallet_balance + 1e-12:
            raise ValueError("Insufficient available balance for initial margin and entry fee.")
        quantity = linear_quantity(notional, entry)
        liquidation = estimated_liquidation_price(
            side,
            quantity,
            entry,
            margin,
            maintenance_model=self.maintenance_model,
        )
        self.wallet_balance -= entry_fee
        self.position = PerpetualPosition(
            direction=side,
            entry_price=entry,
            quantity=quantity,
            leverage=int(leverage),
            initial_margin=margin,
            current_mark_price=entry,
            estimated_liquidation_price=liquidation,
            maintenance_margin_model=self.maintenance_model.status,
            maintenance_margin_model_version=self.maintenance_model.version,
            fees=entry_fee,
        )
        return self.position

    open_position = open

    def mark_to_market(self, mark_price: float) -> PerpetualAccountSnapshot:
        mark = _positive(mark_price, "mark_price")
        if self.position is not None:
            self.position = replace(self.position, current_mark_price=mark)
        return self.snapshot()

    def apply_funding(
        self,
        *,
        funding_time: datetime,
        funding_rate: float,
        mark_price: float | None = None,
    ) -> FundingCashFlow:
        if self.position is None:
            raise ValueError("Funding cannot be applied without an open position.")
        mark = (
            self.position.current_mark_price
            if mark_price is None
            else _positive(mark_price, "mark_price")
        )
        event = FundingCashFlow.calculate(
            funding_time=funding_time,
            funding_rate=funding_rate,
            mark_price=mark,
            quantity=self.position.quantity,
            direction=self.position.direction,
        )
        self.wallet_balance += event.cash_flow
        updated_paid = self.position.funding_paid + event.funding_paid
        updated_received = self.position.funding_received + event.funding_received
        effective_collateral = max(
            self.position.initial_margin + updated_received - updated_paid,
            1e-12,
        )
        liquidation = estimated_liquidation_price(
            self.position.direction,
            self.position.quantity,
            self.position.entry_price,
            effective_collateral,
            maintenance_model=self.maintenance_model,
        )
        self.position = replace(
            self.position,
            current_mark_price=mark,
            funding_paid=updated_paid,
            funding_received=updated_received,
            funding_events=self.position.funding_events + 1,
            estimated_liquidation_price=liquidation,
        )
        return event

    def close(
        self,
        exit_price: float,
        *,
        close_fraction: float = 1.0,
        exit_fee_rate: float = 0.0,
    ) -> PositionCloseResult:
        if self.position is None:
            raise ValueError("There is no open perpetual position.")
        price = _positive(exit_price, "exit_price")
        if not math.isfinite(close_fraction) or not 0 < close_fraction <= 1:
            raise ValueError("close_fraction must be within (0, 1].")
        rate = _non_negative(exit_fee_rate, "exit_fee_rate")
        current = self.position
        closed_quantity = current.quantity * close_fraction
        gross = trading_pnl(
            current.direction,
            closed_quantity,
            current.entry_price,
            price,
        )
        fee = closed_quantity * price * rate
        self.wallet_balance += gross - fee
        remaining = max(0.0, current.quantity - closed_quantity)
        funding_paid = current.funding_paid
        funding_received = current.funding_received
        net_funding = current.net_funding
        # Funding is already reflected in wallet_balance. It is included here
        # only for full-trade attribution, never subtracted a second time.
        net_pnl = gross - fee
        if remaining <= current.quantity * 1e-12:
            net_pnl = (
                current.realized_trading_pnl
                + gross
                - (current.fees + fee)
                + net_funding
            )
            self.position = None
            remaining = 0.0
        else:
            remaining_fraction = remaining / current.quantity
            self.position = replace(
                current,
                quantity=remaining,
                initial_margin=current.initial_margin * remaining_fraction,
                current_mark_price=price,
                realized_trading_pnl=current.realized_trading_pnl + gross,
                fees=current.fees + fee,
            )
        return PositionCloseResult(
            closed_quantity=closed_quantity,
            exit_price=price,
            gross_trading_pnl=gross,
            exit_fee=fee,
            total_fees=current.fees + fee,
            funding_paid=funding_paid,
            funding_received=funding_received,
            net_funding=net_funding,
            net_pnl=net_pnl,
            remaining_quantity=remaining,
        )

    close_position = close

    def snapshot(self) -> PerpetualAccountSnapshot:
        position = self.position
        if position is None:
            return PerpetualAccountSnapshot(
                wallet_balance=self.wallet_balance,
                unrealized_pnl=0.0,
                equity=self.wallet_balance,
                margin_used=0.0,
                maintenance_margin=0.0,
                available_balance=self.wallet_balance,
                margin_utilization=0.0,
                mark_price=None,
                position_notional=0.0,
                funding_paid=0.0,
                funding_received=0.0,
                net_funding=0.0,
                fees=0.0,
            )
        unrealized = position.unrealized_pnl
        equity = self.wallet_balance + unrealized
        margin_used = position.initial_margin
        maintenance = self.maintenance_model.calculate(position.mark_notional)
        # Initial margin is reserved rather than spent.  Available margin is
        # therefore mark-to-market equity less the reserved isolated margin;
        # unrealized losses reduce headroom and unrealized gains increase it.
        available = max(0.0, equity - margin_used)
        utilization = margin_used / equity if equity > 0 else math.inf
        return PerpetualAccountSnapshot(
            wallet_balance=self.wallet_balance,
            unrealized_pnl=unrealized,
            equity=equity,
            margin_used=margin_used,
            maintenance_margin=maintenance,
            available_balance=available,
            margin_utilization=utilization,
            mark_price=position.current_mark_price,
            position_notional=position.mark_notional,
            funding_paid=position.funding_paid,
            funding_received=position.funding_received,
            net_funding=position.net_funding,
            fees=position.fees,
        )


__all__ = [
    "FundingCashFlow",
    "FundingSummary",
    "PerpetualAccount",
    "PerpetualAccountSnapshot",
    "PerpetualPosition",
    "PositionCloseResult",
    "accumulate_funding",
    "funding_cash_flow",
    "linear_quantity",
    "trading_pnl",
]
