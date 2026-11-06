from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from alfred_trader.phase8.contracts import (
    Availability,
    ComponentSnapshot,
    DimensionState,
    RegimeSnapshot,
)
from alfred_trader.phase8.inputs import build_unified_snapshot, detect_disagreements
from alfred_trader.phase8.refresh import refresh_derivatives_features, refresh_market_candles
from alfred_trader.phase8.refresh import _build_raw_current_row
from alfred_trader.phase8.regime import classify_regime
from alfred_trader.phase8.research import RegimeOutcome, evaluate_by_regime
from alfred_trader.phase8.store import Phase8Store

UTC = timezone.utc
T0 = datetime(2026, 9, 27, 12, tzinfo=UTC)


def component(domain, values, *, availability=Availability.AVAILABLE, received=T0, unknowns=()):
    return ComponentSnapshot(
        domain=domain, as_of=T0, availability=availability,
        freshness_seconds=0 if received else None, observed_at=received,
        received_at=received, provenance=(f"https://example.test/{domain}",),
        values=values, unknowns=unknowns, quality="TEST", confidence=0.8,
    )


def test_components_reject_future_received_data():
    with pytest.raises(ValueError, match="after as_of"):
        component("market", {}, received=T0 + timedelta(minutes=1))


def test_unknown_inputs_do_not_become_neutral_or_zero():
    market = component("market", {}, availability=Availability.STALE, unknowns=("price",))
    derivatives = component("derivatives", {}, availability=Availability.UNAVAILABLE, unknowns=("funding",))
    news = component("news", {}, availability=Availability.UNAVAILABLE)
    macro = component("macro", {}, availability=Availability.UNAVAILABLE)
    result = classify_regime(market, derivatives, news, macro)
    assert result.trend is DimensionState.UNCERTAIN
    assert result.volatility is DimensionState.UNKNOWN
    assert result.liquidity is DimensionState.UNKNOWN
    assert result.overall == "UNKNOWN"
    assert result.confidence is None


def test_deterministic_regime_classification():
    market = component("market", {"trend_state": "TREND_UP", "realized_volatility": 0.01, "return_1": 0.02})
    derivatives = component("derivatives", {"spread_bps": 4, "total_book_depth": 1000, "oi_change": 0.03})
    news = component("news", {"recent_event_count": 0, "high_recent_count": 0, "critical_recent_count": 0})
    macro = component("macro", {"event_window": False})
    left = classify_regime(market, derivatives, news, macro)
    right = classify_regime(market, derivatives, news, macro)
    assert left == right
    assert left.overall == "TRENDING_RISK_ON"
    assert left.trend is DimensionState.TREND_UP
    assert left.volatility is DimensionState.LOW
    assert left.liquidity is DimensionState.HEALTHY
    assert left.derivatives_positioning is DimensionState.LONG_BUILDUP


def test_event_window_overrides_directional_regime():
    market = component("market", {"trend_state": "TREND_UP", "realized_volatility": 0.02, "return_1": 0.02})
    derivatives = component("derivatives", {"spread_bps": 4, "oi_change": 0.01})
    news = component("news", {"recent_event_count": 1, "high_recent_count": 1, "critical_recent_count": 0})
    macro = component("macro", {"event_window": False})
    result = classify_regime(market, derivatives, news, macro)
    assert result.overall == "EVENT_DRIVEN"


def test_conflicting_inputs_are_reported_without_directional_decision():
    market = component("market", {"trend_state": "TREND_UP", "realized_volatility": 0.02, "return_1": 0.02})
    derivatives = component("derivatives", {"spread_bps": 4, "oi_change": -0.03, "cvd_change": -0.02})
    news = component("news", {"recent_event_count": 0, "high_recent_count": 0, "critical_recent_count": 0})
    macro = component("macro", {"event_window": False})
    regime = classify_regime(market, derivatives, news, macro)
    narrative = component("narrative", {"acceleration": 1.0})
    token = component("token", {"pool_count": 1, "risk_unknown_components": 1})
    conflicts = detect_disagreements(market, derivatives, narrative, token, regime)
    assert "price rising but CVD falling" in conflicts
    assert "price rising while open interest falls" in conflicts
    assert "narrative acceleration with incomplete token/liquidity risk evidence" in conflicts


def test_hysteresis_holds_short_lived_flip_and_records_later_transition():
    market_up = component("market", {"trend_state": "TREND_UP", "realized_volatility": 0.02, "return_1": 0.02})
    market_down = component("market", {"trend_state": "TREND_DOWN", "realized_volatility": 0.02, "return_1": -0.02})
    derivatives = component("derivatives", {"spread_bps": 4, "oi_change": 0.0})
    news = component("news", {"recent_event_count": 0, "high_recent_count": 0, "critical_recent_count": 0})
    macro = component("macro", {"event_window": False})
    previous = classify_regime(market_up, derivatives, news, macro, as_of=T0)
    held = classify_regime(market_down, derivatives, news, macro, previous=previous, as_of=T0 + timedelta(minutes=5))
    assert held.overall == previous.overall
    assert held.hysteresis_applied
    changed = classify_regime(market_down, derivatives, news, macro, previous=previous, as_of=T0 + timedelta(hours=2))
    assert changed.overall == "TRENDING_RISK_OFF"
    assert changed.transition_history[-1].previous_regime == "TRENDING_RISK_ON"


def test_current_stored_snapshot_preserves_stale_and_unknown_domains(tmp_path):
    import sqlite3

    from alfred_trader.derivatives.feature_store import DerivativesFeatureRow, SQLiteDerivativesFeatureStore
    from alfred_trader.derivatives.snapshot import DERIVATIVES_FEATURE_NAMES
    from alfred_trader.historical import SQLiteHistoricalCandleStore

    historical = tmp_path / "historical.sqlite3"
    SQLiteHistoricalCandleStore(historical)
    with sqlite3.connect(historical) as db:
        db.execute("""INSERT INTO historical_candles
            (source,symbol,timeframe,open_time_ms,close_time_ms,open,high,low,close,volume)
            VALUES (?,?,?,?,?,?,?,?,?,?)""", (
            "binance_public_spot", "BTCUSDT", "15m",
            int((T0 - timedelta(minutes=15)).timestamp() * 1000), int(T0.timestamp() * 1000),
            100, 101, 99, 100, 10,
        ))
    derivatives = tmp_path / "derivatives.sqlite3"
    missing = {name: False for name in DERIVATIVES_FEATURE_NAMES}
    SQLiteDerivativesFeatureStore(derivatives).save(DerivativesFeatureRow(
        "BTCUSDT", T0, T0, {name: None for name in DERIVATIVES_FEATURE_NAMES},
        missing, missing, (), 0.0,
    ))
    snapshot = build_unified_snapshot(
        T0 + timedelta(days=2),
        historical_path=historical,
        derivatives_path=derivatives,
        news_path=tmp_path / "news.sqlite3",
        phase6_path=tmp_path / "phase6.sqlite3",
        phase7_path=tmp_path / "phase7.sqlite3",
    )
    assert snapshot.market.availability is Availability.STALE
    assert snapshot.derivatives.availability is Availability.STALE
    assert snapshot.regime.overall == "UNKNOWN"
    assert any("exchange/whale flows" in item for item in snapshot.unknowns)
    store = Phase8Store(tmp_path / "phase8.sqlite3")
    assert store.save_snapshot(snapshot)
    assert not store.save_snapshot(snapshot)
    assert store.snapshot_count() == 1


def test_research_grouping_is_descriptive_and_deterministic():
    rows = (
        RegimeOutcome("TRENDING_RISK_ON", T0, 1.0, mfe_r=2.0, mae_r=-0.5, model="entry-v1"),
        RegimeOutcome("TRENDING_RISK_ON", T0, -0.5, mfe_r=0.2, mae_r=-1.0, model="entry-v1"),
        RegimeOutcome("UNKNOWN", T0, None, model="entry-v1"),
    )
    result = evaluate_by_regime(rows)
    assert result[0].count == 2
    assert result[0].win_rate == 0.5
    assert result[0].expected_r == 0.25


def test_market_refresh_uses_bounded_public_client_and_appends_current_candles(tmp_path):
    from alfred_trader.domain import Candle

    class FakeClient:
        source = "fake_public_binance"

        def fetch_candles(self, symbol, timeframe, start, end):
            values = []
            cursor = start
            while cursor < end:
                close = cursor + timedelta(minutes=15)
                values.append(Candle(symbol, timeframe, cursor, close, 100, 101, 99, 100.5, 10))
                cursor = close
            return tuple(values)

    result = refresh_market_candles(
        as_of=T0, path=tmp_path / "historical.sqlite3", symbols=("BTCUSDT",),
        lookback=timedelta(hours=1), client=FakeClient(),
    )
    assert result.candles_inserted == 4
    assert result.newest_timestamp == T0.replace(minute=0, second=0, microsecond=0)


def test_derivatives_refresh_is_incremental_and_preserves_feature_high_water_mark(monkeypatch, tmp_path):
    from alfred_trader.derivatives.models import MarketType
    from alfred_trader.derivatives.events import DerivativesEventMetadata, DataQualityStatus
    from alfred_trader.derivatives.positioning import (
        OpenInterestRecord, PositioningRatioFamily, PositioningRatioRecord, TakerBuySellRecord,
    )

    def meta(event_type, timestamp, dataset_id):
        return DerivativesEventMetadata(
            source="test", symbol="BTCUSDT", market_type=MarketType.PERPETUAL,
            event_type=event_type, event_time=timestamp, received_time=timestamp,
            stored_time=timestamp, point_in_time_available_at=timestamp,
            dataset_id=dataset_id, dataset_version="test-v1",
            quality_status=DataQualityStatus.VALID,
        )

    oi = tuple(OpenInterestRecord(meta("OPEN_INTEREST_HISTORY", T0 + timedelta(minutes=15 * index), "oi"), 100 + index, 1000 + index, "15m") for index in range(2))
    taker = (TakerBuySellRecord(meta("TAKER_BUY_SELL_VOLUME", T0 + timedelta(minutes=15), "taker"), "15m", 12, 10, 1.2),)
    positioning = (PositioningRatioRecord(meta("GLOBAL_LONG_SHORT_ACCOUNT_RATIO", T0 + timedelta(minutes=15), "pos"), PositioningRatioFamily.GLOBAL_ACCOUNTS, "15m", 0.55, 0.45, 1.2222),)
    results = {
        "OPEN_INTEREST_HISTORY": SimpleNamespace(records=oi, run=SimpleNamespace(dataset_id="oi-dataset")),
        "TAKER_BUY_SELL": SimpleNamespace(records=taker, run=SimpleNamespace(dataset_id="taker-dataset")),
        "GLOBAL_ACCOUNT_RATIO": SimpleNamespace(records=positioning, run=SimpleNamespace(dataset_id="pos-dataset")),
    }
    monkeypatch.setattr("alfred_trader.phase8.refresh._latest_archive", lambda archive, symbol, stream: results[stream.value])
    first = refresh_derivatives_features(as_of=T0 + timedelta(hours=1), archive_path=tmp_path / "archive.sqlite3", feature_path=tmp_path / "features.sqlite3", symbols=("BTCUSDT",))
    second = refresh_derivatives_features(as_of=T0 + timedelta(hours=1), archive_path=tmp_path / "archive.sqlite3", feature_path=tmp_path / "features.sqlite3", symbols=("BTCUSDT",))
    assert first.rows_inserted == 2
    assert second.rows_inserted == 0
    assert first.newest_timestamp == T0 + timedelta(minutes=15)
    assert first.coverage_by_symbol["BTCUSDT"] > 0


def test_raw_archive_bridge_emits_partial_current_features_without_low_frequency_sources(monkeypatch, tmp_path):
    from alfred_trader.derivatives.events import DataQualityStatus
    from alfred_trader.derivatives.models import MarketType
    from alfred_trader.derivatives.raw_archive import RawArchiveEvent, RawStream
    from alfred_trader.derivatives.feature_store import SQLiteDerivativesFeatureStore

    class FakeRaw:
        def manifests(self, *, symbol, stream):
            return (stream,)

        def replay(self, manifest):
            return events_by_stream[manifest]

    common = dict(
        source="binance", symbol="BTCUSDT", market_type=MarketType.PERPETUAL,
        event_time=T0, received_time=T0, stored_time=T0,
        point_in_time_available_at=T0, quality_status=DataQualityStatus.VALID,
    )
    aggregate = RawArchiveEvent(stream=RawStream.AGGREGATE_TRADE, payload={
        "e": "aggTrade", "s": "BTCUSDT", "a": 1, "p": "100", "q": "2",
        "f": 1, "l": 1, "m": False, "T": int(T0.timestamp() * 1000), "st": 1,
    }, **common)
    depth = RawArchiveEvent(stream=RawStream.DEPTH_SNAPSHOT, payload={
        "s": "BTCUSDT", "lastUpdateId": 2, "E": int(T0.timestamp() * 1000),
        "bids": [["99", "10"]], "asks": [["101", "10"]],
    }, **common)
    events_by_stream = {RawStream.AGGREGATE_TRADE: (aggregate,), RawStream.DEPTH_SNAPSHOT: (depth,)}
    raw = FakeRaw()
    destination = SQLiteDerivativesFeatureStore(tmp_path / "features.sqlite3")
    monkeypatch.setattr("alfred_trader.phase8.refresh._latest_archive", lambda archive, symbol, stream: None)
    class EmptyArchive:
        pass
    result = _build_raw_current_row(symbol="BTCUSDT", as_of=T0 + timedelta(minutes=1), raw=raw, archive=EmptyArchive(), funding_store=None, destination=destination)
    assert result[0] == 1
    row = destination.rows(symbol="BTCUSDT")[-1]
    assert row.features["cvd"] is not None
    assert row.features["book_imbalance"] is not None
    assert row.features["open_interest"] is None
    assert row.availability_mask["open_interest"] is False
