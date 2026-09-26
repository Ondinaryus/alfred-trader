"""Versioned point-in-time feature builders for supervised models."""

from __future__ import annotations

from collections import OrderedDict
from datetime import timezone
from typing import Mapping

from ..domain import MarketData, MarketSnapshot
from ..features import MINIMUM_CANDLES, build_market_snapshot
from ..position import PositionState


ENTRY_FEATURE_VERSION = "entry-features-v1"
EXIT_FEATURE_VERSION = "exit-features-v1"

ENTRY_FEATURE_NAMES = (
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

EXIT_FEATURE_NAMES = (
    "unrealized_pnl_pct",
    "current_r",
    "mfe_r",
    "mae_r",
    "distance_from_entry_pct",
    "distance_from_stop_pct",
    "distance_from_next_target_pct",
    "remaining_fraction",
    "bars_in_trade",
    "hours_in_trade",
    "recent_return",
    "return_acceleration",
    "ema_gap_pct",
    "ema_gap_change",
    "rsi",
    "rsi_change",
    "atr_pct",
    "atr_change",
    "rolling_volatility",
    "volatility_change",
    "volume_change",
    "momentum_change",
    "trend_code",
    "entry_confidence",
    "current_entry_probability",
)


def _trend_code(regime: str) -> float:
    normalized = regime.lower()
    if "strong bull" in normalized:
        return 2.0
    if "bull" in normalized:
        return 1.0
    if "strong bear" in normalized:
        return -2.0
    if "bear" in normalized:
        return -1.0
    return 0.0


def entry_features_from_snapshot(snapshot: MarketSnapshot) -> dict[str, float]:
    """Return the exact feature vector used by entry training and inference."""

    if snapshot.ema_fast is None or snapshot.ema_slow is None or snapshot.rsi is None:
        raise ValueError("Entry ML features require a production technical snapshot.")
    if snapshot.atr is None or snapshot.price <= 0:
        raise ValueError("Entry ML features require a valid ATR and price.")
    values = OrderedDict(
        return_1=float(snapshot.return_1),
        ema_gap_pct=float((snapshot.ema_fast - snapshot.ema_slow) / snapshot.ema_slow),
        price_fast_ema_gap_pct=float(
            (snapshot.price - snapshot.ema_fast) / snapshot.ema_fast
        ),
        rsi=float(snapshot.rsi),
        atr_pct=float(snapshot.atr / snapshot.price),
        rolling_volatility=float(snapshot.volatility),
        volume_change=float(snapshot.volume_change),
        technical_score=float(snapshot.technical_score / 100.0),
        trend_code=_trend_code(snapshot.regime),
    )
    return dict(values)


def entry_features_from_market_data(data: MarketData) -> dict[str, float]:
    return entry_features_from_snapshot(build_market_snapshot(data))


def exit_features_from_state(
    state: PositionState,
    data: MarketData,
    *,
    current_entry_probability: float | None = None,
) -> dict[str, float]:
    """Build remaining-opportunity features with no candle after ``data.fetched_at``."""

    if len(data.candles) < MINIMUM_CANDLES + 1:
        raise ValueError(
            f"Exit features require at least {MINIMUM_CANDLES + 1} candles."
        )
    latest = data.candles[-1]
    if latest.close_time != data.fetched_at:
        raise ValueError("Exit feature data must end at its point-in-time timestamp.")
    if latest.close_time.astimezone(timezone.utc) != state.last_evaluation_time:
        raise ValueError("Position state and market features must share one timestamp.")
    current = build_market_snapshot(data)
    previous_data = MarketData(
        symbol=data.symbol,
        timeframe=data.timeframe,
        candles=data.candles[:-1],
        latest_price=data.candles[-2].close,
        volume_24h=data.volume_24h,
        source=data.source,
        fetched_at=data.candles[-2].close_time,
    )
    previous = build_market_snapshot(previous_data)
    if current.ema_fast is None or current.ema_slow is None or current.rsi is None:
        raise ValueError("Exit ML features require production technical features.")
    if current.atr is None or previous.atr is None or previous.ema_fast is None:
        raise ValueError("Exit ML features require ATR and EMA history.")
    if previous.ema_slow is None or previous.rsi is None:
        raise ValueError("Exit ML features require prior EMA/RSI values.")

    direction = 1.0 if state.direction.value == "LONG" else -1.0
    initial_notional = state.entry_price * state.position_size
    initial_risk = state.initial_dollar_risk
    next_target = (
        state.targets[state.next_target_index]
        if state.next_target_index < len(state.targets)
        else state.current_price
    )
    entry_probability = (
        state.current_confidence
        if current_entry_probability is None
        else current_entry_probability
    )
    current_ema_gap = (current.ema_fast - current.ema_slow) / current.ema_slow
    previous_ema_gap = (previous.ema_fast - previous.ema_slow) / previous.ema_slow
    current_atr_pct = current.atr / current.price
    previous_atr_pct = previous.atr / previous.price
    values = OrderedDict(
        unrealized_pnl_pct=(
            state.unrealized_pnl / initial_notional if initial_notional else 0.0
        ),
        current_r=state.current_r,
        mfe_r=state.mfe / initial_risk if initial_risk else 0.0,
        mae_r=state.mae / initial_risk if initial_risk else 0.0,
        distance_from_entry_pct=direction
        * (state.current_price - state.entry_price)
        / state.entry_price,
        distance_from_stop_pct=abs(state.current_price - state.current_stop)
        / state.current_price,
        distance_from_next_target_pct=direction
        * (next_target - state.current_price)
        / state.current_price,
        remaining_fraction=state.remaining_position_size / state.position_size,
        bars_in_trade=float(state.bars_in_trade),
        hours_in_trade=(
            state.last_evaluation_time - state.entry_time
        ).total_seconds()
        / 3_600.0,
        recent_return=current.return_1,
        return_acceleration=current.return_1 - previous.return_1,
        ema_gap_pct=current_ema_gap,
        ema_gap_change=current_ema_gap - previous_ema_gap,
        rsi=current.rsi,
        rsi_change=current.rsi - previous.rsi,
        atr_pct=current_atr_pct,
        atr_change=current_atr_pct - previous_atr_pct,
        rolling_volatility=current.volatility,
        volatility_change=current.volatility - previous.volatility,
        volume_change=current.volume_change,
        momentum_change=(current.rsi - previous.rsi) / 100.0,
        trend_code=_trend_code(current.regime),
        entry_confidence=state.initial_confidence,
        current_entry_probability=float(entry_probability),
    )
    return dict(values)


def ordered_feature_vector(
    features: Mapping[str, float], names: tuple[str, ...]
) -> list[float]:
    missing = [name for name in names if name not in features]
    if missing:
        raise ValueError(f"Missing feature values: {', '.join(missing)}")
    return [float(features[name]) for name in names]
