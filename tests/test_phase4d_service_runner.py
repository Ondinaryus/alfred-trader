from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from alfred_trader.derivatives.archive import DerivativesArchiveStore
from alfred_trader.derivatives.operations import (
    ArchiveOperationsStore,
    CollectorCheckpoint,
    CollectorHeartbeat,
    DailyOperationsSummary,
    CollectorStatus,
    FeedHealth,
    GapReason,
    ServiceState,
    ServiceStatus,
)
from alfred_trader.derivatives.raw_archive import ParquetRawArchive
from alfred_trader.derivatives.service import (
    ArchiveServiceConfig,
    ContinuousDerivativesArchiveService,
    CycleCollectionResult,
    ServiceRunResult,
)
from alfred_trader.derivatives.service_runner import (
    DiskGuardResult,
    RestartPolicy,
    SelfTestCheck,
    ServiceRunnerConfig,
    ServiceSupervisor,
    configure_rotating_operational_logger,
    main,
    ProcessIdentity,
    render_status_text,
    run_self_test,
    status_snapshot,
)


UTC = timezone.utc
T0 = datetime(2026, 9, 26, 12, tzinfo=UTC)


def _config(tmp_path, **changes):
    values = dict(
        raw_root=tmp_path / "raw",
        operations_db=tmp_path / "operations.sqlite3",
        intelligence_db=tmp_path / "intelligence.sqlite3",
        derivatives_db=tmp_path / "derivatives.sqlite3",
        log_path=tmp_path / "logs" / "service.jsonl",
        warning_free_disk_gb=0,
        minimum_free_disk_gb=0,
        supervisor_poll_seconds=0.001,
        disk_check_interval_seconds=3600,
        restart_policy=RestartPolicy(
            max_restarts_per_window=2,
            restart_window_minutes=30,
            initial_restart_delay_seconds=1,
            maximum_restart_delay_seconds=8,
            stable_runtime_reset_seconds=900,
        ),
    )
    values.update(changes)
    return ServiceRunnerConfig(**values)


class CrashCollector:
    def __init__(self, collector_id, error=None):
        self.collector_id = collector_id
        self.error = error or RuntimeError("boom")
        self.stop_reasons = []

    def run(self):
        raise self.error

    def request_stop(self, reason="STOP_REQUESTED"):
        self.stop_reasons.append(reason)


class BlockingCollector:
    def __init__(self, collector_id):
        self.collector_id = collector_id
        self.stop_event = threading.Event()
        self.stop_reasons = []

    def run(self):
        self.stop_event.wait(5)
        return ServiceRunResult(
            collector_id=self.collector_id,
            mode="CONTINUOUS",
            started_at=T0,
            ended_at=T0 + timedelta(seconds=1),
            cycles_completed=1,
            shutdown_reason=self.stop_reasons[-1] if self.stop_reasons else "STOP",
            events_received=1,
            events_written=1,
            events_dropped=0,
        )

    def request_stop(self, reason="STOP_REQUESTED"):
        self.stop_reasons.append(reason)
        self.stop_event.set()


def test_service_state_transitions_persist_and_terminal_state_is_enforced(tmp_path):
    store = ArchiveOperationsStore(tmp_path / "ops.sqlite3", clock=lambda: T0)
    starting = ServiceStatus(
        "service-a", "archive", None, 1234, T0, T0, ServiceState.STARTING
    )
    assert store.save_service_status(starting)
    running = replace(
        starting,
        collector_instance_id="collector-a",
        state=ServiceState.RUNNING,
        last_state_change=T0 + timedelta(seconds=1),
    )
    assert store.save_service_status(running)
    restarting = replace(
        running,
        state=ServiceState.RESTARTING,
        restart_count=1,
        crash_count=1,
        last_state_change=T0 + timedelta(seconds=2),
    )
    assert store.save_service_status(restarting)
    failed = replace(
        restarting,
        state=ServiceState.FAILED,
        last_state_change=T0 + timedelta(seconds=3),
    )
    assert store.save_service_status(failed)
    assert [row["state"] for row in store.service_state_history("service-a")] == [
        ServiceState.STARTING,
        ServiceState.RUNNING,
        ServiceState.RESTARTING,
        ServiceState.FAILED,
    ]
    with pytest.raises(ValueError, match="Invalid service transition"):
        store.save_service_status(
            replace(
                failed,
                state=ServiceState.RUNNING,
                last_state_change=T0 + timedelta(seconds=4),
            )
        )


def test_pid_instance_safe_stop_never_accepts_pid_only(tmp_path):
    store = ArchiveOperationsStore(tmp_path / "ops.sqlite3", clock=lambda: T0)
    status = ServiceStatus(
        "service-a", "archive", "collector-a", 1234,
        T0, T0, ServiceState.RUNNING,
    )
    store.save_service_status(status)

    assert not store.request_service_stop(
        "archive",
        service_instance_id="wrong-instance",
        pid=1234,
        started_at=T0,
    )
    assert not store.request_service_stop(
        "archive",
        service_instance_id="service-a",
        pid=1234,
        started_at=T0 - timedelta(seconds=1),
    )
    assert store.request_service_stop(
        "archive",
        service_instance_id="service-a",
        pid=1234,
        started_at=T0,
    )
    assert store.service_stop_requested("archive", "service-a")


def _save_live_status(store, config, *, heartbeat_at=T0, collector_id="collector-a"):
    status = ServiceStatus(
        "service-a", config.archive_id, collector_id, 4321,
        T0, T0, ServiceState.RUNNING,
        last_successful_heartbeat=heartbeat_at,
    )
    store.save_service_status(status)
    store.save_heartbeat(CollectorHeartbeat(
        collector_id=collector_id,
        timestamp=heartbeat_at,
        status=CollectorStatus.RUNNING,
        rest_health=FeedHealth.HEALTHY,
        websocket_health=FeedHealth.HEALTHY,
        storage_health=FeedHealth.HEALTHY,
    ))
    return status


def test_status_fails_closed_for_dead_process_and_emits_alert(tmp_path):
    config = _config(tmp_path, host_offline_after_seconds=90)
    store = ArchiveOperationsStore(config.operations_db)
    _save_live_status(store, config)
    payload = status_snapshot(
        config, store, now=T0 + timedelta(seconds=5),
        process_probe=lambda _pid: ProcessIdentity(4321, False, None),
    )
    assert payload["service_state"] == "FAILED"
    assert payload["health_ok"] is False
    assert payload["health_reason"] == "PROCESS_DEAD_OR_IDENTITY_MISMATCH"
    assert any(item.event == "STALE_RUNNING_SERVICE" for item in store.alerts())


def test_status_fails_closed_for_stale_heartbeat(tmp_path):
    config = _config(tmp_path, host_offline_after_seconds=90)
    store = ArchiveOperationsStore(config.operations_db)
    _save_live_status(store, config, heartbeat_at=T0)
    payload = status_snapshot(
        config, store, now=T0 + timedelta(seconds=91),
        process_probe=lambda _pid: ProcessIdentity(4321, True, T0),
    )
    assert payload["service_state"] == "STALE"
    assert payload["collector_status"] == "STALE"
    assert payload["health_reason"] == "HEARTBEAT_STALE"


def test_status_accepts_valid_live_process_and_matching_identity(tmp_path):
    config = _config(tmp_path)
    store = ArchiveOperationsStore(config.operations_db)
    _save_live_status(store, config)
    payload = status_snapshot(
        config, store, now=T0 + timedelta(seconds=5),
        process_probe=lambda _pid: ProcessIdentity(4321, True, T0 + timedelta(seconds=1)),
    )
    assert payload["service_state"] == "RUNNING"
    assert payload["collector_status"] == "RUNNING"
    assert payload["health_ok"] is True


def test_status_rejects_pid_reuse_or_collector_identity_mismatch(tmp_path):
    config = _config(tmp_path)
    store = ArchiveOperationsStore(config.operations_db)
    _save_live_status(store, config, collector_id="collector-a")
    payload = status_snapshot(
        config, store, now=T0 + timedelta(seconds=5),
        process_probe=lambda _pid: ProcessIdentity(4321, True, T0 + timedelta(hours=1)),
    )
    assert payload["health_ok"] is False
    assert payload["health_reason"] == "PROCESS_DEAD_OR_IDENTITY_MISMATCH"

    store = ArchiveOperationsStore(tmp_path / "mismatch.sqlite3")
    status = _save_live_status(store, config, collector_id="collector-a")
    store.save_service_status(replace(status, collector_instance_id="other-collector"))
    payload = status_snapshot(
        config, store, now=T0 + timedelta(seconds=5),
        process_probe=lambda _pid: ProcessIdentity(4321, True, T0 + timedelta(seconds=1)),
    )
    assert payload["health_ok"] is False


def test_restart_backoff_and_loop_protection_end_in_failed(tmp_path):
    config = _config(tmp_path)
    store = ArchiveOperationsStore(config.operations_db, clock=lambda: T0)
    delays = []
    attempts = []

    def factory(collector_id, reason):
        attempts.append((collector_id, reason))
        return CrashCollector(collector_id)

    supervisor = ServiceSupervisor(
        config=config,
        operations=store,
        collector_factory=factory,
        clock=lambda: T0,
        wait=lambda seconds: delays.append(seconds) or False,
        disk_probe=lambda: DiskGuardResult(T0, 0, 10**12, "HEALTHY"),
        logger=configure_rotating_operational_logger(config.log_path),
        service_instance_id="service-restart",
        pid=1234,
    )
    result = supervisor.run()

    assert result.state is ServiceState.FAILED
    assert result.restart_count == 2
    assert result.crash_count == 3
    assert delays == [1, 2]
    assert len(attempts) == 3
    assert {reason for _, reason in attempts} == {GapReason.LOCAL_PROCESS_DOWN}
    assert any(item.event == "COLLECTOR_FAILED" for item in store.alerts())


def test_persisted_stop_is_cooperative_and_stops_validated_instance(tmp_path):
    config = _config(tmp_path)
    store = ArchiveOperationsStore(config.operations_db)
    created = []

    def factory(collector_id, _reason):
        collector = BlockingCollector(collector_id)
        created.append(collector)
        return collector

    supervisor = ServiceSupervisor(
        config=config,
        operations=store,
        collector_factory=factory,
        disk_probe=lambda: DiskGuardResult(T0, 0, 10**12, "HEALTHY"),
        logger=configure_rotating_operational_logger(config.log_path),
        service_instance_id="service-stop",
        pid=4321,
    )
    result = {}
    thread = threading.Thread(target=lambda: result.setdefault("value", supervisor.run()))
    thread.start()
    deadline = time.time() + 5
    current = None
    while time.time() < deadline:
        current = store.latest_service_status(config.archive_id)
        if current is not None and current.state is ServiceState.RUNNING:
            break
        time.sleep(0.01)
    assert current is not None
    assert store.request_service_stop(
        config.archive_id,
        service_instance_id=current.service_instance_id,
        pid=current.pid,
        started_at=current.started_at,
    )
    thread.join(5)

    assert result["value"].state is ServiceState.STOPPED
    assert created[0].stop_reasons == ["PERSISTED_SERVICE_STOP"]
    assert store.current_lease(config.archive_id) is None


def test_disk_critical_causes_controlled_stop_without_deletion(tmp_path):
    config = _config(tmp_path)
    config.raw_root.mkdir(parents=True)
    evidence = config.raw_root / "evidence.bin"
    evidence.write_bytes(b"immutable")
    store = ArchiveOperationsStore(config.operations_db)
    collector = BlockingCollector("placeholder")

    def factory(collector_id, _reason):
        collector.collector_id = collector_id
        return collector

    supervisor = ServiceSupervisor(
        config=config,
        operations=store,
        collector_factory=factory,
        disk_probe=lambda: DiskGuardResult(T0, 9, 1, "CRITICAL"),
        logger=configure_rotating_operational_logger(config.log_path),
        service_instance_id="service-disk",
        pid=999,
    )
    result = supervisor.run()

    assert result.state is ServiceState.STOPPED
    assert collector.stop_reasons == ["DISK_CRITICAL"]
    assert evidence.read_bytes() == b"immutable"
    assert any(
        value.event == "DISK_LOW" and value.severity.value == "CRITICAL"
        for value in store.alerts()
    )


def test_host_offline_reason_reaches_existing_collector_gap_logic(tmp_path):
    now = T0 + timedelta(minutes=10)
    operations = ArchiveOperationsStore(tmp_path / "ops.sqlite3", clock=lambda: now)
    operations.save_checkpoint(
        CollectorCheckpoint(
            archive_id="archive",
            collector_id="old",
            updated_at=T0,
            heartbeat_at=T0,
        )
    )
    low = DerivativesArchiveStore(tmp_path / "low.sqlite3")
    raw = ParquetRawArchive(tmp_path / "raw", clock=lambda: now)
    cycle = CycleCollectionResult(started_at=now, ended_at=now)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            archive_id="archive",
            symbols=("BTCUSDT",),
            streams=("agg-live", "liquidation-live", "depth-live"),
            mode="ONCE",
            duration_seconds=0,
            startup_gap_reason=GapReason.HOST_OFFLINE,
        ),
        operations=operations,
        low_store=low,
        raw_archive=raw,
        collector_id="new",
        cycle_runner=lambda _checkpoint: cycle,
        clock=lambda: now,
    )

    service.run()

    gaps = tuple(
        item for item in operations.gaps()
        if item.reason is GapReason.HOST_OFFLINE
    )
    assert {item.stream for item in gaps} == {
        "AGGREGATE_TRADE", "FORCE_ORDER", "DEPTH_DIFF"
    }
    assert next(item for item in gaps if item.stream == "AGGREGATE_TRADE").recoverable
    assert all(
        item.recovery_status.value == "UNRECOVERABLE"
        for item in gaps if item.stream != "AGGREGATE_TRADE"
    )


def test_self_test_uses_public_injected_probes_and_reports_schema(tmp_path):
    config = _config(tmp_path)
    calls = []
    checks = run_self_test(
        config,
        rest_probe=lambda: calls.append("REST"),
        websocket_probe=lambda: calls.append("WS"),
        clock=lambda: T0,
    )

    assert calls == ["REST", "WS"]
    assert all(item.passed or not item.critical for item in checks)
    assert {item.name for item in checks} >= {
        "Python/runtime environment",
        "Archive directory writable",
        "SQLite writable/schema health",
        "Binance public REST reachable",
        "Public WebSocket handshake",
        "Collector lease state",
        "Disk capacity",
        "Fingerprint health",
    }


def test_status_and_stop_cli_contracts(tmp_path, capsys):
    config = _config(tmp_path)
    store = ArchiveOperationsStore(config.operations_db, clock=lambda: T0)
    store.save_service_status(
        ServiceStatus(
            "service-cli", config.archive_id, "collector-cli", 777,
            T0, T0, ServiceState.RUNNING,
        )
    )
    common = [
        "--operations-db", str(config.operations_db),
        "--raw-root", str(config.raw_root),
        "--database", str(config.intelligence_db),
        "--derivatives-db", str(config.derivatives_db),
        "--log-path", str(config.log_path),
        "--archive-id", config.archive_id,
    ]

    # Persisted RUNNING without a live heartbeat/process is not healthy.
    assert main(["status", *common]) == 1
    assert "ALFRED DERIVATIVES SERVICE" in capsys.readouterr().out
    assert main(["stop", *common]) == 0
    assert "no OS process was killed" in capsys.readouterr().out
    assert store.service_stop_requested(config.archive_id, "service-cli")


def test_health_cli_reports_last_event_without_starting_collection(tmp_path, capsys):
    config = _config(tmp_path)
    common = [
        "--operations-db", str(config.operations_db),
        "--raw-root", str(config.raw_root),
        "--database", str(config.intelligence_db),
        "--derivatives-db", str(config.derivatives_db),
        "--log-path", str(config.log_path),
        "--archive-id", config.archive_id,
    ]

    assert main(["health", "--json", *common]) == 1
    payload = capsys.readouterr().out
    assert '"symbols"' in payload
    assert not config.log_path.exists()


def test_status_snapshot_and_daily_operations_summary_projection(tmp_path):
    config = _config(tmp_path)
    store = ArchiveOperationsStore(config.operations_db, clock=lambda: T0)
    for offset, size in ((0, 1_000_000_000), (10, 2_000_000_000)):
        value = DailyOperationsSummary(
            day=date(2026, 9, 1) + timedelta(days=offset),
            archive_id=config.archive_id,
            created_at=T0 + timedelta(days=offset),
            service_uptime_pct=99.0,
            orderbook_valid_pct=98.0,
            aggregate_trade_connected_pct=99.0,
            liquidation_connected_pct=99.0,
            critical_alert_count=0,
            warning_count=0,
            unresolved_gap_count=0,
            restart_count=0,
            events_received=10,
            events_written=10,
            events_dropped=0,
            bytes_written=size,
            archive_bytes=size,
            readiness_day=float(offset),
        )
        assert store.save_daily_operations_summary(value)
    payload = status_snapshot(config, store, now=T0)
    assert payload["growth"]["bytes_per_day"] == 100_000_000
    assert payload["growth"]["gb_90_days"] == 9
    assert "Archive projection" in render_status_text(payload)


def test_restart_does_not_rewrite_existing_closed_day_summary(tmp_path):
    config = _config(tmp_path)
    store = ArchiveOperationsStore(config.operations_db, clock=lambda: T0)
    summary = DailyOperationsSummary(
        day=date(2026, 9, 25),
        archive_id=config.archive_id,
        created_at=T0,
        service_uptime_pct=100.0,
        orderbook_valid_pct=None,
        aggregate_trade_connected_pct=None,
        liquidation_connected_pct=None,
        critical_alert_count=0,
        warning_count=0,
        unresolved_gap_count=0,
        restart_count=0,
        events_received=0,
        events_written=0,
        events_dropped=0,
        bytes_written=0,
        archive_bytes=0,
        readiness_day=0,
    )
    assert store.save_daily_operations_summary(summary)
    supervisor = ServiceSupervisor(
        config=config,
        operations=store,
        collector_factory=lambda *_args: None,
        logger=configure_rotating_operational_logger(config.log_path),
        service_instance_id="service-summary",
        pid=1234,
    )

    supervisor._persist_closed_day(summary.day)

    assert store.daily_operations_summaries(archive_id=config.archive_id) == (summary,)


def test_rotating_operational_log_is_bounded(tmp_path):
    target = tmp_path / "service.jsonl"
    logger = configure_rotating_operational_logger(
        target, max_bytes=200, backup_count=2
    )
    for index in range(20):
        logger.emit(
            event="TEST_EVENT",
            service_instance_id="service-a",
            component="TEST",
            message="x" * 100,
            details={"index": index},
        )

    assert target.exists()
    assert len(tuple(tmp_path.glob("service.jsonl*"))) <= 3
    assert all(path.stat().st_size < 600 for path in tmp_path.glob("service.jsonl*"))
