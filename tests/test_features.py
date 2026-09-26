from datetime import datetime, timedelta, timezone

from alfred_trader.domain import Candle, MarketData
from alfred_trader.features import build_market_snapshot, calculate_features


def market_with_drift(drift: float) -> MarketData:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    closes = [100.0]
    for _ in range(39):
        closes.append(closes[-1] * (1 + drift))
    candles = []
    for index, close in enumerate(closes):
        open_price = closes[index - 1] if index else close
        candles.append(
            Candle(
                symbol="TESTUSDT",
                timeframe="1h",
                open_time=start + timedelta(hours=index),
                close_time=start + timedelta(hours=index + 1),
                open=open_price,
                high=max(open_price, close) * 1.002,
                low=min(open_price, close) * 0.998,
                close=close,
                volume=1_000 + index * 10,
            )
        )
    return MarketData(
        symbol="TESTUSDT",
        timeframe="1h",
        candles=tuple(candles),
        latest_price=closes[-1],
        volume_24h=1_000_000,
        source="test",
        fetched_at=start + timedelta(hours=40),
    )


def test_feature_engine_classifies_uptrend():
    features = calculate_features(market_with_drift(0.003))
    assert features.ema_fast > features.ema_slow
    assert features.rsi > 50
    assert features.atr > 0
    assert features.technical_score >= 62
    assert "bull" in features.trend


def test_snapshot_preserves_market_metadata():
    data = market_with_drift(-0.002)
    snapshot = build_market_snapshot(data)
    assert snapshot.symbol == data.symbol
    assert snapshot.timeframe == data.timeframe
    assert snapshot.candle_count == 40
    assert snapshot.data_source == "test"
    assert snapshot.technical_score <= 38
