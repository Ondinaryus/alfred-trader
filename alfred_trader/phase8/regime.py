"""Deterministic regime classification with explicit UNKNOWN and hysteresis."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from .contracts import Availability, ComponentSnapshot, DimensionState, RegimeSnapshot, RegimeTransition


def _fresh(component: ComponentSnapshot) -> bool:
    return component.availability is Availability.AVAILABLE


def _value(component: ComponentSnapshot, name: str):
    return component.values.get(name) if _fresh(component) else None


def _trend(market: ComponentSnapshot) -> DimensionState:
    value = _value(market, "trend_state")
    return {"TREND_UP": DimensionState.TREND_UP, "TREND_DOWN": DimensionState.TREND_DOWN,
            "RANGE": DimensionState.RANGE}.get(value, DimensionState.UNCERTAIN)


def _volatility(market: ComponentSnapshot) -> DimensionState:
    value = _value(market, "realized_volatility")
    if value is None:
        return DimensionState.UNKNOWN
    if value >= 0.08:
        return DimensionState.EXTREME
    if value >= 0.04:
        return DimensionState.HIGH
    if value <= 0.015:
        return DimensionState.LOW
    return DimensionState.NORMAL


def _liquidity(derivatives: ComponentSnapshot) -> DimensionState:
    spread = _value(derivatives, "spread_bps")
    depth = _value(derivatives, "total_book_depth")
    if spread is None and depth is None:
        return DimensionState.UNKNOWN
    if spread is not None and spread >= 100:
        return DimensionState.STRESSED
    if spread is not None and spread >= 25:
        return DimensionState.THIN
    return DimensionState.HEALTHY


def _positioning(derivatives: ComponentSnapshot, market: ComponentSnapshot) -> DimensionState:
    oi = _value(derivatives, "oi_change")
    price = _value(market, "return_1")
    if oi is None or price is None:
        return DimensionState.UNCERTAIN
    if oi < -0.02:
        return DimensionState.DELEVERAGING
    if oi > 0.01 and price > 0:
        return DimensionState.LONG_BUILDUP
    if oi > 0.01 and price < 0:
        return DimensionState.SHORT_BUILDUP
    return DimensionState.NEUTRAL


def _event_risk(news: ComponentSnapshot, macro: ComponentSnapshot) -> DimensionState:
    if not (_fresh(news) or _fresh(macro)):
        return DimensionState.UNKNOWN
    news_values = news.values if _fresh(news) else {}
    macro_values = macro.values if _fresh(macro) else {}
    if news_values.get("critical_recent_count", 0) > 0:
        return DimensionState.EXTREME
    if news_values.get("high_recent_count", 0) > 0 or macro_values.get("event_window", False):
        return DimensionState.EVENT_WINDOW
    if news_values.get("recent_event_count", 0) > 0:
        return DimensionState.ELEVATED
    return DimensionState.NORMAL_RISK


def _overall(trend, volatility, liquidity, positioning, event_risk) -> tuple[str, list[str]]:
    reasons: list[str] = []
    if event_risk is DimensionState.EXTREME or event_risk is DimensionState.EVENT_WINDOW:
        reasons.append("recent high-importance or scheduled macro event evidence")
        return "EVENT_DRIVEN", reasons
    if liquidity is DimensionState.STRESSED:
        reasons.append("order-book liquidity evidence is stressed")
        return "LIQUIDITY_STRESS", reasons
    if positioning is DimensionState.DELEVERAGING:
        reasons.append("open interest is falling with available derivatives evidence")
        return "DELEVERAGING", reasons
    if volatility in {DimensionState.HIGH, DimensionState.EXTREME}:
        reasons.append("realized volatility is high or extreme")
        return "HIGH_VOLATILITY", reasons
    if trend is DimensionState.TREND_UP:
        reasons.append("technical trend evidence is upward")
        return "TRENDING_RISK_ON", reasons
    if trend is DimensionState.TREND_DOWN:
        reasons.append("technical trend evidence is downward")
        return "TRENDING_RISK_OFF", reasons
    if trend is DimensionState.RANGE and volatility is DimensionState.LOW:
        reasons.append("range structure and low realized volatility")
        return "RANGE_LOW_VOL", reasons
    if all(value is DimensionState.UNKNOWN for value in (volatility, liquidity)):
        return "UNKNOWN", ["insufficient fresh market and derivatives evidence"]
    return "MIXED", ["available dimensions do not support a specific regime"]


def classify_regime(
    market: ComponentSnapshot,
    derivatives: ComponentSnapshot,
    news: ComponentSnapshot,
    macro: ComponentSnapshot,
    *,
    previous: RegimeSnapshot | None = None,
    as_of=None,
    minimum_duration: timedelta = timedelta(hours=1),
) -> RegimeSnapshot:
    point = as_of or market.as_of
    trend = _trend(market)
    volatility = _volatility(market)
    liquidity = _liquidity(derivatives)
    positioning = _positioning(derivatives, market)
    event_risk = _event_risk(news, macro)
    overall, reasons = _overall(trend, volatility, liquidity, positioning, event_risk)
    evidence = [
        f"trend={trend.value}", f"volatility={volatility.value}",
        f"liquidity={liquidity.value}", f"derivatives={positioning.value}",
        f"event_macro={event_risk.value}",
    ]
    known = sum(value not in {DimensionState.UNKNOWN, DimensionState.UNCERTAIN} for value in (trend, volatility, liquidity, positioning, event_risk))
    confidence = known / 5 if known else None
    hysteresis = False
    history = () if previous is None else previous.transition_history
    if previous is not None and previous.overall != overall:
        elapsed = (point - previous.as_of).total_seconds()
        if elapsed < minimum_duration.total_seconds():
            overall = previous.overall
            trend, volatility, liquidity, positioning, event_risk = (
                previous.trend, previous.volatility, previous.liquidity,
                previous.derivatives_positioning, previous.event_macro_risk,
            )
            reasons.append(f"hysteresis held prior regime for {minimum_duration}")
            hysteresis = True
        else:
            transition = RegimeTransition(
                transition_id=f"{previous.overall}->{overall}:{point.isoformat()}",
                as_of=point, previous_regime=previous.overall, new_regime=overall,
                reasons=tuple(reasons),
            )
            history = (*history, transition)
    return RegimeSnapshot(
        as_of=point, trend=trend, volatility=volatility, liquidity=liquidity,
        derivatives_positioning=positioning, event_macro_risk=event_risk,
        overall=overall, confidence=confidence,
        confidence_method="deterministic fraction of known regime dimensions; not an ML probability",
        reasons=tuple(reasons), evidence=tuple(evidence), conflicts=(),
        transition_history=history, minimum_duration_seconds=int(minimum_duration.total_seconds()),
        hysteresis_applied=hysteresis,
    )
