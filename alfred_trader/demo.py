from __future__ import annotations

import math
from datetime import timedelta

from .domain import Candle, MarketData, MarketSnapshot, utc_now
from .features import build_market_snapshot

DEMO_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT")
DEMO_TIMEFRAMES = ("15m", "1h", "4h", "1d")

_TIMEFRAME_SECONDS = {
    "15m": 15 * 60,
    "1h": 60 * 60,
    "4h": 4 * 60 * 60,
    "1d": 24 * 60 * 60,
}

_DEMO_CONFIG = {
    "BTCUSDT": {"price": 64_250.0, "drift": 0.0010, "wave": 0.0007, "volume": 1_100.0},
    "ETHUSDT": {"price": 3_480.0, "drift": 0.0, "wave": 0.0, "volume": 8_500.0},
    "SOLUSDT": {"price": 148.55, "drift": 0.0014, "wave": 0.0010, "volume": 42_000.0},
    "DOGEUSDT": {"price": 0.142, "drift": -0.0012, "wave": 0.0008, "volume": 18_000_000.0},
}


def get_demo_market_data(
    symbol: str, timeframe: str = "1h", *, limit: int = 200
) -> MarketData:
    """Return deterministic synthetic prices, clearly labeled as demo data."""

    normalized_symbol = symbol.upper()
    if normalized_symbol not in _DEMO_CONFIG:
        raise KeyError(f"Unknown demo symbol: {symbol}")
    if timeframe not in _TIMEFRAME_SECONDS:
        raise ValueError(f"Unsupported demo timeframe: {timeframe}")
    if limit < 30:
        raise ValueError("Demo data requires at least 30 candles.")

    config = _DEMO_CONFIG[normalized_symbol]
    closes = [1.0]
    for index in range(1, limit):
        cycle = math.sin(index * 0.41) * float(config["wave"])
        closes.append(closes[-1] * (1.0 + float(config["drift"]) + cycle))

    scale = float(config["price"]) / closes[-1]
    closes = [value * scale for value in closes]
    interval = timedelta(seconds=_TIMEFRAME_SECONDS[timeframe])
    fetched_at = utc_now().replace(second=0, microsecond=0)
    first_open = fetched_at - interval * limit
    candles: list[Candle] = []

    for index, close in enumerate(closes):
        open_price = closes[index - 1] if index else close / (1.0 + float(config["drift"]))
        range_pct = 0.0025 + abs(close / open_price - 1.0) * 0.7
        high = max(open_price, close) * (1.0 + range_pct)
        low = min(open_price, close) * (1.0 - range_pct)
        volume = float(config["volume"]) * (
            1.0 + 0.12 * math.sin(index * 0.23) + 0.25 * index / max(limit - 1, 1)
        )
        open_time = first_open + interval * index
        candles.append(
            Candle(
                symbol=normalized_symbol,
                timeframe=timeframe,
                open_time=open_time,
                close_time=open_time + interval,
                open=open_price,
                high=high,
                low=low,
                close=close,
                volume=max(volume, 0.0),
            )
        )

    bars_per_day = max(1, int(timedelta(days=1) / interval))
    volume_24h = sum(
        candle.volume * candle.close for candle in candles[-bars_per_day:]
    )
    return MarketData(
        symbol=normalized_symbol,
        timeframe=timeframe,
        candles=tuple(candles),
        latest_price=closes[-1],
        volume_24h=volume_24h,
        source="DEMO — deterministic synthetic candles (not live)",
        fetched_at=fetched_at,
    )


def get_demo_snapshot(symbol: str, timeframe: str = "1h") -> MarketSnapshot:
    return build_market_snapshot(get_demo_market_data(symbol, timeframe))


# Backward-compatible default snapshots for callers of the original scaffold.
DEMO_CASES = {symbol: get_demo_snapshot(symbol) for symbol in DEMO_SYMBOLS}
