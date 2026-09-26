from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from alfred_trader.derivatives.raw_archive import ParquetRawArchive
from alfred_trader.derivatives.operations import (
    AlertSeverity,
    ArchiveOperationsStore,
    BoundedEventQueue,
    CollectorCheckpoint,
    CollectorHeartbeat,
    CollectorStatus,
    DailyArchiveSummary,
    DailyDatasetSeal,
    DataGap,
    DerivativesResearchDatasetSeal,
    FeedHealth,
    FeatureProgress,
    GapReason,
    GapRecoveryStatus,
    LeaseUnavailableError,
    LocalAlert,
    OperationalMetric,
    ReconnectOutage,
    RuntimeState,
    StreamRuntimeInterval,
    coverage_pct,
    covered_seconds,
)


UTC = timezone.utc
T0 = datetime(2026, 9, 23, 12, tzinfo=UTC)


@pytest.fixture
def store(tmp_path):
    return ArchiveOperationsStore(tmp_path / "operations.sqlite3", clock=lambda: T0)


def _checkpoint(**changes):
    base = CollectorCheckpoint(
        archive_id="archive", collector_id="collector-a", updated_at=T0,
        last_successful_timestamps={"BTC:OI": T0.isoformat()},
        last_oi_observation={"BTCUSDT": T0.isoformat()},
        last_taker_observation={"BTCUSDT": T0.isoformat()},
        last_aggregate_trade_ids={"BTCUSDT": 7},
        orderbook_sequences={"BTCUSDT": 9},
        partition_state={"BTC:agg": "part-1"}, heartbeat_at=T0,
    )
    return replace(base, **changes)


def _gap(**changes):
    base = DataGap(
        gap_id="gap-1", source="BINANCE_USDTM_PUBLIC", symbol="BTCUSDT",
        stream="AGGREGATE_TRADE", start_time=T0,
        end_time=T0 + timedelta(minutes=1), reason=GapReason.NETWORK_OUTAGE,
        recoverable=True, created_at=T0,
    )
    return replace(base, **changes)


def test_checkpoint_persistence(store):
    value = _checkpoint()
    store.save_checkpoint(value)
    assert store.load_checkpoint("archive") == value


def test_restart_reads_existing_checkpoint(tmp_path):
    path = tmp_path / "ops.sqlite3"
    ArchiveOperationsStore(path).save_checkpoint(_checkpoint())
    assert ArchiveOperationsStore(path).load_checkpoint("archive").last_aggregate_trade_ids["BTCUSDT"] == 7


def test_checkpoint_updates_shutdown_reason(store):
    store.save_checkpoint(_checkpoint())
    store.save_checkpoint(_checkpoint(updated_at=T0 + timedelta(seconds=1), shutdown_reason="CTRL_C"))
    assert store.load_checkpoint("archive").shutdown_reason == "CTRL_C"


def test_duplicate_collector_is_prevented(store):
    store.acquire_lease("archive", "one", now=T0)
    with pytest.raises(LeaseUnavailableError):
        store.acquire_lease("archive", "two", now=T0 + timedelta(seconds=1))


def test_stale_lease_recovery_records_owner(store):
    store.acquire_lease("archive", "old", ttl=timedelta(seconds=2), now=T0)
    lease = store.acquire_lease("archive", "new", now=T0 + timedelta(seconds=3))
    assert lease.owner_id == "new"
    assert lease.stale_owner_recovered == "old"


def test_lease_renewal_requires_owner(store):
    store.acquire_lease("archive", "one", now=T0)
    with pytest.raises(LeaseUnavailableError):
        store.renew_lease("archive", "two", now=T0 + timedelta(seconds=1))


def test_expired_lease_cannot_be_renewed(store):
    store.acquire_lease("archive", "one", ttl=timedelta(seconds=1), now=T0)
    with pytest.raises(LeaseUnavailableError):
        store.renew_lease("archive", "one", now=T0 + timedelta(seconds=2))


def test_release_is_owner_only(store):
    store.acquire_lease("archive", "one", now=T0)
    assert not store.release_lease("archive", "two")
    assert store.release_lease("archive", "one")
    assert store.current_lease("archive") is None


def test_heartbeat_persistence(store):
    heartbeat = CollectorHeartbeat(
        "collector-a", T0, CollectorStatus.RUNNING, FeedHealth.HEALTHY,
        FeedHealth.DEGRADED, FeedHealth.HEALTHY,
        {"BTC:agg": T0.isoformat()}, 2, 10, 0, 1, 3.0, 4.0,
        {"BTCUSDT:AGGREGATE_TRADE:LIVE": FeedHealth.HEALTHY},
    )
    store.save_heartbeat(heartbeat)
    assert store.latest_heartbeat("collector-a") == heartbeat


def test_operations_migrates_legacy_heartbeat_stream_health(tmp_path):
    path = tmp_path / "legacy-operations.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute(
            """CREATE TABLE collector_heartbeats (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               collector_id TEXT NOT NULL, timestamp TEXT NOT NULL,
               status TEXT NOT NULL, rest_health TEXT NOT NULL,
               websocket_health TEXT NOT NULL, storage_health TEXT NOT NULL,
               last_events_json TEXT NOT NULL, queue_size INTEGER NOT NULL,
               queue_capacity INTEGER NOT NULL, dropped_events INTEGER NOT NULL,
               retry_count INTEGER NOT NULL, receive_latency_ms REAL,
               write_latency_ms REAL)"""
        )

    migrated = ArchiveOperationsStore(path, clock=lambda: T0)
    with migrated._connection() as connection:
        columns = {
            str(row[1])
            for row in connection.execute(
                "PRAGMA table_info(collector_heartbeats)"
            )
        }

    assert "stream_health_json" in columns


def test_gap_creation_and_query(store):
    assert store.save_gap(_gap())
    assert store.gaps(symbol="BTCUSDT", unresolved_only=True) == (_gap(),)


def test_gap_idempotence(store):
    assert store.save_gap(_gap())
    assert not store.save_gap(_gap())


def test_gap_identity_conflict_is_rejected(store):
    store.save_gap(_gap())
    with pytest.raises(ValueError, match="immutable"):
        store.save_gap(_gap(end_time=T0 + timedelta(minutes=2)))


@pytest.mark.parametrize("status", [GapRecoveryStatus.RECOVERED, GapRecoveryStatus.PARTIALLY_RECOVERED, GapRecoveryStatus.UNRECOVERABLE])
def test_gap_recovery_states(store, status):
    store.save_gap(_gap())
    resolved = store.resolve_gap("gap-1", status, resolved_at=T0 + timedelta(minutes=3))
    assert resolved.recovery_attempted
    assert resolved.recovery_status is status
    assert resolved.resolved_at == T0 + timedelta(minutes=3)


def test_source_retention_gap_reason(store):
    value = _gap(reason=GapReason.SOURCE_RETENTION_LIMIT, recoverable=False)
    store.save_gap(value)
    assert store.gaps()[0].reason is GapReason.SOURCE_RETENTION_LIMIT


def test_runtime_interval_persistence(store):
    value = StreamRuntimeInterval(
        "runtime-1", "collector-a", "BINANCE", "ETHUSDT", "FORCE_ORDER",
        RuntimeState.CONNECTED, T0, T0 + timedelta(minutes=5), {"events": 0},
    )
    assert store.record_runtime(value)
    assert not store.record_runtime(value)
    assert store.runtime_intervals(symbol="ETHUSDT", state=RuntimeState.CONNECTED) == (value,)


def test_coverage_unions_overlapping_intervals():
    intervals = [
        (T0, T0 + timedelta(minutes=6)),
        (T0 + timedelta(minutes=4), T0 + timedelta(minutes=8)),
    ]
    assert covered_seconds(intervals, start=T0, end=T0 + timedelta(minutes=10)) == 480
    assert coverage_pct(intervals, start=T0, end=T0 + timedelta(minutes=10)) == 80


def test_reconnect_outage_persistence(store):
    value = ReconnectOutage(
        "outage-1", "collector-a", "BINANCE", "SOLUSDT", "DEPTH_DIFF",
        T0, T0 + timedelta(seconds=12), 2, "socket closed",
    )
    assert store.save_outage(value)
    assert store.outages(symbol="SOLUSDT")[0].duration_seconds == 12


def test_bounded_queue_reports_drop():
    dropped = []
    queue = BoundedEventQueue(1, put_timeout_seconds=0, on_drop=dropped.append)
    assert queue.put("a")
    assert not queue.put("b")
    assert queue.dropped == 1 and dropped == ["b"]


def test_bounded_queue_drain_and_utilization():
    queue = BoundedEventQueue(2)
    queue.put(1)
    queue.put(2)
    assert queue.utilization == 1
    assert queue.drain(1) == (1,)
    assert queue.size == 1


def test_daily_summary_is_immutable(store):
    summary = DailyArchiveSummary(
        date(2026, 9, 23), "BTCUSDT", 100, 99.8, 99.9, 100, 98.7,
        2, 74, FeedHealth.HEALTHY, T0,
    )
    assert store.save_daily_summary(summary)
    assert not store.save_daily_summary(summary)
    assert store.daily_summaries()[0] == summary


def test_daily_summary_policy_versions_coexist_for_same_day_and_symbol(store):
    base = DailyArchiveSummary(
        date(2026, 9, 23), "BTCUSDT", 100, 99.8, 99.9, 100, 98.7,
        2, 74, FeedHealth.HEALTHY, T0,
    )
    version_one = replace(
        base,
        policy_version="derivatives-daily-summary-v1",
        row_counts_by_stream={"OPEN_INTEREST": 96},
    )
    version_two = replace(
        base,
        policy_version="derivatives-daily-summary-v2",
        row_counts_by_stream={"OPEN_INTEREST": 97},
    )

    assert store.save_daily_summary(version_one)
    assert store.save_daily_summary(version_two)

    summaries = store.daily_summaries(symbol="btcusdt")
    assert len(summaries) == 2
    assert {summary.policy_version for summary in summaries} == {
        "derivatives-daily-summary-v1",
        "derivatives-daily-summary-v2",
    }
    assert {
        summary.policy_version: summary.row_counts_by_stream["OPEN_INTEREST"]
        for summary in summaries
    } == {
        "derivatives-daily-summary-v1": 96,
        "derivatives-daily-summary-v2": 97,
    }


def test_daily_seal_is_deterministic(store):
    first = DailyDatasetSeal.build(
        day=date(2026, 9, 23), symbol="BTCUSDT",
        manifest_fingerprints=("b", "a"), feature_versions=("v1",), created_at=T0,
    )
    second = DailyDatasetSeal.build(
        day=date(2026, 9, 23), symbol="BTCUSDT",
        manifest_fingerprints=("a", "b"), feature_versions=("v1",), created_at=T0,
    )
    assert first.fingerprint == second.fingerprint
    assert store.save_daily_seal(first)
    assert not store.save_daily_seal(second)


def test_feature_progress_persistence(store):
    value = FeatureProgress("BTCUSDT", "derivatives-features-v1", "raw-1", T0, T0, "a" * 64)
    store.save_feature_progress(value)
    assert store.feature_progress("BTCUSDT", "derivatives-features-v1") == value


def test_stop_request_round_trip(store):
    store.request_stop("archive", requested_by="test", at=T0)
    assert store.stop_requested("archive")
    store.clear_stop_request("archive")
    assert not store.stop_requested("archive")


def test_storage_health_reports_sqlite_and_bytes(store, tmp_path):
    root = tmp_path / "raw"
    root.mkdir()
    (root / "part.bin").write_bytes(b"1234")
    health = store.storage_health(root, minimum_free_bytes=1, minimum_free_pct=0)
    assert health.sqlite_ok
    assert health.archive_bytes == 4
    assert not health.manifest_ok
    assert health.warning
    assert "MANIFEST_HEALTH_FAILED" in health.reasons


def test_storage_health_requires_valid_raw_manifest(store, tmp_path):
    root = tmp_path / "raw"
    ParquetRawArchive(root, clock=lambda: T0)

    health = store.storage_health(root, minimum_free_bytes=1, minimum_free_pct=0)

    assert health.manifest_ok
    assert "MANIFEST_HEALTH_FAILED" not in health.reasons


def test_storage_health_rejects_corrupt_raw_manifest(store, tmp_path):
    root = tmp_path / "raw"
    root.mkdir()
    (root / "manifest.sqlite3").write_bytes(b"not-a-sqlite-database")

    health = store.storage_health(root, minimum_free_bytes=1, minimum_free_pct=0)

    assert not health.manifest_ok
    assert "MANIFEST_HEALTH_FAILED" in health.reasons


def test_local_alert_is_idempotent(store):
    alert = LocalAlert("alert-1", T0, AlertSeverity.WARNING, "QUEUE_PRESSURE", "high")
    assert store.emit_alert(alert)
    assert not store.emit_alert(alert)
    assert store.alerts() == (alert,)


def test_operational_metric_is_persisted(store):
    store.save_metric(OperationalMetric("c", T0, "BTCUSDT", "AGG", 2, 2))
    with store._connection() as connection:
        assert connection.execute("SELECT count(*) FROM operational_metrics").fetchone()[0] == 1


def test_operations_connection_context_closes_handle(store, monkeypatch):
    connection = sqlite3.connect(store.path)
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(store, "_connect", lambda: connection)

    assert store.current_lease("missing") is None

    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")


def test_readiness_report_is_immutable(store):
    payload = {"ready": False, "reasons": ["duration"]}
    assert store.save_readiness_report(
        report_id="r1", policy_version="v1", evaluated_at=T0,
        fingerprint="a" * 64, payload=payload,
    )
    assert not store.save_readiness_report(
        report_id="r1", policy_version="v1", evaluated_at=T0,
        fingerprint="a" * 64, payload=payload,
    )
    with pytest.raises(ValueError, match="conflicts"):
        store.save_readiness_report(
            report_id="r1", policy_version="v1", evaluated_at=T0,
            fingerprint="b" * 64, payload=payload,
        )


def test_research_dataset_seal_persists(store):
    value = DerivativesResearchDatasetSeal(
        "research-1", "v1", T0, T0 + timedelta(days=90),
        ("BTCUSDT", "ETHUSDT", "SOLUSDT"), ("a" * 64,),
        ("derivatives-features-v1",), {"oi": 0.99}, 0, "VALID", T0,
    )
    assert store.save_research_dataset_seal(value)
    assert not store.save_research_dataset_seal(value)


def test_naive_operational_timestamp_is_rejected():
    with pytest.raises(ValueError, match="timezone"):
        CollectorCheckpoint("a", "c", datetime(2026, 1, 1))
