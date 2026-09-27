from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.phase7.adapters import (
    AdapterResult,
    DexscreenerProfilesAdapter,
    GeckoTerminalNewPoolsAdapter,
    Phase7SourceUnavailable,
)
from alfred_trader.phase7.contracts import (
    Availability,
    EvidenceState,
    PoolRecord,
    Reliability,
    RiskLevel,
    SourceHealth,
    TokenCandidate,
    TokenRiskRecord,
)
from alfred_trader.phase7.ingestion import ingest_once
from alfred_trader.phase7.snapshots import build_discovery_snapshot, build_scam_risk_snapshot
from alfred_trader.phase7.store import Phase7Store

UTC = timezone.utc
T0 = datetime(2026, 9, 27, 12, tzinfo=UTC)


def pool(**changes):
    values = dict(
        pool_id="eth:0xpool", source="test", provenance_url="https://example.test/pool",
        reliability=Reliability.STRUCTURED_PROVIDER, chain="ETH",
        pool_address="0xpool", dex="testdex", base_token_address="0xtoken",
        quote_token_address="0xquote", created_at=T0 - timedelta(hours=2),
        observed_at=T0, received_at=T0 + timedelta(minutes=1), liquidity_usd=10000,
        volume_24h_usd=200000, buy_count=10, sell_count=5, raw_payload={"id": "pool"},
    )
    values.update(changes)
    return PoolRecord(**values)


def candidate(**changes):
    values = dict(
        candidate_id="ETH:0xtoken", source="test", provenance_url="https://example.test/token",
        reliability=Reliability.STRUCTURED_PROVIDER, chain="ETH", token_address="0xtoken",
        symbol="TEST", name="Test", discovered_at=T0, received_at=T0,
        raw_payload={"address": "0xtoken"},
    )
    values.update(changes)
    return TokenCandidate(**values)


def risk(**changes):
    values = dict(
        risk_id="risk:ETH:0xtoken:2026-09-27", source="test",
        provenance_url="https://example.test/pool", reliability=Reliability.STRUCTURED_PROVIDER,
        chain="ETH", token_address="0xtoken", observed_at=T0, received_at=T0,
        risk_level=RiskLevel.UNKNOWN, risk_score=None,
        liquidity_depth=EvidenceState.UNKNOWN, holder_concentration=EvidenceState.UNKNOWN,
        lp_lock_or_burn=EvidenceState.UNKNOWN, admin_permissions=EvidenceState.UNKNOWN,
        honeypot_indicators=EvidenceState.UNKNOWN, deployer_risk=EvidenceState.UNKNOWN,
        reasons=("security evidence unavailable",), raw_payload={"risk": "unknown"},
    )
    values.update(changes)
    return TokenRiskRecord(**values)


def test_phase7_rejects_future_observations_and_never_calls_unknown_safe():
    with pytest.raises(ValueError, match="after received"):
        candidate(discovered_at=T0 + timedelta(minutes=1), received_at=T0)
    record = risk()
    assert record.risk_level is RiskLevel.UNKNOWN
    assert record.holder_concentration is EvidenceState.UNKNOWN
    assert record.available_as_of(T0)


def test_store_deduplicates_and_snapshots_received_as_of(tmp_path):
    store = Phase7Store(tmp_path / "phase7.sqlite3")
    assert store.save_candidate(candidate(received_at=T0 + timedelta(minutes=1)))
    assert not store.save_candidate(candidate(received_at=T0 + timedelta(minutes=1)))
    assert store.save_pool(pool())
    assert not store.save_pool(pool())
    assert store.save_risk(risk())
    assert not build_discovery_snapshot(store, T0).candidates
    discovery = build_discovery_snapshot(store, T0 + timedelta(minutes=1))
    assert len(discovery.candidates) == 1 and len(discovery.pools) == 1
    assert len(build_scam_risk_snapshot(store, T0).risks) == 1
    assert discovery.pools[0].fingerprint == pool().fingerprint


def test_ingestion_isolates_unavailable_and_preserves_unknown(tmp_path):
    class Good:
        source = "good"
        reliability = Reliability.STRUCTURED_PROVIDER

        def fetch(self, *, received_at):
            return AdapterResult("good", candidates=(candidate(received_at=received_at),), risks=(risk(received_at=received_at),))

    class Bad:
        source = "bad"
        reliability = Reliability.UNKNOWN

        def fetch(self, *, received_at):
            raise Phase7SourceUnavailable("HTTP 403")

    store = Phase7Store(tmp_path / "phase7.sqlite3")
    result = ingest_once(store, (Good(), Bad()), received_at=T0)
    assert result == {"sources": 2, "candidates": 1, "pools": 0, "risks": 1, "unavailable": 1}
    bad = next(item for item in store.health() if item.source == "bad")
    assert bad.status is Availability.UNAVAILABLE


def test_geckoterminal_adapter_parses_new_pool(monkeypatch):
    payload = {"data": [{
        "id": "eth_0xpool",
        "attributes": {
            "pool_created_at": "2026-09-27T10:00:00Z", "dex_name": "Test DEX",
            "reserve_in_usd": "12000", "base_token_price_usd": "0.12",
            "fdv_usd": "100000", "volume_usd": {"h24": "40000"},
            "transactions": {"h24": {"buys": 9, "sells": 4}},
        },
        "relationships": {
            "base_token": {"data": {"id": "eth_0xtoken"}},
            "quote_token": {"data": {"id": "eth_0xquote"}},
        },
    }]}

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *_): self.close()

    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response(json.dumps(payload).encode()))
    result = GeckoTerminalNewPoolsAdapter(networks=("eth",)).fetch(received_at=T0)
    assert result.pools[0].base_token_address == "0xtoken"
    assert result.pools[0].liquidity_usd == 12000
    assert result.risks[0].risk_level is RiskLevel.ELEVATED
    assert result.risks[0].holder_concentration is EvidenceState.UNKNOWN


def test_dexscreener_profile_adapter_is_activity_discovery_only(monkeypatch):
    payload = [{"chainId": "solana", "tokenAddress": "Token1", "url": "https://example.test/token"}]

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *_): self.close()

    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response(json.dumps(payload).encode()))
    result = DexscreenerProfilesAdapter().fetch(received_at=T0)
    assert result.candidates[0].chain == "SOLANA"
    assert result.candidates[0].source == "Dexscreener token profiles"
