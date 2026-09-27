from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from alfred_trader.news.adapters import (
    RssFeedAdapter, SourceUnavailableError, StooqMarketAdapter,
)
from alfred_trader.news.binance import BinanceAnnouncementsAdapter
from alfred_trader.news.fred import FredSeriesAdapter
from alfred_trader.news.contracts import (
    AvailabilityStatus,
    EventCategory,
    EventRecord,
    MacroCategory,
    MacroRecord,
    SourceReliability,
)
from alfred_trader.news.event_study import measure_event_reaction
from alfred_trader.news.ingestion import ingest_once
from alfred_trader.news.snapshots import build_snapshot
from alfred_trader.news.store import NewsMacroStore


UTC = timezone.utc
T0 = datetime(2026, 1, 2, 12, tzinfo=UTC)


def event(**overrides) -> EventRecord:
    values = dict(
        event_id="evt-1", title="Official announcement", summary="Evidence",
        category=EventCategory.PROJECT_ANNOUNCEMENT, source="Official",
        provenance_url="https://example.test/event", source_reliability=SourceReliability.OFFICIAL,
        published_at=T0, received_at=T0 + timedelta(minutes=1), symbols=("BTCUSDT",),
        raw_payload={"id": "evt-1"},
    )
    values.update(overrides)
    return EventRecord(**values)


def macro(**overrides) -> MacroRecord:
    values = dict(
        record_id="macro-1", category=MacroCategory.CPI, source="BLS",
        provenance_url="https://example.test/cpi", source_reliability=SourceReliability.OFFICIAL,
        scheduled_at=T0, published_at=T0, received_at=T0 + timedelta(minutes=1),
        effective_at=T0, value=3.1, unit="percent", raw_payload={"value": 3.1},
    )
    values.update(overrides)
    return MacroRecord(**values)


def test_contract_rejects_future_publication_and_preserves_received_clock():
    with pytest.raises(ValueError, match="published_at"):
        event(published_at=T0 + timedelta(hours=1))
    record = event()
    assert record.point_in_time_available_at == T0 + timedelta(minutes=1)
    assert not record.available_as_of(T0)
    assert record.available_as_of(T0 + timedelta(minutes=1))


def test_store_deduplicates_by_fingerprint_and_snapshot_is_as_of(tmp_path):
    store = NewsMacroStore(tmp_path / "news.sqlite3")
    first = event()
    assert store.save_event(first)
    assert not store.save_event(first)
    assert store.save_macro(macro())
    assert len(build_snapshot(store, T0).events) == 0
    snapshot = build_snapshot(store, T0 + timedelta(minutes=1))
    assert len(snapshot.events) == 1
    assert len(snapshot.macro) == 1
    assert snapshot.events[0].fingerprint == first.fingerprint


def test_store_keeps_source_limited_macro_state(tmp_path):
    store = NewsMacroStore(tmp_path / "news.sqlite3")
    limited = macro(availability=AvailabilityStatus.SOURCE_LIMITED, value=None)
    store.save_macro(limited)
    assert build_snapshot(store, T0 + timedelta(minutes=2)).macro[0].value is None
    assert build_snapshot(store, T0 + timedelta(minutes=2)).macro[0].availability is AvailabilityStatus.SOURCE_LIMITED


def test_rss_adapter_preserves_published_and_received_times(monkeypatch):
    body = b"""<rss><channel><item><title>Listing</title><link>https://example.test/a</link>
    <pubDate>Fri, 02 Jan 2026 12:00:00 GMT</pubDate><description>BTC listing</description></item></channel></rss>"""

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *_): self.close()

    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response(body))
    result = RssFeedAdapter(
        source="Exchange", url="https://example.test/rss", category=EventCategory.LISTING,
    ).fetch(received_at=T0 + timedelta(minutes=2))
    assert len(result.events) == 1
    assert result.events[0].published_at == T0
    assert result.events[0].received_at == T0 + timedelta(minutes=2)
    assert result.events[0].point_in_time_available_at > result.events[0].published_at


def test_rss_adapter_surfaces_network_failure(monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("offline")
    monkeypatch.setattr("urllib.request.urlopen", fail)
    with pytest.raises(SourceUnavailableError, match="unavailable"):
        RssFeedAdapter(
            source="Exchange", url="https://example.test/rss", category=EventCategory.LISTING,
        ).fetch(received_at=T0)


def test_ingestion_isolates_source_failure_without_demo_fallback(tmp_path):
    class Good:
        source = "good"
        reliability = SourceReliability.OFFICIAL

        def fetch(self, *, received_at):
            from alfred_trader.news.adapters import AdapterResult
            return AdapterResult("good", events=(event(received_at=received_at),))

    class Bad:
        source = "bad"
        reliability = SourceReliability.OFFICIAL

        def fetch(self, *, received_at):
            raise SourceUnavailableError("offline")

    store = NewsMacroStore(tmp_path / "news.sqlite3")
    result = ingest_once(store, (Good(), Bad()), received_at=T0 + timedelta(minutes=2))
    assert result == {"sources": 2, "events": 1, "macro": 0, "unavailable": 1}
    assert {health.source for health in store.health()} == {"good", "bad"}
    assert next(health for health in store.health() if health.source == "bad").status is AvailabilityStatus.UNAVAILABLE


def test_stooq_series_have_independent_source_health_keys():
    assert [StooqMarketAdapter(category).source for category in (
        MacroCategory.DXY, MacroCategory.SP500, MacroCategory.NASDAQ, MacroCategory.VIX,
    )] == ["Stooq DXY", "Stooq SP500", "Stooq NASDAQ", "Stooq VIX"]


def test_binance_cms_json_adapter_preserves_official_listing_provenance(monkeypatch):
    body = b'''{"code":"000000","data":{"catalogs":[{"articles":[{"id":7,"code":"abc123","title":"Binance Will List TEST","releaseDate":1767355200000}]}]}}'''

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *_): self.close()

    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response(body))
    result = BinanceAnnouncementsAdapter().fetch(received_at=T0 + timedelta(minutes=2))
    assert len(result.events) == 1
    assert result.events[0].category is EventCategory.LISTING
    assert result.events[0].provenance_url.endswith("articleCode=abc123")
    assert result.events[0].received_at == T0 + timedelta(minutes=2)


def test_fred_adapter_parses_observation_date_and_labels_dollar_proxy(monkeypatch):
    body = b"observation_date,DTWEXBGS\n2026-01-02,121.5\n"

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *_): self.close()

    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response(body))
    result = FredSeriesAdapter(MacroCategory.USD_DOLLAR_PROXY).fetch(received_at=T0)
    assert result.macro[0].unit == "broad_trade_weighted_usd_proxy"
    assert result.macro[0].effective_at == T0.replace(hour=0)
    assert result.macro[0].received_at == T0


def test_event_study_uses_only_pre_event_baseline_and_post_event_prices():
    prices = [
        SimpleNamespace(timestamp=T0 - timedelta(minutes=30), close=100.0),
        SimpleNamespace(timestamp=T0, close=102.0),
        SimpleNamespace(timestamp=T0 + timedelta(hours=1), close=105.0),
    ]
    result = measure_event_reaction(event(), prices, before=timedelta(hours=1), after=timedelta(hours=2))
    assert result.status == "AVAILABLE"
    assert result.baseline_close == 102.0
    assert result.reaction_close == 105.0
    assert result.return_pct == pytest.approx((105 / 102 - 1) * 100)


def test_event_study_fails_closed_without_future_or_baseline_data():
    result = measure_event_reaction(event(), [], before=timedelta(hours=1), after=timedelta(hours=1))
    assert result.status == "UNAVAILABLE"
    assert result.return_pct is None
