from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum


class Action(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"
    WAIT = "WAIT"


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""

    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Candle:
    """One read-only OHLCV candle returned by a market-data adapter."""

    symbol: str
    timeframe: str
    open_time: datetime
    close_time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class MarketData:
    """Typed market-data response used by the feature engine."""

    symbol: str
    timeframe: str
    candles: tuple[Candle, ...]
    latest_price: float
    volume_24h: float
    source: str
    fetched_at: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class TechnicalFeatures:
    """Small, explainable feature set calculated from recent candles."""

    return_1: float
    ema_fast: float
    ema_slow: float
    rsi: float
    atr: float
    rolling_volatility: float
    volume_change: float
    trend: str
    technical_score: float
    signals: tuple[str, ...]


@dataclass(frozen=True)
class MarketSnapshot:
    symbol: str
    price: float
    technical_score: float
    derivatives_score: float
    news_score: float
    social_score: float
    volatility: float
    regime: str = "neutral"
    timestamp: datetime = field(default_factory=utc_now)
    timeframe: str = "1h"
    volume_24h: float = 0.0
    return_1: float = 0.0
    ema_fast: float | None = None
    ema_slow: float | None = None
    rsi: float | None = None
    atr: float | None = None
    volume_change: float = 0.0
    data_source: str = "DEMO"
    candle_count: int = 0
    feature_signals: tuple[str, ...] = ()


@dataclass(frozen=True)
class TradeIdea:
    symbol: str
    action: Action
    confidence: float
    entry: float | None
    stop: float | None
    targets: tuple[float, ...]
    requested_leverage: int
    reasons: tuple[str, ...]
    signal_expiry: datetime | None = None


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    approved_leverage: int
    account_risk_pct: float
    dollar_risk: float
    position_notional: float
    required_margin: float
    reasons: tuple[str, ...]


class PaperTradeStatus(str, Enum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"


@dataclass(frozen=True)
class PaperTrade:
    """A simulated position persisted in the local SQLite journal."""

    id: int
    symbol: str
    timeframe: str
    action: Action
    status: PaperTradeStatus
    entry_price: float
    stop_price: float
    targets: tuple[float, ...]
    quantity: float
    position_notional: float
    leverage: int
    dollar_risk: float
    fees: float
    entry_timestamp: datetime
    exit_timestamp: datetime | None
    exit_price: float | None
    exit_reason: str | None
    realized_pnl: float | None
    mfe: float
    mae: float
    decision_reasons: tuple[str, ...]
    risk_reasons: tuple[str, ...]
