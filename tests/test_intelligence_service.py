"""Offline v0.11 recovery checks; no public URLs are fetched."""

from __future__ import annotations

import json
import signal
import sqlite3
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from alfred_trader.intelligence_health import audit
from alfred_trader.intelligence_service import (
    FreshnessPolicy, IntelligenceConfig, IntelligenceSupervisor,
    _digest, freshness, main,
)
from alfred_trader.news.adapters import AdapterResult as NewsResult
from alfred_trader.news.contracts import EventCategory, EventRecord, SourceReliability
from alfred_trader.news.contracts import MacroCategory, MacroRecord
from alfred_trader.news.store import NewsMacroStore
from alfred_trader.phase6.adapters import AdapterResult as ChainResult
from alfred_trader.phase6.contracts import OnChainRecord, Phase6Reliability
from alfred_trader.phase6.store import Phase6Store
from alfred_trader.phase7.adapters import AdapterResult as TokenResult
from alfred_trader.phase7.contracts import PoolRecord, Reliability
from alfred_trader.phase7.store import Phase7Store
from alfred_trader.phase8.inputs import build_unified_snapshot
from alfred_trader.phase8.store import Phase8Store

T = datetime(2026, 10, 5, 12, tzinfo=timezone.utc)


def config(base: Path, *, seconds: int = 10) -> IntelligenceConfig:
    policy = FreshnessPolicy(seconds, 3600, 120)
    return IntelligenceConfig(
        news_path=base / "news_macro.sqlite3", phase6_path=base / "phase6_intelligence.sqlite3",
        phase7_path=base / "phase7_token_risk.sqlite3", phase8_path=base / "phase8_unified_intelligence.sqlite3",
        historical_path=base / "historical.sqlite3", derivatives_path=base / "features.sqlite3",
        health_path=base / "intelligence_service.sqlite3", symbols=("BTCUSDT",),
        policies={name: policy for name in ("phase5", "phase6", "phase7", "phase8")}, source_policies={},
    )


def event(t: datetime) -> EventRecord:
    return EventRecord(event_id="official", title="Public notice", summary="notice",
        category=EventCategory.MARKET_EVENT, source="official", provenance_url="https://example.test/notice",
        source_reliability=SourceReliability.OFFICIAL, published_at=t, received_at=t,
        raw_payload={"id": "official"})


def chain(t: datetime) -> OnChainRecord:
    return OnChainRecord(record_id=f"fee:{t.isoformat()}", source="mempool.space",
        provenance_url="https://example.test/fee", reliability=Phase6Reliability.STRUCTURED_PROVIDER,
        chain="BITCOIN", entity="BTC", metric="recommended_fastest_fee", observed_at=t, received_at=t,
        value=10, unit="sat_vbyte", raw_payload={"fastestFee": 10})


def pool(t: datetime) -> PoolRecord:
    return PoolRecord(pool_id="eth:0xpool", source="GeckoTerminal", provenance_url="https://example.test/pool",
        reliability=Reliability.STRUCTURED_PROVIDER, chain="ETH", pool_address="0xpool", dex="test",
        base_token_address="0xtoken", quote_token_address="0xquote", created_at=t - timedelta(minutes=10),
        observed_at=t, received_at=t, liquidity_usd=123, raw_payload={"pool": "test"})


class Adapter:
    def __init__(self, source, reliability, result, failures=0):
        self.source, self.reliability, self.result, self.failures = source, reliability, result, failures
        self.calls = 0

    def fetch(self, *, received_at=None):
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionError("offline")
        return self.result(received_at)


def adapters(*, failure=0, empty=False):
    news = Adapter("official", SourceReliability.OFFICIAL,
        lambda t: NewsResult("official", events=() if empty else (event(t),)), failures=failure)
    onchain = Adapter("mempool.space", Phase6Reliability.STRUCTURED_PROVIDER,
        lambda t: ChainResult("mempool.space", on_chain=(chain(t),)))
    tokens = Adapter("GeckoTerminal", Reliability.STRUCTURED_PROVIDER,
        lambda t: TokenResult("GeckoTerminal", pools=(pool(t),)))
    return {"phase5": (news,), "phase6": (onchain,), "phase7": (tokens,)}


def test_four_phases_recover_without_inventing_unknown_fields(tmp_path):
    cfg = config(tmp_path)
    service = IntelligenceSupervisor(cfg, adapters=adapters())
    service.run_cycle(T)
    snapshot = build_unified_snapshot(T, historical_path=cfg.historical_path,
        derivatives_path=cfg.derivatives_path, news_path=cfg.news_path,
        phase6_path=cfg.phase6_path, phase7_path=cfg.phase7_path)
    assert snapshot.news_events.values["recent_event_count"] == 1
    assert snapshot.on_chain.values["fee_congestion"] == 10
    assert snapshot.token_discovery.values["pool_count"] == 1
    assert snapshot.market.availability.value == "UNAVAILABLE"
    assert "exchange/whale flows" in snapshot.on_chain.unknowns
    assert "token safety" in snapshot.token_discovery.unknowns
    assert Phase8Store(cfg.phase8_path).snapshot_count() == 1
    service.run_cycle(T)  # same point, same payload, no new evidence
    assert Phase8Store(cfg.phase8_path).snapshot_count() == 1
    assert len(NewsMacroStore(cfg.news_path).events_as_of(T)) == 1
    assert len(Phase6Store(cfg.phase6_path).on_chain_as_of(T)) == 1
    assert len(Phase7Store(cfg.phase7_path).pools_as_of(T)) == 1
    assert service.health.get("phase5", "official").freshness_state == "HEALTHY"
    assert service.health.get("phase8", "BTCUSDT").freshness_state == "DEGRADED"
    assert Phase6Store(cfg.phase6_path).health()[0].source == "mempool.space"
    assert Phase7Store(cfg.phase7_path).health()[0].source == "GeckoTerminal"


def test_restart_dedup_and_writes_only_production_store(tmp_path):
    cfg = config(tmp_path)
    other = tmp_path / "phase7_runtime_validation.sqlite3"
    Phase7Store(other).save_pool(pool(T - timedelta(days=2)))
    source = adapters()
    IntelligenceSupervisor(cfg, adapters=source).run_cycle(T)
    again = IntelligenceSupervisor(cfg, adapters=source)
    again.run_cycle(T + timedelta(seconds=10))
    assert len(Phase7Store(cfg.phase7_path).pools_as_of(T + timedelta(seconds=10))) == 2
    snapshot = build_unified_snapshot(T + timedelta(seconds=10), historical_path=cfg.historical_path,
        derivatives_path=cfg.derivatives_path, news_path=cfg.news_path,
        phase6_path=cfg.phase6_path, phase7_path=cfg.phase7_path)
    assert snapshot.token_discovery.values["pool_count"] == 1
    assert len(Phase7Store(other).pools_as_of(T)) == 1
    assert Phase8Store(cfg.phase8_path).snapshot_count() >= 1
    assert again.health.get("phase7", "GeckoTerminal").row_count == 2


def test_routing_never_implicitly_reads_validation_store(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    Phase7Store(Path("data/phase7_runtime_validation.sqlite3")).save_pool(pool(T))
    snapshot = build_unified_snapshot(T, historical_path="nonexistent", derivatives_path="nonexistent",
        news_path="data/news_macro.sqlite3", phase6_path="data/phase6_intelligence.sqlite3")
    assert snapshot.token_discovery.availability.value == "UNAVAILABLE"
    assert snapshot.token_discovery.values["pool_count"] is None
    assert build_unified_snapshot(T, historical_path="nonexistent", derivatives_path="nonexistent",
        news_path="data/news_macro.sqlite3", phase6_path="data/phase6_intelligence.sqlite3",
        phase7_path="data/phase7_runtime_validation.sqlite3").token_discovery.values["pool_count"] == 1


def test_retry_is_bounded_and_one_failure_does_not_block_other_phases(tmp_path):
    cfg = config(tmp_path)
    sources = adapters(failure=2)
    svc = IntelligenceSupervisor(cfg, adapters=sources)
    svc.run_cycle(T)
    state = svc.health.get("phase5", "official")
    assert state.failure_count == 1 and state.next_attempt_at == T + timedelta(seconds=20)
    assert svc.health.get("phase6", "mempool.space").freshness_state == "HEALTHY"
    svc.run_cycle(T + timedelta(seconds=10))
    assert sources["phase5"][0].calls == 1
    svc.run_cycle(T + timedelta(seconds=20))
    assert svc.health.get("phase5", "official").failure_count == 2
    svc.run_cycle(T + timedelta(seconds=60))
    state = svc.health.get("phase5", "official")
    assert state.failure_count == 0 and state.freshness_state == "HEALTHY"


def test_stale_transitions_and_legitimate_empty_not_zero(tmp_path):
    cfg = config(tmp_path)
    svc = IntelligenceSupervisor(cfg, adapters=adapters(empty=True))
    svc.run_cycle(T)
    assert svc.health.get("phase5", "official").freshness_state == "UNAVAILABLE"
    assert svc.health.get("phase5", "official").failure_count == 0
    assert svc.health.get("phase5", "official").last_success_at == T
    assert NewsMacroStore(cfg.news_path).events_as_of(T) == ()
    assert build_unified_snapshot(T, historical_path=cfg.historical_path, derivatives_path=cfg.derivatives_path,
        news_path=cfg.news_path, phase6_path=cfg.phase6_path, phase7_path=cfg.phase7_path).news_events.values["recent_event_count"] is None
    sources = adapters()
    svc = IntelligenceSupervisor(cfg, adapters=sources)
    svc.run_cycle(T + timedelta(seconds=10))
    assert svc.health.get("phase5", "official").freshness_state == "HEALTHY"
    assert freshness(svc.health.get("phase5", "official"), T + timedelta(hours=2), cfg.policy("phase5", "official")) == "STALE"


def test_empty_blockchain_chart_is_degraded_not_a_transport_failure(monkeypatch):
    from alfred_trader.phase6.adapters import BlockchainChartsAdapter
    monkeypatch.setattr("alfred_trader.phase6.adapters._json", lambda *_args, **_kwargs: {"values": []})
    result = BlockchainChartsAdapter().fetch(received_at=T)
    assert result.on_chain == ()
    assert result.health.status.value == "DEGRADED"
    assert result.health.coverage_end is None


def test_empty_new_pools_is_degraded_not_a_transport_failure(monkeypatch):
    from alfred_trader.phase7.adapters import GeckoTerminalNewPoolsAdapter
    monkeypatch.setattr("alfred_trader.phase7.adapters._json", lambda *_args, **_kwargs: {"data": []})
    result = GeckoTerminalNewPoolsAdapter(networks=("eth",)).fetch(received_at=T)
    assert result.pools == () and result.candidates == ()
    assert result.health.status.value == "DEGRADED"


def test_unavailable_capability_remains_unavailable_with_old_rows(tmp_path):
    cfg = config(tmp_path)
    NewsMacroStore(cfg.news_path).save_event(event(T))
    from alfred_trader.news.contracts import AvailabilityStatus, SourceHealth
    source = Adapter("official", SourceReliability.OFFICIAL,
        lambda t: NewsResult("official", health=SourceHealth("official", SourceReliability.OFFICIAL,
            AvailabilityStatus.UNAVAILABLE, t, error="not integrated")))
    svc = IntelligenceSupervisor(cfg, adapters={"phase5": (source,), "phase6": (), "phase7": ()})
    svc.run_cycle(T)
    state = svc.health.get("phase5", "official")
    assert state.freshness_state == "UNAVAILABLE" and state.last_success_at is None


def test_unavailable_with_rows_fails_closed_before_any_insert(tmp_path):
    from alfred_trader.news.contracts import AvailabilityStatus, SourceHealth
    cfg = config(tmp_path)
    source = Adapter("official", SourceReliability.OFFICIAL,
        lambda t: NewsResult("official", events=(event(t),),
            health=SourceHealth("official", SourceReliability.OFFICIAL,
                AvailabilityStatus.UNAVAILABLE, t, error="provider unavailable")))
    svc = IntelligenceSupervisor(cfg, adapters={"phase5": (source,), "phase6": (), "phase7": ()})
    svc.run_cycle(T)
    assert NewsMacroStore(cfg.news_path).events_as_of(T) == ()
    state = svc.health.get("phase5", "official")
    assert state.freshness_state == "UNAVAILABLE"
    assert state.failure_count == 1 and "rejected" in state.last_error


def test_future_records_fail_closed_without_inserting_any(tmp_path):
    cfg = config(tmp_path)
    future = Adapter("official", SourceReliability.OFFICIAL,
        lambda t: NewsResult("official", events=(event(t), event(t + timedelta(minutes=1)))))
    svc = IntelligenceSupervisor(cfg, adapters={"phase5": (future,), "phase6": (), "phase7": ()})
    svc.run_cycle(T)
    assert NewsMacroStore(cfg.news_path).events_as_of(T) == ()
    assert svc.health.get("phase5", "official").failure_count == 1


def test_live_network_completion_clock_not_backdated(tmp_path):
    cfg = config(tmp_path)
    now = [T]
    def slow_fetch(start):
        now[0] += timedelta(seconds=30)
        return NewsResult("official", events=(event(start),))
    source = Adapter("official", SourceReliability.OFFICIAL, slow_fetch)
    svc = IntelligenceSupervisor(cfg, adapters={"phase5": (source,), "phase6": (), "phase7": ()},
        clock=lambda: now[0])
    svc.run_cycle()
    assert not NewsMacroStore(cfg.news_path).events_as_of(T)
    record, = NewsMacroStore(cfg.news_path).events_as_of(T + timedelta(seconds=30))
    assert record.published_at == record.received_at == T + timedelta(seconds=30)
    state = svc.health.get("phase5", "official")
    assert state.last_attempt_at == T and state.last_success_at == T + timedelta(seconds=30)
    assert state.next_attempt_at == T + timedelta(seconds=40)


def test_health_is_read_only_and_recomputes_stale(tmp_path):
    cfg = config(tmp_path)
    svc = IntelligenceSupervisor(cfg, adapters=adapters())
    svc.run_cycle(T)
    before = {p.name: p.stat().st_mtime_ns for p in tmp_path.iterdir()}
    report = audit(tmp_path, as_of=T + timedelta(hours=2), config=cfg)
    assert json.loads(json.dumps(report))["components"]["phase8"]["sources"][0]["regime_started_at"] == T.isoformat()
    assert report["components"]["phase5"]["sources"][0]["freshness_state"] == "STALE"
    assert report["components"]["phase5"]["tables"]["events"]["count"] == 1
    assert report["components"]["phase8"]["latest_snapshot_at"] == T.isoformat()
    assert before == {p.name: p.stat().st_mtime_ns for p in tmp_path.iterdir()}
    missing = tmp_path / "missing"
    assert audit(missing)["components"]["phase7"]["freshness_state"] == "UNAVAILABLE"
    assert not missing.exists()


def test_successful_refetch_of_old_news_does_not_refresh_observation(tmp_path):
    cfg = config(tmp_path)
    source = Adapter("official", SourceReliability.OFFICIAL,
        lambda t: NewsResult("official", events=(replace(event(T), received_at=t),)))
    svc = IntelligenceSupervisor(cfg, adapters={"phase5": (source,), "phase6": (), "phase7": ()})
    svc.run_cycle(T)
    svc.run_cycle(T + timedelta(hours=2))
    state = svc.health.get("phase5", "official")
    assert state.last_success_at == T + timedelta(hours=2)
    assert state.last_observation_at == T
    assert state.freshness_state == "STALE"
    assert len(NewsMacroStore(cfg.news_path).events_as_of(T + timedelta(hours=2))) == 1


def test_fresh_phase8_inputs_exclude_old_and_future_rows(tmp_path):
    cfg = config(tmp_path)
    Phase6Store(cfg.phase6_path).save_on_chain(chain(T - timedelta(days=2)))
    Phase7Store(cfg.phase7_path).save_pool(pool(T - timedelta(days=2)))
    NewsMacroStore(cfg.news_path).save_event(event(T - timedelta(days=2)))
    Phase7Store(cfg.phase7_path).save_pool(pool(T + timedelta(hours=2)))
    snapshot = build_unified_snapshot(T, historical_path=cfg.historical_path, derivatives_path=cfg.derivatives_path,
        news_path=cfg.news_path, phase6_path=cfg.phase6_path, phase7_path=cfg.phase7_path)
    assert snapshot.news_events.availability.value == "STALE"
    assert snapshot.news_events.values["recent_event_count"] is None
    assert snapshot.on_chain.availability.value == "STALE"
    assert snapshot.on_chain.values["fee_congestion"] is None
    assert snapshot.token_discovery.availability.value == "STALE"
    assert snapshot.token_discovery.values["pool_count"] is None


def test_future_macro_actual_is_hidden_but_published_schedule_is_known(tmp_path):
    cfg = config(tmp_path)
    NewsMacroStore(cfg.news_path).save_macro(MacroRecord(
        record_id="calendar", category=MacroCategory.CPI, source="calendar", provenance_url="https://example.test/calendar",
        source_reliability=SourceReliability.OFFICIAL, scheduled_at=T + timedelta(hours=1),
        published_at=T, received_at=T, effective_at=T + timedelta(hours=1),
        value=3.1, raw_payload={"id": "calendar"}))
    snapshot = build_unified_snapshot(T, historical_path=cfg.historical_path, derivatives_path=cfg.derivatives_path,
        news_path=cfg.news_path, phase6_path=cfg.phase6_path, phase7_path=cfg.phase7_path)
    assert snapshot.macro.availability.value == "AVAILABLE"
    assert snapshot.macro.values["event_window"] is True
    assert "CPI" not in snapshot.macro.values
    assert snapshot.regime.event_macro_risk.value == "EVENT_WINDOW"


def test_recent_equity_quote_does_not_prove_no_macro_event(tmp_path):
    cfg = config(tmp_path)
    NewsMacroStore(cfg.news_path).save_macro(MacroRecord(
        record_id="equity", category=MacroCategory.SP500, source="FRED SP500",
        provenance_url="https://example.test/stock", source_reliability=SourceReliability.OFFICIAL,
        scheduled_at=None, published_at=None, received_at=T, effective_at=T,
        value=5000, raw_payload={"id": "equity"}))
    snapshot = build_unified_snapshot(T, historical_path=cfg.historical_path, derivatives_path=cfg.derivatives_path,
        news_path=cfg.news_path, phase6_path=cfg.phase6_path, phase7_path=cfg.phase7_path)
    assert snapshot.macro.availability.value == "AVAILABLE"
    assert snapshot.macro.values["event_window"] is None
    assert snapshot.regime.event_macro_risk.value == "UNKNOWN"


def test_macro_does_not_mix_fresh_equity_with_stale_other_series(tmp_path):
    cfg = config(tmp_path)
    store = NewsMacroStore(cfg.news_path)
    for category, when, value in ((MacroCategory.VIX, T - timedelta(days=10), 45),
                                  (MacroCategory.SP500, T, 5000)):
        store.save_macro(MacroRecord(record_id=category.value, category=category, source="FRED",
            provenance_url="https://example.test/series", source_reliability=SourceReliability.OFFICIAL,
            scheduled_at=None, published_at=None, received_at=when, effective_at=when,
            value=value, raw_payload={"category": category.value}))
    snapshot = build_unified_snapshot(T, historical_path=cfg.historical_path, derivatives_path=cfg.derivatives_path,
        news_path=cfg.news_path, phase6_path=cfg.phase6_path, phase7_path=cfg.phase7_path)
    assert snapshot.macro.availability.value == "AVAILABLE"
    assert snapshot.macro.values["SP500"] == 5000
    assert "VIX" not in snapshot.macro.values


def test_macro_revision_available_only_after_its_receipt(tmp_path):
    cfg = config(tmp_path)
    store = NewsMacroStore(cfg.news_path)
    for when, value in ((T, 5000), (T + timedelta(minutes=2), 5010)):
        store.save_macro(MacroRecord(record_id="index", category=MacroCategory.SP500,
            source="FRED SP500", provenance_url="https://example.test/index",
            source_reliability=SourceReliability.OFFICIAL, scheduled_at=None, published_at=None,
            received_at=when, effective_at=T, value=value, raw_payload={"value": value}))
    kwargs = dict(historical_path=cfg.historical_path, derivatives_path=cfg.derivatives_path,
                  news_path=cfg.news_path, phase6_path=cfg.phase6_path, phase7_path=cfg.phase7_path)
    assert build_unified_snapshot(T, **kwargs).macro.values["SP500"] == 5000
    assert build_unified_snapshot(T + timedelta(minutes=2), **kwargs).macro.values["SP500"] == 5010


def test_phase8_reads_a_bounded_receipt_window(tmp_path):
    from alfred_trader.phase8.inputs import _recent_as_of
    from alfred_trader.news.serialization import event_from_payload
    cfg = config(tmp_path)
    store = NewsMacroStore(cfg.news_path)
    for day in range(60):
        when = T - timedelta(days=100 - day)
        store.save_event(replace(event(when), fingerprint=f"old-{day}"))
    assert len(_recent_as_of(store, "events", T, timedelta(days=1), event_from_payload)) == 1
    store.save_event(event(T))
    assert len(_recent_as_of(store, "events", T, timedelta(days=1), event_from_payload)) == 1


def test_intraday_pool_change_preserves_lineage_and_snapshot_counts(tmp_path):
    from alfred_trader.phase7.adapters import _risk_for_pool
    cfg = config(tmp_path)
    def inputs(raw, liquidity):
        def result(t):
            observed = replace(pool(t), raw_payload={"reserve": raw}, liquidity_usd=liquidity)
            return TokenResult("GeckoTerminal", pools=(observed,),
                risks=(_risk_for_pool(observed, received=t),))
        return {"phase5": (), "phase6": (),
                "phase7": (Adapter("GeckoTerminal", Reliability.STRUCTURED_PROVIDER, result),)}
    IntelligenceSupervisor(cfg, adapters=inputs("first", 100)).run_cycle(T)
    changed = IntelligenceSupervisor(replace(cfg, health_path=tmp_path / "changed.sqlite3"),
        adapters=inputs("second", 90000))
    changed.run_cycle(T + timedelta(seconds=2))  # same bucket, material change
    original = IntelligenceSupervisor(replace(cfg, health_path=tmp_path / "same.sqlite3"),
        adapters=inputs("second", 90000))
    original.run_cycle(T + timedelta(seconds=3))  # duplicate material observation
    store = Phase7Store(cfg.phase7_path)
    pools = store.pools_as_of(T + timedelta(seconds=3))
    risks = store.risks_as_of(T + timedelta(seconds=3))
    assert len(pools) == len(risks) == 2
    assert {item.liquidity_usd for item in pools} == {100, 90000}
    assert {item.evidence["pool_fingerprint"] for item in risks} == {item.fingerprint for item in pools}
    assert Phase8Store(cfg.phase8_path).snapshot_count() == 2
    snapshot = build_unified_snapshot(T + timedelta(seconds=3), historical_path=cfg.historical_path,
        derivatives_path=cfg.derivatives_path, news_path=cfg.news_path,
        phase6_path=cfg.phase6_path, phase7_path=cfg.phase7_path)
    assert snapshot.token_discovery.values["pool_count"] == 1
    assert snapshot.token_discovery.values["risk_count"] == 1


def test_onchain_uses_latest_fee_sample_not_maximum_of_older_samples(tmp_path):
    cfg = config(tmp_path)
    store = Phase6Store(cfg.phase6_path)
    store.save_on_chain(replace(chain(T - timedelta(minutes=30)), value=100, fingerprint="first-fee"))
    store.save_on_chain(replace(chain(T), value=10, fingerprint="second-fee"))
    snapshot = build_unified_snapshot(T, historical_path=cfg.historical_path, derivatives_path=cfg.derivatives_path,
        news_path=cfg.news_path, phase6_path=cfg.phase6_path, phase7_path=cfg.phase7_path)
    assert snapshot.on_chain.values["fee_congestion"] == 10


def test_versioned_phase6_live_samples_are_idempotent_but_reobserved(tmp_path):
    cfg = config(tmp_path)
    svc = IntelligenceSupervisor(cfg, adapters=adapters())
    svc.run_cycle(T)
    # An independent restart 5s later gets a different provider record_id but
    # must not create a second copy of the same public value in this bucket.
    other = IntelligenceSupervisor(replace(cfg, health_path=tmp_path / "health2.sqlite3"), adapters=adapters())
    other.run_cycle(T + timedelta(seconds=5))
    assert len(Phase6Store(cfg.phase6_path).on_chain_as_of(T + timedelta(seconds=5))) == 1
    svc.run_cycle(T + timedelta(seconds=10))
    assert len(Phase6Store(cfg.phase6_path).on_chain_as_of(T + timedelta(seconds=10))) == 2
    svc.run_cycle(T + timedelta(seconds=10))
    assert len(Phase6Store(cfg.phase6_path).on_chain_as_of(T + timedelta(seconds=10))) == 2
    assert svc.health.get("phase6", "mempool.space").freshness_state == "HEALTHY"


def test_fingerprint_stable_without_new_evidence_but_changes_for_new_evidence(tmp_path):
    cfg = config(tmp_path)
    service = IntelligenceSupervisor(cfg, adapters={"phase5": (), "phase6": (), "phase7": ()})
    service.run_cycle(T)
    service.run_cycle(T + timedelta(seconds=10))
    store = Phase8Store(cfg.phase8_path)
    assert store.snapshot_count() == 1
    NewsMacroStore(cfg.news_path).save_event(event(T + timedelta(seconds=20)))
    service.run_cycle(T + timedelta(seconds=20))
    assert store.snapshot_count() == 2
    with sqlite3.connect(cfg.phase8_path) as db:
        records = [json.loads(row[0]) for row in db.execute("SELECT payload_json FROM unified_snapshots ORDER BY as_of")]
    assert _digest(records[1]) != _digest(records[0])
    assert len({record["fingerprint"] for record in records}) == 2


def test_phase8_regime_transition_can_be_reached_after_hysteresis(tmp_path):
    from alfred_trader.phase8.contracts import Availability, ComponentSnapshot, UnifiedIntelligenceSnapshot
    from alfred_trader.phase8.regime import classify_regime

    def build(point, *, symbol, previous, **_):
        direction = "TREND_UP" if point in (T, T + timedelta(minutes=130)) else "TREND_DOWN"
        def component(domain, values, available=True):
            return ComponentSnapshot(domain, point, Availability.AVAILABLE if available else Availability.UNAVAILABLE,
                0 if available else None, point if available else None, point if available else None,
                ("public:test",) if available else (), values)
        market = component("market", {"symbol": symbol, "trend_state": direction, "realized_volatility": 0.02})
        derivatives = component("derivatives", {"spread_bps": 4})
        news = component("news_events", {}, False)
        macro = component("macro", {}, False)
        chain = component("on_chain", {}, False)
        narrative = component("narrative", {}, False)
        token = component("token_discovery", {}, False)
        regime = classify_regime(market, derivatives, news, macro, previous=previous, as_of=point)
        return UnifiedIntelligenceSnapshot(point, market, derivatives, news, macro, chain, narrative,
            token, regime, (), (), {})

    cfg = config(tmp_path)
    svc = IntelligenceSupervisor(cfg, adapters={"phase5": (), "phase6": (), "phase7": ()}, build_snapshot=build)
    svc.run_cycle(T)
    svc.run_cycle(T + timedelta(minutes=5))
    svc.run_cycle(T + timedelta(minutes=65))
    svc.run_cycle(T + timedelta(minutes=130))
    store = Phase8Store(cfg.phase8_path)
    assert store.snapshot_count() == 4
    transitions = store.transitions()
    assert len(transitions) == 2
    assert transitions[0].previous_regime == "TRENDING_RISK_ON"
    assert transitions[0].new_regime == "TRENDING_RISK_OFF"
    with sqlite3.connect(cfg.phase8_path) as db:
        latest = json.loads(db.execute("SELECT payload_json FROM unified_snapshots ORDER BY as_of DESC LIMIT 1").fetchone()[0])
        indexes = [row[1] for row in db.execute("PRAGMA index_list('unified_snapshots')")]
    assert len(latest["regime"]["transition_history"]) <= 2
    assert "intelligence_v011_symbol_as_of_idx" in indexes


def test_graceful_stop_and_no_busy_loop(tmp_path):
    cfg = config(tmp_path, seconds=1)
    sources = adapters()
    svc = IntelligenceSupervisor(cfg, adapters=sources)
    thread = threading.Thread(target=svc.run_forever, daemon=True)
    thread.start()
    assert svc.stop_event.wait(0.02) is False
    svc.stop()  # SIGTERM/SIGINT handler uses precisely this method.
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert sources["phase5"][0].calls <= 1


def test_signal_handlers_are_installed_and_stop_supervisor(monkeypatch, tmp_path):
    from alfred_trader import intelligence_service
    callbacks = {}
    monkeypatch.setattr(signal, "signal", lambda number, callback: callbacks.setdefault(number, callback))
    monkeypatch.setattr("sys.argv", ["intelligence_service", "--data-dir", str(tmp_path)])
    def run_forever(self):
        assert signal.SIGTERM in callbacks and signal.SIGINT in callbacks
        callbacks[signal.SIGTERM](signal.SIGTERM, None)
        assert self.stop_event.is_set()
    monkeypatch.setattr(intelligence_service.IntelligenceSupervisor, "run_forever", run_forever)
    assert main() == 0


def test_protected_constitution_and_frozen_evidence_untouched():
    import subprocess
    changed = subprocess.check_output(["git", "diff", "--name-only"], text=True).splitlines()
    # Phase 9 accounting and explicit Phase 10 store injection are in scope;
    # the Risk Engine, frozen Phase 10 evidence contract and execution are not.
    assert not any(name.startswith(("alfred_trader/risk.py",
        "alfred_trader/phase10/contracts.py", "alfred_trader/phase10/research.py",
        "docs/PHASE_10_SHADOW_EVIDENCE.md", "artifacts/phase10/",
        "alfred_trader/execution/")) for name in changed)
