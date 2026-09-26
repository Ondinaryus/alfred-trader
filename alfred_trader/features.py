from __future__ import annotations

import math
from statistics import fmean, pstdev

from .domain import MarketData, MarketSnapshot, TechnicalFeatures

MINIMUM_CANDLES = 30


def _ema(values: list[float], period: int) -> float:
    multiplier = 2.0 / (period + 1)
    value = values[0]
    for item in values[1:]:
        value = (item - value) * multiplier + value
    return value


def _rsi(closes: list[float], period: int = 14) -> float:
    changes = [current - previous for previous, current in zip(closes, closes[1:])]
    recent = changes[-period:]
    gains = [max(change, 0.0) for change in recent]
    losses = [max(-change, 0.0) for change in recent]
    average_gain = fmean(gains)
    average_loss = fmean(losses)
    if average_gain == 0 and average_loss == 0:
        return 50.0
    if average_loss == 0:
        return 100.0
    relative_strength = average_gain / average_loss
    return 100.0 - (100.0 / (1.0 + relative_strength))


def _atr(data: MarketData, period: int = 14) -> float:
    true_ranges: list[float] = []
    candles = data.candles
    for previous, current in zip(candles, candles[1:]):
        true_ranges.append(
            max(
                current.high - current.low,
                abs(current.high - previous.close),
                abs(current.low - previous.close),
            )
        )
    return fmean(true_ranges[-period:])


def calculate_features(data: MarketData) -> TechnicalFeatures:
    """Calculate a compact, transparent feature set from recent candles."""

    if len(data.candles) < MINIMUM_CANDLES:
        raise ValueError(f"At least {MINIMUM_CANDLES} candles are required.")

    closes = [candle.close for candle in data.candles]
    volumes = [candle.volume for candle in data.candles]
    if any(value <= 0 or not math.isfinite(value) for value in closes):
        raise ValueError("Candle closes must be finite and positive.")
    if any(value < 0 or not math.isfinite(value) for value in volumes):
        raise ValueError("Candle volumes must be finite and non-negative.")

    returns = [current / previous - 1.0 for previous, current in zip(closes, closes[1:])]
    return_1 = returns[-1]
    ema_fast = _ema(closes, 12)
    ema_slow = _ema(closes, 26)
    rsi = _rsi(closes)
    atr = _atr(data)
    rolling_volatility = pstdev(returns[-20:])
    prior_volume = fmean(volumes[-21:-1])
    volume_change = volumes[-1] / prior_volume - 1.0 if prior_volume > 0 else 0.0

    ema_gap = (ema_fast - ema_slow) / ema_slow
    price_gap = (closes[-1] - ema_fast) / ema_fast
    if ema_gap >= 0.005 and price_gap > 0 and rsi >= 55:
        trend = "strong bull trend"
    elif ema_gap > 0 and price_gap >= 0:
        trend = "bull trend"
    elif ema_gap <= -0.005 and price_gap < 0 and rsi <= 45:
        trend = "strong bear trend"
    elif ema_gap < 0 and price_gap <= 0:
        trend = "bear trend"
    else:
        trend = "range / mixed"

    score = 50.0
    signals: list[str] = []

    if ema_gap > 0.002:
        score += 20
        signals.append("The fast EMA is above the slow EMA.")
    elif ema_gap < -0.002:
        score -= 20
        signals.append("The fast EMA is below the slow EMA.")
    else:
        signals.append("The fast and slow EMAs are close, so trend evidence is weak.")

    if price_gap > 0.001:
        score += 10
        signals.append("Price is above the fast EMA.")
    elif price_gap < -0.001:
        score -= 10
        signals.append("Price is below the fast EMA.")

    if rsi >= 55:
        score += 10
        signals.append(f"RSI {rsi:.1f} shows positive momentum.")
    elif rsi <= 45:
        score -= 10
        signals.append(f"RSI {rsi:.1f} shows negative momentum.")
    else:
        signals.append(f"RSI {rsi:.1f} is neutral.")

    if return_1 > 0:
        score += 5
    elif return_1 < 0:
        score -= 5

    if volume_change >= 0.20 and trend.startswith("strong bull"):
        score += 5
        signals.append("Rising volume supports the bullish move.")
    elif volume_change >= 0.20 and trend.startswith("strong bear"):
        score -= 5
        signals.append("Rising volume supports the bearish move.")

    return TechnicalFeatures(
        return_1=return_1,
        ema_fast=ema_fast,
        ema_slow=ema_slow,
        rsi=rsi,
        atr=atr,
        rolling_volatility=rolling_volatility,
        volume_change=volume_change,
        trend=trend,
        technical_score=max(0.0, min(100.0, score)),
        signals=tuple(signals),
    )


def build_market_snapshot(data: MarketData) -> MarketSnapshot:
    """Convert typed market data into the decision engine's input contract."""

    features = calculate_features(data)
    return MarketSnapshot(
        symbol=data.symbol,
        price=data.latest_price,
        technical_score=features.technical_score,
        derivatives_score=50.0,
        news_score=50.0,
        social_score=50.0,
        volatility=max(features.rolling_volatility, features.atr / data.latest_price),
        regime=features.trend,
        timestamp=data.fetched_at,
        timeframe=data.timeframe,
        volume_24h=data.volume_24h,
        return_1=features.return_1,
        ema_fast=features.ema_fast,
        ema_slow=features.ema_slow,
        rsi=features.rsi,
        atr=features.atr,
        volume_change=features.volume_change,
        data_source=data.source,
        candle_count=len(data.candles),
        feature_signals=features.signals,
    )
