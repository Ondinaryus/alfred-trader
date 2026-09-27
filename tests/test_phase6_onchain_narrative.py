from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.phase6.adapters import (
    AdapterResult, BlockchainChartsAdapter, Phase6SourceUnavailable,
)
from alfred_trader.phase6.contracts import (
    NarrativeRecord, OnChainRecord, Phase6Availability, Phase6Reliability,
)
from alfred_trader.phase6.features import build_narrative_features
from alfred_trader.phase6.ingestion import ingest_once
from alfred_trader.phase6.snapshots import build_snapshot
from alfred_trader.phase6.store import Phase6Store

UTC = timezone.utc
T0 = datetime(2026, 1, 2, 12, tzinfo=UTC)


def chain(**changes):
    values = dict(
        record_id="chain-1", source="test", provenance_url="https://example.test/chain",
        reliability=Phase6Reliability.STRUCTURED_PROVIDER, chain="BITCOIN", entity="BTC",
        metric="activity", observed_at=T0, received_at=T0 + timedelta(minutes=1),
        value=10.0, unit="count", raw_payload={"value": 10},
    )
    values.update(changes)
    return OnChainRecord(**values)


def narrative(**changes):
    values = dict(
        record_id="narrative-1", source="test", provenance_url="https://example.test/story",
        reliability=Phase6Reliability.PUBLIC_ACTIVITY_PROXY, topic="bitcoin", title="Bitcoin story",
        entities=("BTC",), published_at=T0, observed_at=T0, received_at=T0 + timedelta(minutes=1),
        engagement=5, raw_payload={"id": "narrative-1"},
    )
    values.update(changes)
    return NarrativeRecord(**values)


def test_phase6_contracts_preserve_received_time_and_reject_future_publication():
    with pytest.raises(ValueError, match="published_at"):
        narrative(published_at=T0 + timedelta(hours=1))
    record = chain()
    assert not record.available_as_of(T0)
    assert record.available_as_of(T0 + timedelta(minutes=1))


def test_store_dedup_snapshot_and_fingerprint(tmp_path):
    store = Phase6Store(tmp_path / "phase6.sqlite3")
    record = chain()
    assert store.save_on_chain(record)
    assert not store.save_on_chain(record)
    assert store.save_narrative(narrative())
    assert not build_snapshot(store, T0).on_chain
    snapshot = build_snapshot(store, T0 + timedelta(minutes=1))
    assert len(snapshot.on_chain) == 1 and len(snapshot.narratives) == 1
    assert snapshot.on_chain[0].fingerprint == record.fingerprint


def test_ingestion_isolates_unavailable_source_without_zero_fallback(tmp_path):
    class Good:
        source = "good"
        reliability = Phase6Reliability.STRUCTURED_PROVIDER
        def fetch(self, *, received_at):
            return AdapterResult("good", on_chain=(chain(received_at=received_at),))

    class Bad:
        source = "bad"
        reliability = Phase6Reliability.UNKNOWN
        def fetch(self, *, received_at):
            raise Phase6SourceUnavailable("HTTP 403")

    store = Phase6Store(tmp_path / "phase6.sqlite3")
    result = ingest_once(store, (Good(), Bad()), received_at=T0 + timedelta(minutes=2))
    assert result == {"sources": 2, "on_chain": 1, "narratives": 0, "unavailable": 1}
    assert next(x for x in store.health() if x.source == "bad").status is Phase6Availability.UNAVAILABLE


def test_narrative_features_are_as_of_and_do_not_use_future_records():
    records = (
        narrative(record_id="old", published_at=T0 - timedelta(hours=2), observed_at=T0 - timedelta(hours=2), received_at=T0 - timedelta(hours=1), engagement=2),
        narrative(record_id="new", published_at=T0 - timedelta(minutes=10), observed_at=T0 - timedelta(minutes=10), received_at=T0 - timedelta(minutes=5), engagement=3),
        narrative(record_id="future", published_at=T0 + timedelta(hours=1), observed_at=T0 + timedelta(hours=1), received_at=T0 + timedelta(hours=1), engagement=99),
    )
    features = build_narrative_features(records, as_of=T0, window=timedelta(hours=1))
    assert features[0].mentions == 1
    assert features[0].engagement_total == 3


def test_blockchain_adapter_parses_public_chart_payload(monkeypatch):
    payload = b'{"name":"Transactions per day","values":[{"x":1767355200,"y":123}]}'

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *_): self.close()

    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response(payload))
    result = BlockchainChartsAdapter().fetch(received_at=T0)
    assert result.on_chain[0].chain == "BITCOIN"
