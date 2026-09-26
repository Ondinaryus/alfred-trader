"""Explicit, versioned offline labels. Future candles enter only here."""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import pstdev
from typing import Sequence

from ..domain import Action, Candle
from ..position import PositionState


ENTRY_LABEL_VERSION = "entry-triple-barrier-v1"
EXIT_LABEL_VERSION = "exit-remaining-opportunity-v1"


@dataclass(frozen=True)
class EntryLabelSpec:
    horizon_bars: int = 12
    take_profit_pct: float = 0.015
    stop_loss_pct: float = 0.010
    version: str = ENTRY_LABEL_VERSION

    def __post_init__(self) -> None:
        if self.horizon_bars <= 0:
            raise ValueError("horizon_bars must be positive.")
        if self.take_profit_pct <= 0 or self.stop_loss_pct <= 0:
            raise ValueError("Barrier percentages must be positive.")
        if not self.version.strip():
            raise ValueError("Entry label version cannot be empty.")


@dataclass(frozen=True)
class ExitLabelSpec:
    horizon_bars: int = 12
    continuation_threshold_pct: float = 0.005
    material_retracement_fraction: float = 0.50
    material_retracement_floor_pct: float = 0.005
    version: str = EXIT_LABEL_VERSION

    def __post_init__(self) -> None:
        if self.horizon_bars <= 0:
            raise ValueError("horizon_bars must be positive.")
        if self.continuation_threshold_pct <= 0:
            raise ValueError("continuation threshold must be positive.")
        if not 0 < self.material_retracement_fraction <= 1:
            raise ValueError("material retracement fraction must be within (0, 1].")
        if self.material_retracement_floor_pct <= 0:
            raise ValueError("material retracement floor must be positive.")
        if not self.version.strip():
            raise ValueError("Exit label version cannot be empty.")


def _validate_future(future: Sequence[Candle], horizon: int) -> tuple[Candle, ...]:
    if len(future) < horizon:
        raise ValueError(f"At least {horizon} future candles are required for labels.")
    selected = tuple(future[:horizon])
    if any(later.open_time <= earlier.open_time for earlier, later in zip(selected, selected[1:])):
        raise ValueError("Future label candles must be strictly chronological.")
    return selected


def _tp_before_sl(
    future: Sequence[Candle],
    *,
    direction: Action,
    take_profit: float,
    stop: float,
) -> int:
    for candle in future:
        if direction == Action.LONG:
            stop_hit = candle.low <= stop
            target_hit = candle.high >= take_profit
        else:
            stop_hit = candle.high >= stop
            target_hit = candle.low <= take_profit
        # Conservative same-candle ambiguity: the adverse barrier wins.
        if stop_hit:
            return 0
        if target_hit:
            return 1
    return 0


def calculate_entry_labels(
    current: Candle,
    future: Sequence[Candle],
    spec: EntryLabelSpec = EntryLabelSpec(),
) -> dict[str, float]:
    """Calculate future-only entry outcomes from one current close."""

    selected = _validate_future(future, spec.horizon_bars)
    if selected[0].open_time < current.close_time:
        raise ValueError("Entry label future begins before the feature timestamp.")
    price = current.close
    long_target = price * (1.0 + spec.take_profit_pct)
    long_stop = price * (1.0 - spec.stop_loss_pct)
    short_target = price * (1.0 - spec.take_profit_pct)
    short_stop = price * (1.0 + spec.stop_loss_pct)
    closes = [price, *(candle.close for candle in selected)]
    returns = [now / prior - 1.0 for prior, now in zip(closes, closes[1:])]
    return {
        "long_tp_before_sl": float(
            _tp_before_sl(
                selected,
                direction=Action.LONG,
                take_profit=long_target,
                stop=long_stop,
            )
        ),
        "short_tp_before_sl": float(
            _tp_before_sl(
                selected,
                direction=Action.SHORT,
                take_profit=short_target,
                stop=short_stop,
            )
        ),
        "future_return": selected[-1].close / price - 1.0,
        "future_volatility": pstdev(returns) if len(returns) > 1 else 0.0,
        "future_MFE": max(candle.high / price - 1.0 for candle in selected),
        "future_MAE": min(candle.low / price - 1.0 for candle in selected),
    }


def calculate_exit_labels(
    state: PositionState,
    current: Candle,
    future: Sequence[Candle],
    spec: ExitLabelSpec = ExitLabelSpec(),
) -> dict[str, float]:
    """Describe remaining opportunity after an intermediate open-position state."""

    selected = _validate_future(future, spec.horizon_bars)
    if selected[0].open_time < current.close_time:
        raise ValueError("Exit label future begins before the feature timestamp.")
    direction = 1.0 if state.direction == Action.LONG else -1.0
    price = current.close
    favorable_prices = [candle.high if state.direction == Action.LONG else candle.low for candle in selected]
    adverse_prices = [candle.low if state.direction == Action.LONG else candle.high for candle in selected]
    remaining_mfe = max(
        0.0,
        *(direction * (value - price) / price for value in favorable_prices),
    )
    remaining_mae = min(
        0.0,
        *(direction * (value - price) / price for value in adverse_prices),
    )
    future_return = direction * (selected[-1].close - price) / price

    next_target = (
        state.targets[state.next_target_index]
        if state.next_target_index < len(state.targets)
        else None
    )
    target_before_stop = 0
    if next_target is not None:
        target_before_stop = _tp_before_sl(
            selected,
            direction=state.direction,
            take_profit=next_target,
            stop=state.current_stop,
        )

    accumulated_favorable_pct = state.mfe / (state.entry_price * state.position_size)
    retracement_threshold = max(
        spec.material_retracement_floor_pct,
        accumulated_favorable_pct * spec.material_retracement_fraction,
    )
    material_retracement = float(abs(min(remaining_mae, 0.0)) >= retracement_threshold)

    favorable_from_entry = max(
        state.mfe,
        *(
            direction * (value - state.entry_price) * state.position_size
            for value in favorable_prices
        ),
    )
    terminal_from_entry = (
        direction
        * (selected[-1].close - state.entry_price)
        * state.position_size
    )
    giveback = max(0.0, favorable_from_entry - terminal_from_entry)
    values = {
        "favorable_continuation": float(
            remaining_mfe >= spec.continuation_threshold_pct
        ),
        "remaining_MFE": remaining_mfe,
        "remaining_MAE": remaining_mae,
        "future_return_from_current_price": future_return,
        "next_target_before_stop": float(target_before_stop),
        "material_retracement": material_retracement,
        "profit_giveback": giveback,
    }
    if any(not math.isfinite(value) for value in values.values()):
        raise ValueError("Exit labels must be finite.")
    return values
