"""Reusable point-in-time position-management contracts and pure state updates.

This module has no Streamlit, storage, or exchange dependency. Backtest, paper,
and a future controlled live service can therefore share the same validated
contracts. Money-valued PnL, MFE, and MAE use the account quote currency.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from typing import Mapping

from .domain import Action


class PositionAction(str, Enum):
    HOLD = "HOLD"
    TAKE_PARTIAL_PROFIT = "TAKE_PARTIAL_PROFIT"
    MOVE_STOP = "MOVE_STOP"
    TRAIL_STOP = "TRAIL_STOP"
    REDUCE_POSITION = "REDUCE_POSITION"
    EXIT_FULL = "EXIT_FULL"
    EMERGENCY_EXIT = "EMERGENCY_EXIT"


def _aware_utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _finite(value: float, name: str) -> None:
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite.")


def _probability(value: float | None, name: str) -> None:
    if value is not None and (not math.isfinite(value) or not 0.0 <= value <= 1.0):
        raise ValueError(f"{name} must be within [0, 1].")


@dataclass(frozen=True)
class PositionState:
    """Persistent state for one open or just-closed simulated position."""

    trade_id: str
    symbol: str
    direction: Action
    entry_time: datetime
    entry_price: float
    current_price: float
    initial_stop: float
    current_stop: float
    targets: tuple[float, ...]
    initial_confidence: float
    current_confidence: float
    position_size: float
    remaining_position_size: float
    approved_leverage: int
    unrealized_pnl: float
    realized_pnl: float
    current_r: float
    mfe: float
    mae: float
    bars_in_trade: int
    original_reasons: tuple[str, ...]
    current_reasons: tuple[str, ...]
    last_position_action: PositionAction
    last_evaluation_time: datetime
    initial_forecast: Mapping[str, float] = field(default_factory=dict)
    current_forecast: Mapping[str, float] = field(default_factory=dict)
    next_target_index: int = 0
    # Optional Phase 4 context. These fields are deliberately absent from the
    # frozen Phase 3 feature-name tuples; old SPOT states retain their exact
    # behavior through the defaults below.
    market_type: str = "SPOT"
    mark_price: float | None = None
    mark_to_market_unrealized_pnl: float | None = None
    funding_paid: float = 0.0
    funding_received: float = 0.0
    initial_margin: float | None = None
    maintenance_margin_estimate: float | None = None
    estimated_liquidation_price: float | None = None
    distance_to_liquidation_pct: float | None = None
    liquidation_buffer_to_stop: float | None = None
    margin_utilization: float | None = None

    def __post_init__(self) -> None:
        if not self.trade_id.strip():
            raise ValueError("trade_id cannot be empty.")
        if not self.symbol.strip():
            raise ValueError("symbol cannot be empty.")
        if self.direction not in (Action.LONG, Action.SHORT):
            raise ValueError("Position direction must be LONG or SHORT.")
        object.__setattr__(self, "entry_time", _aware_utc(self.entry_time, "entry_time"))
        object.__setattr__(
            self,
            "last_evaluation_time",
            _aware_utc(self.last_evaluation_time, "last_evaluation_time"),
        )
        if self.last_evaluation_time < self.entry_time:
            raise ValueError("last_evaluation_time cannot precede entry_time.")
        for name in (
            "entry_price",
            "current_price",
            "initial_stop",
            "current_stop",
            "position_size",
            "remaining_position_size",
            "unrealized_pnl",
            "realized_pnl",
            "current_r",
            "mfe",
            "mae",
        ):
            _finite(float(getattr(self, name)), name)
        if min(self.entry_price, self.current_price, self.initial_stop, self.current_stop) <= 0:
            raise ValueError("Position prices and stops must be positive.")
        if self.position_size <= 0:
            raise ValueError("position_size must be positive.")
        if not 0 <= self.remaining_position_size <= self.position_size + 1e-12:
            raise ValueError("remaining_position_size must be within [0, position_size].")
        if self.approved_leverage <= 0:
            raise ValueError("approved_leverage must be positive.")
        _probability(self.initial_confidence, "initial_confidence")
        _probability(self.current_confidence, "current_confidence")
        if self.mfe < 0:
            raise ValueError("mfe must be non-negative.")
        if self.mae > 0:
            raise ValueError("mae must be non-positive.")
        if self.bars_in_trade < 0 or self.next_target_index < 0:
            raise ValueError("Position counters cannot be negative.")
        if self.next_target_index > len(self.targets):
            raise ValueError("next_target_index exceeds the target count.")
        if any(not math.isfinite(value) or value <= 0 for value in self.targets):
            raise ValueError("Position targets must be finite and positive.")
        normalized_market_type = self.market_type.strip().upper()
        if normalized_market_type not in {"SPOT", "PERPETUAL"}:
            raise ValueError("market_type must be SPOT or PERPETUAL.")
        object.__setattr__(self, "market_type", normalized_market_type)
        for name in ("mark_price", "initial_margin"):
            value = getattr(self, name)
            if value is not None and (not math.isfinite(value) or value <= 0):
                raise ValueError(f"{name} must be finite and positive when supplied.")
        if self.maintenance_margin_estimate is not None and (
            not math.isfinite(self.maintenance_margin_estimate)
            or self.maintenance_margin_estimate < 0
        ):
            raise ValueError(
                "maintenance_margin_estimate must be finite and non-negative when supplied."
            )
        if self.estimated_liquidation_price is not None and (
            not math.isfinite(self.estimated_liquidation_price)
            or self.estimated_liquidation_price < 0
        ):
            raise ValueError(
                "estimated_liquidation_price must be finite and non-negative when supplied."
            )
        if self.mark_to_market_unrealized_pnl is not None:
            _finite(
                self.mark_to_market_unrealized_pnl,
                "mark_to_market_unrealized_pnl",
            )
        for name in ("funding_paid", "funding_received"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and non-negative.")
        for name in (
            "distance_to_liquidation_pct",
            "liquidation_buffer_to_stop",
            "margin_utilization",
        ):
            value = getattr(self, name)
            if value is not None and not math.isfinite(value):
                raise ValueError(f"{name} must be finite when supplied.")
        if self.margin_utilization is not None and self.margin_utilization < 0:
            raise ValueError("margin_utilization must be non-negative when supplied.")
        if self.direction == Action.LONG:
            if self.initial_stop >= self.entry_price:
                raise ValueError("A LONG initial stop must be below entry.")
            if self.current_stop < self.initial_stop:
                raise ValueError("A LONG current stop cannot widen below the initial stop.")
        else:
            if self.initial_stop <= self.entry_price:
                raise ValueError("A SHORT initial stop must be above entry.")
            if self.current_stop > self.initial_stop:
                raise ValueError("A SHORT current stop cannot widen above the initial stop.")

    @property
    def current_R(self) -> float:
        """Specification-compatible alias for the current R multiple."""

        return self.current_r

    @property
    def initial_dollar_risk(self) -> float:
        return abs(self.entry_price - self.initial_stop) * self.position_size

    @property
    def is_open(self) -> bool:
        return self.remaining_position_size > self.position_size * 1e-12

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["direction"] = self.direction.value
        payload["last_position_action"] = self.last_position_action.value
        payload["entry_time"] = self.entry_time.isoformat()
        payload["last_evaluation_time"] = self.last_evaluation_time.isoformat()
        payload["current_R"] = self.current_r
        return payload


@dataclass(frozen=True)
class PositionDecision:
    """Exactly one requested position-management action."""

    action: PositionAction
    confidence: float
    close_fraction: float
    new_stop: float | None
    reason_codes: tuple[str, ...]
    human_readable_reasons: tuple[str, ...]
    timestamp: datetime
    model_version: str
    feature_version: str = ""
    continuation_probability: float | None = None
    retracement_probability: float | None = None
    expected_remaining_return: float | None = None
    uncertainty: float | None = None
    primary_features: tuple[tuple[str, float], ...] = ()

    def __post_init__(self) -> None:
        _probability(self.confidence, "confidence")
        _probability(self.continuation_probability, "continuation_probability")
        _probability(self.retracement_probability, "retracement_probability")
        _probability(self.uncertainty, "uncertainty")
        if self.expected_remaining_return is not None:
            _finite(self.expected_remaining_return, "expected_remaining_return")
        _finite(self.close_fraction, "close_fraction")
        if self.new_stop is not None and (
            not math.isfinite(self.new_stop) or self.new_stop <= 0
        ):
            raise ValueError("new_stop must be finite and positive when supplied.")
        object.__setattr__(self, "timestamp", _aware_utc(self.timestamp, "timestamp"))
        if not self.model_version.strip():
            raise ValueError("model_version cannot be empty.")
        if not self.reason_codes or not self.human_readable_reasons:
            raise ValueError("Every position decision requires coded and readable reasons.")

        if self.action == PositionAction.HOLD:
            valid = self.close_fraction == 0 and self.new_stop is None
        elif self.action in (
            PositionAction.TAKE_PARTIAL_PROFIT,
            PositionAction.REDUCE_POSITION,
        ):
            valid = 0 < self.close_fraction < 1 and self.new_stop is None
        elif self.action in (PositionAction.EXIT_FULL, PositionAction.EMERGENCY_EXIT):
            valid = self.close_fraction == 1 and self.new_stop is None
        else:
            valid = self.close_fraction == 0 and self.new_stop is not None
        if not valid:
            raise ValueError(f"Invalid payload for {self.action.value}.")

    def validate_for(self, state: PositionState) -> None:
        """Validate direction-specific invariants against current state."""

        if self.timestamp < state.last_evaluation_time:
            raise ValueError("A position decision cannot predate the latest state.")
        if self.action not in (PositionAction.MOVE_STOP, PositionAction.TRAIL_STOP):
            return
        assert self.new_stop is not None
        if state.direction == Action.LONG:
            if self.new_stop < state.current_stop or self.new_stop < state.initial_stop:
                raise ValueError("A LONG stop cannot move downward or widen original risk.")
            if self.new_stop >= state.current_price:
                raise ValueError("A LONG managed stop must remain below current price.")
        else:
            if self.new_stop > state.current_stop or self.new_stop > state.initial_stop:
                raise ValueError("A SHORT stop cannot move upward or widen original risk.")
            if self.new_stop <= state.current_price:
                raise ValueError("A SHORT managed stop must remain above current price.")


@dataclass(frozen=True)
class PositionApplication:
    state: PositionState
    closed_quantity: float = 0.0
    gross_pnl: float = 0.0
    fee: float = 0.0
    net_pnl: float = 0.0


@dataclass(frozen=True)
class PositionRiskAssessment:
    approved: bool
    reasons: tuple[str, ...]


def update_position_state(
    state: PositionState,
    *,
    current_price: float,
    high: float,
    low: float,
    timestamp: datetime,
    current_confidence: float | None = None,
    current_forecast: Mapping[str, float] | None = None,
    current_reasons: tuple[str, ...] | None = None,
) -> PositionState:
    """Advance state with one fully observed, reachable point-in-time bar.

    The caller must resolve hard-stop and conservative same-bar ambiguity first.
    This function intentionally has no access to any later candle.
    """

    evaluated_at = _aware_utc(timestamp, "timestamp")
    if evaluated_at <= state.last_evaluation_time:
        raise ValueError("Position state updates must be strictly chronological.")
    if not all(math.isfinite(value) and value > 0 for value in (current_price, high, low)):
        raise ValueError("Position update prices must be finite and positive.")
    if low > high or not low <= current_price <= high:
        raise ValueError("Position update OHLC values are inconsistent.")

    multiplier = 1.0 if state.direction == Action.LONG else -1.0
    favorable_price = high if state.direction == Action.LONG else low
    adverse_price = low if state.direction == Action.LONG else high
    favorable = multiplier * (favorable_price - state.entry_price) * state.position_size
    adverse = multiplier * (adverse_price - state.entry_price) * state.position_size
    unrealized = (
        multiplier
        * (current_price - state.entry_price)
        * state.remaining_position_size
    )
    initial_risk = state.initial_dollar_risk
    current_r = (
        (state.realized_pnl + unrealized) / initial_risk if initial_risk > 0 else 0.0
    )
    confidence = state.current_confidence if current_confidence is None else current_confidence
    _probability(confidence, "current_confidence")

    return replace(
        state,
        current_price=current_price,
        current_confidence=confidence,
        unrealized_pnl=unrealized,
        current_r=current_r,
        mfe=max(state.mfe, favorable, 0.0),
        mae=min(state.mae, adverse, 0.0),
        bars_in_trade=state.bars_in_trade + 1,
        current_reasons=(
            state.current_reasons if current_reasons is None else current_reasons
        ),
        current_forecast=(
            state.current_forecast if current_forecast is None else dict(current_forecast)
        ),
        last_evaluation_time=evaluated_at,
    )


def apply_position_decision(
    state: PositionState,
    decision: PositionDecision,
    *,
    execution_price: float | None = None,
    fee_rate: float = 0.0,
    execution_timestamp: datetime | None = None,
) -> PositionApplication:
    """Apply one validated action without resetting position history."""

    decision.validate_for(state)
    if not math.isfinite(fee_rate) or fee_rate < 0:
        raise ValueError("fee_rate must be finite and non-negative.")
    price = state.current_price if execution_price is None else execution_price
    if not math.isfinite(price) or price <= 0:
        raise ValueError("execution_price must be finite and positive.")
    applied_at = (
        decision.timestamp
        if execution_timestamp is None
        else _aware_utc(execution_timestamp, "execution_timestamp")
    )
    if applied_at < decision.timestamp:
        raise ValueError("Execution cannot precede the position decision.")

    common = {
        "last_position_action": decision.action,
        "current_reasons": decision.human_readable_reasons,
        "last_evaluation_time": applied_at,
        "current_confidence": decision.confidence,
        "current_forecast": {
            key: value
            for key, value in {
                "continuation_probability": decision.continuation_probability,
                "retracement_probability": decision.retracement_probability,
                "expected_remaining_return": decision.expected_remaining_return,
                "uncertainty": decision.uncertainty,
            }.items()
            if value is not None
        },
    }

    if decision.action == PositionAction.HOLD:
        return PositionApplication(replace(state, **common))
    if decision.action in (PositionAction.MOVE_STOP, PositionAction.TRAIL_STOP):
        assert decision.new_stop is not None
        return PositionApplication(replace(state, current_stop=decision.new_stop, **common))

    closed_quantity = state.remaining_position_size * decision.close_fraction
    multiplier = 1.0 if state.direction == Action.LONG else -1.0
    gross = multiplier * (price - state.entry_price) * closed_quantity
    fee = abs(price * closed_quantity) * fee_rate
    net = gross - fee
    remaining = max(0.0, state.remaining_position_size - closed_quantity)
    unrealized = multiplier * (price - state.entry_price) * remaining
    realized = state.realized_pnl + net
    initial_risk = state.initial_dollar_risk
    current_r = (realized + unrealized) / initial_risk if initial_risk > 0 else 0.0
    next_state = replace(
        state,
        current_price=price,
        remaining_position_size=remaining,
        unrealized_pnl=unrealized,
        realized_pnl=realized,
        current_r=current_r,
        **common,
    )
    return PositionApplication(next_state, closed_quantity, gross, fee, net)


def atr_trailing_stop(
    state: PositionState,
    *,
    atr: float,
    multiplier: float = 2.0,
    minimum_tick: float = 1e-12,
) -> float | None:
    """Return a deterministic monotonic ATR stop or ``None`` if no move exists."""

    if not math.isfinite(atr) or atr <= 0:
        return None
    if not math.isfinite(multiplier) or multiplier <= 0:
        raise ValueError("ATR trailing multiplier must be finite and positive.")
    if state.direction == Action.LONG:
        candidate = max(state.current_stop, state.current_price - atr * multiplier)
        candidate = min(candidate, state.current_price - minimum_tick)
        return candidate if candidate > state.current_stop else None
    candidate = min(state.current_stop, state.current_price + atr * multiplier)
    candidate = max(candidate, state.current_price + minimum_tick)
    return candidate if candidate < state.current_stop else None
