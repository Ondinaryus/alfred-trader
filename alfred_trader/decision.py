from __future__ import annotations

from datetime import timedelta

from .domain import Action, MarketSnapshot, TradeIdea

ALLOWED_LEVERAGE = (1, 2, 3, 5, 7, 10)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _signal_lifetime(timeframe: str) -> timedelta:
    lifetimes = {
        "1m": timedelta(minutes=3),
        "5m": timedelta(minutes=15),
        "15m": timedelta(minutes=45),
        "30m": timedelta(minutes=90),
        "1h": timedelta(hours=3),
        "4h": timedelta(hours=12),
        "1d": timedelta(days=3),
    }
    return lifetimes.get(timeframe, timedelta(hours=3))


def make_trade_idea(snapshot: MarketSnapshot) -> TradeIdea:
    feature_based = snapshot.candle_count > 0 or snapshot.ema_fast is not None
    if feature_based:
        score = snapshot.technical_score
        reasons = [
            f"Transparent technical score: {score:.1f}/100.",
            f"Trend classification: {snapshot.regime}.",
            *snapshot.feature_signals,
            f"Recent candle volatility: {snapshot.volatility:.2%}.",
        ]
    else:
        weights = {
            "technical": 0.45,
            "derivatives": 0.25,
            "news": 0.15,
            "social": 0.15,
        }
        score = (
            snapshot.technical_score * weights["technical"]
            + snapshot.derivatives_score * weights["derivatives"]
            + snapshot.news_score * weights["news"]
            + snapshot.social_score * weights["social"]
        )
        reasons = [
            f"Combined evidence score: {score:.1f}/100.",
            f"Market regime: {snapshot.regime}.",
            f"Observed volatility: {snapshot.volatility:.2%}.",
        ]

    directional_confidence = _clamp(0.50 + abs(score - 50.0) / 100.0, 0.0, 1.0)
    signal_expiry = snapshot.timestamp + _signal_lifetime(snapshot.timeframe)

    if score >= 62:
        action = Action.LONG
        atr_distance = (snapshot.atr or 0.0) / snapshot.price
        stop_distance = max(0.006, snapshot.volatility * 1.2, atr_distance * 1.5)
        entry = snapshot.price
        stop = entry * (1 - stop_distance)
        risk_unit = entry - stop
        targets = (
            entry + risk_unit * 1.5,
            entry + risk_unit * 2.0,
            entry + risk_unit * 3.0,
        )
    elif score <= 38:
        action = Action.SHORT
        atr_distance = (snapshot.atr or 0.0) / snapshot.price
        stop_distance = max(0.006, snapshot.volatility * 1.2, atr_distance * 1.5)
        entry = snapshot.price
        stop = entry * (1 + stop_distance)
        risk_unit = stop - entry
        targets = (
            entry - risk_unit * 1.5,
            entry - risk_unit * 2.0,
            entry - risk_unit * 3.0,
        )
    else:
        wait_confidence = _clamp(1.0 - abs(score - 50.0) / 24.0, 0.50, 1.0)
        return TradeIdea(
            symbol=snapshot.symbol,
            action=Action.WAIT,
            confidence=wait_confidence,
            entry=None,
            stop=None,
            targets=(),
            requested_leverage=1,
            reasons=tuple(reasons + ["Evidence is not strong enough to justify a trade."]),
            signal_expiry=signal_expiry,
        )

    if directional_confidence >= 0.80 and snapshot.volatility < 0.025:
        requested_leverage = 7
    elif directional_confidence >= 0.68 and snapshot.volatility < 0.04:
        requested_leverage = 5
    else:
        requested_leverage = 3

    return TradeIdea(
        symbol=snapshot.symbol,
        action=action,
        confidence=directional_confidence,
        entry=entry,
        stop=stop,
        targets=targets,
        requested_leverage=requested_leverage,
        reasons=tuple(reasons),
        signal_expiry=signal_expiry,
    )
