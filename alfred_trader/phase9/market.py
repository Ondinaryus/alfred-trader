"""Read-only, bounded, closed-candle inputs for point-in-time shadow exits."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from alfred_trader.domain import Candle, MarketData


def closed_market_data(path: str | Path, symbol: str, as_of: datetime) -> MarketData:
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(f"Closed-candle cache unavailable: {source}")
    with sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        rows = db.execute("""SELECT open_time_ms,close_time_ms,open,high,low,close,volume
            FROM historical_candles WHERE source=? AND symbol=? AND timeframe=? AND close_time_ms<=?
            ORDER BY open_time_ms DESC LIMIT 120""", ("binance_public_spot", symbol, "15m",
                  int(as_of.timestamp() * 1000))).fetchall()
    if len(rows) < 31:
        raise ValueError("Exit features need at least 31 closed point-in-time candles.")
    candles = tuple(Candle(symbol, "15m",
                           datetime.fromtimestamp(row[0] / 1000, tz=timezone.utc),
                           datetime.fromtimestamp(row[1] / 1000, tz=timezone.utc),
                           *map(float, row[2:])) for row in reversed(rows))
    if any(candle.close_time > as_of or candle.open_time >= candle.close_time for candle in candles):
        raise ValueError("Future or invalid candle in Exit Brain input.")
    if any((right.open_time - left.open_time).total_seconds() != 900 for left, right in zip(candles, candles[1:])):
        raise ValueError("Incomplete 15-minute candle history; Exit Brain unavailable.")
    return MarketData(symbol, "15m", candles, candles[-1].close,
                      sum(candle.volume for candle in candles[-96:]),
                      "binance_public_spot", candles[-1].close_time)
