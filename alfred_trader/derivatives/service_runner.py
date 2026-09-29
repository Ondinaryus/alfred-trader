"""Phase 4D always-on supervisor for the public derivatives collector.

The runner owns process lifecycle only.  All market-data collection, gap
recovery, checkpointing, WebSocket closure and lease handling remain in the
Phase 4C :class:`ContinuousDerivativesArchiveService`.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import math
import os
import platform
import shutil
import signal
import sqlite3
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable, Mapping, Protocol, Sequence
from urllib.request import Request, urlopen

from .archive import DerivativesArchiveStore
from .health import ArchiveHealthService
from .historical import DerivativesHistoricalDataService
from .operations import (
    OPERATIONS_SCHEMA_VERSION,
    AlertSeverity,
    ArchiveOperationsStore,
    DailyOperationsSummary,
    FeedHealth,
    FingerprintAuditStatus,
    GapReason,
    LocalAlert,
    ServiceState,
    ServiceStatus,
    StructuredOperationalLogger,
    RuntimeState,
    coverage_pct,
    utc_now,
)
from .raw_archive import ParquetRawArchive
from .service import (
    DEFAULT_STREAMS,
    DEFAULT_SYMBOLS,
    ArchiveServiceConfig,
    ContinuousDerivativesArchiveService,
    ServiceRunResult,
)
from .streaming import (
    PublicStreamKind,
    default_websocket_connection_factory,
    public_stream_url,
)


BINANCE_PUBLIC_PING_URL = "https://fapi.binance.com/fapi/v1/ping"
DEFAULT_ARCHIVE_ID = "alfred-derivatives-public-v1"


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Service clocks must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return default if raw is None else float(raw)


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return default if raw is None else int(raw)


@dataclass(frozen=True)
class RestartPolicy:
    max_restarts_per_window: int = 5
    restart_window_minutes: float = 30.0
    initial_restart_delay_seconds: float = 2.0
    maximum_restart_delay_seconds: float = 60.0
    stable_runtime_reset_seconds: float = 900.0

    def __post_init__(self) -> None:
        values = (
            self.restart_window_minutes,
            self.initial_restart_delay_seconds,
            self.maximum_restart_delay_seconds,
            self.stable_runtime_reset_seconds,
        )
        if self.max_restarts_per_window < 0:
            raise ValueError("max_restarts_per_window cannot be negative.")
        if any(not math.isfinite(value) or value < 0 for value in values):
            raise ValueError("Restart policy timing values must be finite/non-negative.")
        if self.restart_window_minutes <= 0:
            raise ValueError("restart_window_minutes must be positive.")
        if self.maximum_restart_delay_seconds < self.initial_restart_delay_seconds:
            raise ValueError("Maximum restart delay cannot be below initial delay.")

    def delay(self, restart_number_in_window: int) -> float:
        if restart_number_in_window < 1:
            raise ValueError("restart_number_in_window starts at one.")
        return min(
            self.maximum_restart_delay_seconds,
            self.initial_restart_delay_seconds
            * 2 ** (restart_number_in_window - 1),
        )


@dataclass(frozen=True)
class ServiceRunnerConfig:
    archive_id: str = DEFAULT_ARCHIVE_ID
    symbols: tuple[str, ...] = DEFAULT_SYMBOLS
    streams: tuple[str, ...] = DEFAULT_STREAMS
    period: str = "15m"
    intelligence_db: Path = Path("data/alfred_derivatives_intelligence.sqlite3")
    derivatives_db: Path = Path("data/alfred_derivatives.sqlite3")
    raw_root: Path = Path("data/derivatives_intelligence")
    operations_db: Path = Path("data/derivatives_intelligence/operations.sqlite3")
    log_path: Path = Path("logs/alfred-derivatives-service.jsonl")
    live_chunk_seconds: float = 60.0
    max_events_per_chunk: int = 50_000
    queue_capacity: int = 50_000
    batch_size: int = 500
    warning_free_disk_gb: float = 10.0
    minimum_free_disk_gb: float = 2.0
    disk_check_interval_seconds: float = 60.0
    supervisor_poll_seconds: float = 1.0
    host_offline_after_seconds: float = 90.0
    log_max_bytes: int = 10 * 1024 * 1024
    log_backup_count: int = 14
    restart_policy: RestartPolicy = field(default_factory=RestartPolicy)

    def __post_init__(self) -> None:
        for name in (
            "intelligence_db", "derivatives_db", "raw_root",
            "operations_db", "log_path",
        ):
            object.__setattr__(self, name, Path(getattr(self, name)))
        if not self.archive_id.strip():
            raise ValueError("archive_id cannot be empty.")
        if self.minimum_free_disk_gb < 0:
            raise ValueError("minimum_free_disk_gb cannot be negative.")
        if self.warning_free_disk_gb < self.minimum_free_disk_gb:
            raise ValueError("Disk warning threshold must be at least the minimum.")
        if min(
            self.live_chunk_seconds,
            self.disk_check_interval_seconds,
            self.supervisor_poll_seconds,
            self.host_offline_after_seconds,
        ) <= 0:
            raise ValueError("Service timing values must be positive.")
        if min(
            self.max_events_per_chunk,
            self.queue_capacity,
            self.batch_size,
            self.log_max_bytes,
            self.log_backup_count,
        ) <= 0:
            raise ValueError("Service limits must be positive.")
        if self.batch_size > self.queue_capacity:
            raise ValueError("batch_size cannot exceed queue_capacity.")

    @classmethod
    def from_environment(cls) -> "ServiceRunnerConfig":
        raw_root = Path(
            os.environ.get(
                "ALFRED_DERIVATIVES_RAW_ROOT", "data/derivatives_intelligence"
            )
        )
        return cls(
            intelligence_db=Path(
                os.environ.get(
                    "ALFRED_DERIVATIVES_INTELLIGENCE_DB",
                    "data/alfred_derivatives_intelligence.sqlite3",
                )
            ),
            derivatives_db=Path(
                os.environ.get(
                    "ALFRED_DERIVATIVES_DB", "data/alfred_derivatives.sqlite3"
                )
            ),
            raw_root=raw_root,
            operations_db=Path(
                os.environ.get(
                    "ALFRED_DERIVATIVES_OPERATIONS_DB",
                    str(raw_root / "operations.sqlite3"),
                )
            ),
            log_path=Path(
                os.environ.get(
                    "ALFRED_DERIVATIVES_SERVICE_LOG",
                    "logs/alfred-derivatives-service.jsonl",
                )
            ),
            warning_free_disk_gb=_float_env("ALFRED_WARNING_FREE_DISK_GB", 10.0),
            minimum_free_disk_gb=_float_env("ALFRED_MINIMUM_FREE_DISK_GB", 2.0),
            restart_policy=RestartPolicy(
                max_restarts_per_window=_int_env(
                    "ALFRED_MAX_RESTARTS_PER_WINDOW", 5
                ),
                restart_window_minutes=_float_env(
                    "ALFRED_RESTART_WINDOW_MINUTES", 30.0
                ),
                initial_restart_delay_seconds=_float_env(
                    "ALFRED_INITIAL_RESTART_DELAY_SECONDS", 2.0
                ),
                maximum_restart_delay_seconds=_float_env(
                    "ALFRED_MAXIMUM_RESTART_DELAY_SECONDS", 60.0
                ),
                stable_runtime_reset_seconds=_float_env(
                    "ALFRED_STABLE_RUNTIME_RESET_SECONDS", 900.0
                ),
            ),
        )


@dataclass(frozen=True)
class DiskGuardResult:
    checked_at: datetime
    archive_bytes: int
    free_bytes: int
    level: str

    @property
    def free_gb(self) -> float:
        return self.free_bytes / 1_000_000_000


@dataclass(frozen=True)
class SelfTestCheck:
    name: str
    passed: bool
    detail: str
    critical: bool = True


@dataclass(frozen=True)
class ProcessIdentity:
    """Validated OS-process identity used by status/health checks."""

    pid: int
    alive: bool
    started_at: datetime | None = None


def probe_process_identity(pid: int) -> ProcessIdentity:
    """Return process liveness and creation time without trusting PID alone.

    Windows' creation timestamp is the PID-reuse guard.  On platforms where
    that timestamp cannot be obtained, health fails closed rather than
    declaring a persisted RUNNING state healthy.
    """
    if pid <= 0:
        return ProcessIdentity(pid, False)
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except (OSError, ProcessLookupError):
            return ProcessIdentity(pid, False)
        try:
            created = datetime.fromtimestamp(
                Path(f"/proc/{pid}").stat().st_mtime,
                tz=timezone.utc,
            )
            return ProcessIdentity(pid, True, created)
        except OSError:
            return ProcessIdentity(pid, True, None)
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return ProcessIdentity(pid, False)
    try:
        creation = ctypes.c_ulonglong()
        exit_time = ctypes.c_ulonglong()
        kernel_time = ctypes.c_ulonglong()
        user_time = ctypes.c_ulonglong()
        ok = ctypes.windll.kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation), ctypes.byref(exit_time),
            ctypes.byref(kernel_time), ctypes.byref(user_time),
        )
        if not ok:
            return ProcessIdentity(pid, True, None)
        epoch = datetime(1601, 1, 1, tzinfo=timezone.utc)
        created = epoch + timedelta(microseconds=creation.value / 10)
        return ProcessIdentity(pid, True, created)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


class ManagedCollector(Protocol):
    collector_id: str

    def run(self) -> ServiceRunResult: ...

    def request_stop(self, reason: str = "STOP_REQUESTED") -> None: ...


CollectorFactory = Callable[[str, GapReason], ManagedCollector]


def configure_rotating_operational_logger(
    path: str | Path,
    *,
    max_bytes: int = 10 * 1024 * 1024,
    backup_count: int = 14,
) -> StructuredOperationalLogger:
    """Return a JSON logger whose files have a hard size/retention bound."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"alfred.derivatives.service.{target.resolve()}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        handler = RotatingFileHandler(
            target,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    return StructuredOperationalLogger(logger)


def inspect_disk(config: ServiceRunnerConfig, *, clock=utc_now) -> DiskGuardResult:
    config.raw_root.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(config.raw_root)
    archive_bytes = sum(
        value.stat().st_size
        for value in config.raw_root.rglob("*")
        if value.is_file()
    )
    free_gb = usage.free / 1_000_000_000
    level = (
        "CRITICAL"
        if free_gb < config.minimum_free_disk_gb
        else "WARNING"
        if free_gb < config.warning_free_disk_gb
        else "HEALTHY"
    )
    return DiskGuardResult(_utc(clock()), archive_bytes, usage.free, level)


def build_daily_operations_summary(
    operations: ArchiveOperationsStore,
    *,
    archive_root: str | Path,
    archive_id: str,
    day: date,
    symbols: Sequence[str] = DEFAULT_SYMBOLS,
    created_at: datetime | None = None,
) -> DailyOperationsSummary:
    """Build one immutable closed-UTC-day process summary.

    Service uptime comes from persisted supervisor transitions. Stream
    percentages come from Phase 4C connected/book-valid intervals. Missing
    evidence therefore produces zero or ``None``; it is never inferred as
    healthy.
    """

    start = datetime.combine(day, datetime_time.min, tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    active_intervals: list[tuple[datetime, datetime]] = []
    with operations._connection() as connection:
        rows = connection.execute(
            """SELECT service_instance_id,state,timestamp
               FROM service_state_history
               WHERE archive_id=? AND timestamp<?
               ORDER BY service_instance_id,timestamp,id""",
            (archive_id, end.isoformat()),
        ).fetchall()
    by_instance: dict[str, list[tuple[ServiceState, datetime]]] = {}
    for row in rows:
        by_instance.setdefault(str(row["service_instance_id"]), []).append(
            (
                ServiceState(str(row["state"])),
                datetime.fromisoformat(str(row["timestamp"])).astimezone(
                    timezone.utc
                ),
            )
        )
    for events in by_instance.values():
        for index, (state, changed_at) in enumerate(events):
            interval_end = (
                events[index + 1][1] if index + 1 < len(events) else end
            )
            if state not in {ServiceState.RUNNING, ServiceState.DEGRADED}:
                continue
            left, right = max(start, changed_at), min(end, interval_end)
            if right > left:
                active_intervals.append((left, right))
    uptime = coverage_pct(active_intervals, start=start, end=end)

    def minimum_runtime_coverage(state: RuntimeState, stream: str) -> float | None:
        values = []
        for symbol in symbols:
            intervals = tuple(
                (item.start_time, item.end_time)
                for item in operations.runtime_intervals(
                    symbol=symbol, state=state
                )
                if item.stream == stream
            )
            if not intervals:
                return None
            values.append(coverage_pct(intervals, start=start, end=end))
        return min(values) if values else None

    orderbook = minimum_runtime_coverage(RuntimeState.BOOK_VALID, "DEPTH_DIFF")
    aggregate = minimum_runtime_coverage(
        RuntimeState.CONNECTED, "AGGREGATE_TRADE"
    )
    liquidation = minimum_runtime_coverage(RuntimeState.CONNECTED, "FORCE_ORDER")
    alerts = tuple(
        item for item in operations.alerts(limit=100_000)
        if start <= item.timestamp < end
    )
    gaps = tuple(
        item for item in operations.gaps(unresolved_only=True)
        if item.start_time < end and item.end_time >= start
    )
    metrics = operations.metrics(start=start, end=end)
    root = Path(archive_root)
    archive_bytes = (
        sum(path.stat().st_size for path in root.rglob("*") if path.is_file())
        if root.exists() else 0
    )
    daily_evidence = operations.daily_summaries()
    readiness_day = float(
        len({item.day for item in daily_evidence if item.day <= day})
    )
    status = operations.latest_service_status(archive_id)
    return DailyOperationsSummary(
        day=day,
        archive_id=archive_id,
        created_at=_utc(created_at or utc_now()),
        service_uptime_pct=uptime,
        orderbook_valid_pct=orderbook,
        aggregate_trade_connected_pct=aggregate,
        liquidation_connected_pct=liquidation,
        critical_alert_count=sum(
            item.severity is AlertSeverity.CRITICAL for item in alerts
        ),
        warning_count=sum(
            item.severity in {AlertSeverity.WARNING, AlertSeverity.ERROR}
            for item in alerts
        ),
        unresolved_gap_count=len(gaps),
        restart_count=0 if status is None else status.restart_count,
        events_received=sum(item.events_received for item in metrics),
        events_written=sum(item.events_written for item in metrics),
        events_dropped=sum(item.events_dropped for item in metrics),
        bytes_written=sum(item.storage_bytes for item in metrics),
        archive_bytes=archive_bytes,
        readiness_day=readiness_day,
    )


class ServiceSupervisor:
    """Bounded-restart supervisor around the existing collector service."""

    def __init__(
        self,
        *,
        config: ServiceRunnerConfig,
        operations: ArchiveOperationsStore,
        collector_factory: CollectorFactory,
        clock: Callable[[], datetime] = utc_now,
        monotonic: Callable[[], float] = time.monotonic,
        wait: Callable[[float], bool] | None = None,
        disk_probe: Callable[[], DiskGuardResult] | None = None,
        logger: StructuredOperationalLogger | None = None,
        alert_dispatcher=None,
        service_instance_id: str | None = None,
        pid: int | None = None,
    ) -> None:
        self.config = config
        self.operations = operations
        self.collector_factory = collector_factory
        self.clock = clock
        self.monotonic = monotonic
        self._stop = threading.Event()
        self._wait = wait or self._stop.wait
        self.disk_probe = disk_probe or (lambda: inspect_disk(config, clock=clock))
        self.logger = logger or configure_rotating_operational_logger(
            config.log_path,
            max_bytes=config.log_max_bytes,
            backup_count=config.log_backup_count,
        )
        self.alert_dispatcher = alert_dispatcher
        self.service_instance_id = (
            service_instance_id or f"service-{uuid.uuid4()}"
        )
        self.pid = int(os.getpid() if pid is None else pid)
        self._status: ServiceStatus | None = None
        self._active_collector: ManagedCollector | None = None
        self._previous_handlers: dict[object, object] = {}

    @property
    def status(self) -> ServiceStatus | None:
        return self._status

    def request_stop(self, reason: str = "STOP_REQUESTED") -> None:
        self._stop.set()
        collector = self._active_collector
        if collector is not None:
            collector.request_stop(reason)

    def _transition(
        self,
        state: ServiceState,
        *,
        collector_id: str | None = None,
        restart_count: int | None = None,
        crash_count: int | None = None,
        exit_code: int | None = None,
        failure: str | None = None,
        heartbeat: datetime | None = None,
        telemetry: Mapping[str, int | float] | None = None,
    ) -> ServiceStatus:
        now = _utc(self.clock())
        if self._status is None:
            started = now
            restarts = 0 if restart_count is None else restart_count
            crashes = 0 if crash_count is None else crash_count
            values: Mapping[str, int | float] = dict(telemetry or {})
        else:
            started = self._status.started_at
            restarts = (
                self._status.restart_count
                if restart_count is None else restart_count
            )
            crashes = (
                self._status.crash_count if crash_count is None else crash_count
            )
            values = dict(self._status.telemetry)
            values.update(telemetry or {})
            if heartbeat is None:
                heartbeat = self._status.last_successful_heartbeat
        status = ServiceStatus(
            service_instance_id=self.service_instance_id,
            archive_id=self.config.archive_id,
            collector_instance_id=collector_id,
            pid=self.pid,
            started_at=started,
            last_state_change=now,
            state=state,
            restart_count=restarts,
            crash_count=crashes,
            last_exit_code=exit_code,
            last_failure_reason=failure,
            last_successful_heartbeat=heartbeat,
            telemetry=values,
        )
        self.operations.save_service_status(status)
        self._status = status
        self.logger.emit(
            event=f"SERVICE_{state.value}",
            severity=("CRITICAL" if state is ServiceState.FAILED else "INFO"),
            service_instance_id=self.service_instance_id,
            collector_id=collector_id,
            component="SERVICE_RUNNER",
            message=failure or state.value,
            details={
                "restart_count": restarts,
                "crash_count": crashes,
                "pid": self.pid,
            },
        )
        return status

    def _refresh_heartbeat(self, collector_id: str) -> None:
        heartbeat = self.operations.latest_heartbeat(collector_id)
        if heartbeat is None or self._status is None:
            return
        if self._status.last_successful_heartbeat == heartbeat.timestamp:
            return
        refreshed = replace(
            self._status,
            last_successful_heartbeat=heartbeat.timestamp,
        )
        self.operations.save_service_status(refreshed)
        self._status = refreshed

    def _emit_alert(
        self,
        event: str,
        severity: AlertSeverity,
        message: str,
        *,
        details: Mapping[str, object] | None = None,
    ) -> None:
        moment = _utc(self.clock())
        if self.alert_dispatcher is not None:
            try:
                from .alerts import AlertEvent

                self.alert_dispatcher.emit(
                    AlertEvent(
                        alert_key=f"SERVICE_RUNNER:{event}",
                        timestamp=moment,
                        severity=severity,
                        event=event,
                        component="SERVICE_RUNNER",
                        message=message,
                        service_instance_id=self.service_instance_id,
                        collector_instance_id=(
                            None if self._status is None
                            else self._status.collector_instance_id
                        ),
                        metadata=dict(details or {}),
                    )
                )
                return
            except Exception as exc:  # provider failures never kill collection
                self.logger.emit(
                    event="ALERT_PROVIDER_FAILURE",
                    severity="WARNING",
                    service_instance_id=self.service_instance_id,
                    component="ALERTING",
                    message=f"{type(exc).__name__}: {exc}",
                )
        identity = uuid.uuid5(
            uuid.NAMESPACE_URL,
            "|".join(
                (
                    self.service_instance_id,
                    event,
                    moment.isoformat(),
                )
            ),
        )
        self.operations.emit_alert(
            LocalAlert(
                alert_id=f"phase4d-{identity.hex}",
                timestamp=moment,
                severity=severity,
                event=event,
                message=message,
                collector_id=(
                    None if self._status is None
                    else self._status.collector_instance_id
                ),
                details={
                    "component": "SERVICE_RUNNER",
                    "service_instance_id": self.service_instance_id,
                    **dict(details or {}),
                },
            )
        )

    def _claim(self) -> None:
        previous = self.operations.latest_service_status(self.config.archive_id)
        lease = self.operations.current_lease(self.config.archive_id)
        now = _utc(self.clock())
        if previous is not None and previous.active:
            heartbeat = previous.last_successful_heartbeat
            fresh = (
                heartbeat is not None
                and now - heartbeat
                <= timedelta(seconds=self.config.host_offline_after_seconds)
            )
            lease_matches = (
                lease is not None
                and lease.expires_at > now
                and previous.collector_instance_id == lease.owner_id
            )
            if fresh or lease_matches:
                raise RuntimeError(
                    "Another persisted ALFRED service instance appears active; "
                    "collector lease/heartbeat protection refused a duplicate."
                )
            # The stale record is historical evidence. Mark it failed using
            # its original PID/start token; do not signal that PID.
            self.operations.save_service_status(
                replace(
                    previous,
                    state=ServiceState.FAILED,
                    last_state_change=now,
                    last_exit_code=1,
                    last_failure_reason="STALE_SERVICE_INSTANCE_RECOVERED",
                )
            )
        self._transition(ServiceState.STARTING)

    def _install_signal_handlers(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        for code in (signal.SIGINT, signal.SIGTERM):
            self._previous_handlers[code] = signal.getsignal(code)
            signal.signal(code, lambda *_args: self.request_stop("OS_SIGNAL"))

    def _restore_signal_handlers(self) -> None:
        if threading.current_thread() is threading.main_thread():
            for code, handler in self._previous_handlers.items():
                signal.signal(code, handler)

    def _persist_closed_day(self, day: date) -> None:
        # Closed-day summaries are immutable evidence.  A restart on the same
        # UTC day must not recompute the prior summary with a different
        # ``created_at`` and turn normal idempotent startup into a crash.
        if any(
            item.day == day
            for item in self.operations.daily_operations_summaries(
                archive_id=self.config.archive_id
            )
        ):
            return
        summary = build_daily_operations_summary(
            self.operations,
            archive_root=self.config.raw_root,
            archive_id=self.config.archive_id,
            day=day,
            symbols=self.config.symbols,
            created_at=_utc(self.clock()),
        )
        self.operations.save_daily_operations_summary(summary)

    def run(self) -> ServiceStatus:
        self._claim()
        self._install_signal_handlers()
        restart_times: list[datetime] = []
        restart_count = 0
        crash_count = 0
        first_attempt = True
        terminal_failure: str | None = None
        observed_day = _utc(self.clock()).date()
        self._persist_closed_day(observed_day - timedelta(days=1))
        prior_checkpoint = self.operations.load_checkpoint(self.config.archive_id)
        host_offline = bool(
            prior_checkpoint is not None
            and prior_checkpoint.heartbeat_at is not None
            and _utc(self.clock()) - prior_checkpoint.heartbeat_at
            > timedelta(seconds=self.config.host_offline_after_seconds)
        )
        try:
            while not self._stop.is_set():
                if self.operations.service_stop_requested(
                    self.config.archive_id, self.service_instance_id
                ):
                    self.request_stop("PERSISTED_SERVICE_STOP")
                    break
                collector_id = (
                    f"{self.service_instance_id}-collector-{restart_count + 1}"
                )
                startup_reason = (
                    GapReason.HOST_OFFLINE
                    if first_attempt and host_offline
                    else GapReason.LOCAL_PROCESS_DOWN
                )
                first_attempt = False
                collector = self.collector_factory(collector_id, startup_reason)
                self._active_collector = collector
                self._transition(
                    ServiceState.RUNNING,
                    collector_id=collector_id,
                    restart_count=restart_count,
                    crash_count=crash_count,
                )
                outcome: dict[str, object] = {}

                def target() -> None:
                    try:
                        outcome["result"] = collector.run()
                    except BaseException as exc:  # transported to supervisor
                        outcome["error"] = exc

                thread = threading.Thread(
                    target=target,
                    name=f"{collector_id}-worker",
                    daemon=False,
                )
                attempt_started = self.monotonic()
                thread.start()
                critical_disk = False
                next_disk_check = attempt_started
                while thread.is_alive():
                    current_day = _utc(self.clock()).date()
                    if current_day > observed_day:
                        day_to_close = observed_day
                        while day_to_close < current_day:
                            self._persist_closed_day(day_to_close)
                            day_to_close += timedelta(days=1)
                        observed_day = current_day
                    if (
                        not self._stop.is_set()
                        and self.operations.service_stop_requested(
                            self.config.archive_id, self.service_instance_id
                        )
                    ):
                        self.request_stop("PERSISTED_SERVICE_STOP")
                    self._refresh_heartbeat(collector_id)
                    tick = self.monotonic()
                    if tick >= next_disk_check:
                        disk = self.disk_probe()
                        if self._status is not None:
                            refreshed = replace(
                                self._status,
                                telemetry={
                                    **self._status.telemetry,
                                    "archive_bytes": disk.archive_bytes,
                                    "disk_free_bytes": disk.free_bytes,
                                },
                            )
                            self.operations.save_service_status(refreshed)
                            self._status = refreshed
                        if disk.level == "WARNING":
                            self._emit_alert(
                                "DISK_LOW",
                                AlertSeverity.WARNING,
                                f"Archive disk free space is {disk.free_gb:.2f} GB.",
                            )
                        elif disk.level == "CRITICAL":
                            critical_disk = True
                            self._emit_alert(
                                "DISK_LOW",
                                AlertSeverity.CRITICAL,
                                "Archive disk crossed the critical minimum; "
                                "controlled shutdown requested without deleting data.",
                            )
                            self.request_stop("DISK_CRITICAL")
                        next_disk_check = (
                            tick + self.config.disk_check_interval_seconds
                        )
                    self._wait(self.config.supervisor_poll_seconds)
                thread.join()
                runtime = max(0.0, self.monotonic() - attempt_started)
                self._refresh_heartbeat(collector_id)
                self._active_collector = None
                if (
                    self._stop.is_set()
                    or critical_disk
                    or self.operations.service_stop_requested(
                        self.config.archive_id, self.service_instance_id
                    )
                ):
                    break
                error = outcome.get("error")
                if error is None:
                    error = RuntimeError(
                        "Continuous collector returned without a service stop request."
                    )
                crash_count += 1
                reason = f"{type(error).__name__}: {error}"
                now = _utc(self.clock())
                if runtime >= self.config.restart_policy.stable_runtime_reset_seconds:
                    restart_times.clear()
                cutoff = now - timedelta(
                    minutes=self.config.restart_policy.restart_window_minutes
                )
                restart_times = [value for value in restart_times if value >= cutoff]
                if len(restart_times) >= self.config.restart_policy.max_restarts_per_window:
                    terminal_failure = (
                        "Restart threshold exceeded: "
                        f"{len(restart_times)} restarts within "
                        f"{self.config.restart_policy.restart_window_minutes:g} minutes; "
                        f"last failure {reason}"
                    )
                    self._emit_alert(
                        "COLLECTOR_FAILED",
                        AlertSeverity.CRITICAL,
                        terminal_failure,
                    )
                    break
                restart_times.append(now)
                restart_count += 1
                delay = self.config.restart_policy.delay(len(restart_times))
                self._transition(
                    ServiceState.RESTARTING,
                    collector_id=collector_id,
                    restart_count=restart_count,
                    crash_count=crash_count,
                    exit_code=1,
                    failure=reason,
                )
                self._emit_alert(
                    "COLLECTOR_RESTARTING",
                    AlertSeverity.WARNING,
                    f"Collector failed; restart {restart_count} in {delay:g}s. {reason}",
                    details={"backoff_seconds": delay},
                )
                if self._wait(delay):
                    break
            if terminal_failure is not None:
                return self._transition(
                    ServiceState.FAILED,
                    collector_id=(
                        None if self._status is None
                        else self._status.collector_instance_id
                    ),
                    restart_count=restart_count,
                    crash_count=crash_count,
                    exit_code=1,
                    failure=terminal_failure,
                )
            self._transition(
                ServiceState.STOPPING,
                collector_id=(
                    None if self._status is None
                    else self._status.collector_instance_id
                ),
                restart_count=restart_count,
                crash_count=crash_count,
                exit_code=0,
            )
            self._emit_alert(
                "COLLECTOR_STOPPED",
                AlertSeverity.INFO,
                "ALFRED derivatives service stopped cooperatively.",
            )
            return self._transition(
                ServiceState.STOPPED,
                collector_id=(
                    None if self._status is None
                    else self._status.collector_instance_id
                ),
                restart_count=restart_count,
                crash_count=crash_count,
                exit_code=0,
            )
        finally:
            self._restore_signal_handlers()
            self.operations.clear_service_stop_request(
                self.config.archive_id, self.service_instance_id
            )


def build_collector_factory(
    config: ServiceRunnerConfig,
    operations: ArchiveOperationsStore,
    logger: StructuredOperationalLogger,
) -> CollectorFactory:
    def factory(collector_id: str, startup_reason: GapReason):
        return ContinuousDerivativesArchiveService(
            config=ArchiveServiceConfig(
                archive_id=config.archive_id,
                symbols=config.symbols,
                streams=config.streams,
                period=config.period,
                mode="CONTINUOUS",
                duration_seconds=None,
                live_chunk_seconds=config.live_chunk_seconds,
                max_events_per_chunk=config.max_events_per_chunk,
                queue_capacity=config.queue_capacity,
                batch_size=config.batch_size,
                minimum_free_bytes=int(config.minimum_free_disk_gb * 1_000_000_000),
                startup_gap_reason=startup_reason,
            ),
            operations=operations,
            low_store=DerivativesArchiveStore(config.intelligence_db),
            raw_archive=ParquetRawArchive(config.raw_root),
            historical=DerivativesHistoricalDataService(config.derivatives_db),
            collector_id=collector_id,
            logger=logger,
        )

    return factory


def run_self_test(
    config: ServiceRunnerConfig,
    *,
    rest_probe: Callable[[], None] | None = None,
    websocket_probe: Callable[[], None] | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> tuple[SelfTestCheck, ...]:
    """Run public/read-only environmental checks without starting collection."""

    checks: list[SelfTestCheck] = []
    checks.append(
        SelfTestCheck(
            "Python/runtime environment",
            sys.version_info >= (3, 11),
            f"Python {platform.python_version()} on {platform.system()}",
        )
    )
    try:
        config.raw_root.mkdir(parents=True, exist_ok=True)
        probe = config.raw_root / f".alfred-write-test-{uuid.uuid4().hex}"
        probe.write_bytes(b"alfred")
        probe.unlink()
        checks.append(SelfTestCheck("Archive directory writable", True, str(config.raw_root)))
    except OSError as exc:
        checks.append(SelfTestCheck("Archive directory writable", False, str(exc)))
    try:
        operations = ArchiveOperationsStore(config.operations_db, clock=clock)
        with operations._connection() as connection:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
            version = connection.execute("PRAGMA user_version").fetchone()[0]
        checks.append(
            SelfTestCheck(
                "SQLite writable/schema health",
                integrity == "ok" and version == OPERATIONS_SCHEMA_VERSION,
                f"integrity={integrity}; schema={version}",
            )
        )
        lease = operations.current_lease(config.archive_id)
        checks.append(
            SelfTestCheck(
                "Collector lease state",
                lease is None or lease.expires_at > _utc(clock()),
                "FREE" if lease is None else f"owned by {lease.owner_id}",
                critical=False,
            )
        )
        audits = operations.fingerprint_audits(through=_utc(clock()))
        failures = tuple(
            item for item in audits
            if item.status is not FingerprintAuditStatus.PASS
        )
        checks.append(
            SelfTestCheck(
                "Fingerprint health",
                not failures,
                (
                    "No failing fingerprint audits"
                    if not failures else f"{len(failures)} failing audit(s)"
                ),
            )
        )
    except (OSError, sqlite3.Error, ValueError) as exc:
        checks.append(SelfTestCheck("SQLite writable/schema health", False, str(exc)))

    def default_rest_probe() -> None:
        request = Request(
            BINANCE_PUBLIC_PING_URL,
            headers={"User-Agent": "ALFRED-Trader-Public-Self-Test"},
        )
        with urlopen(request, timeout=10) as response:  # noqa: S310 - fixed public URL
            if response.status != 200:
                raise OSError(f"HTTP {response.status}")

    def default_ws_probe() -> None:
        connection = default_websocket_connection_factory(
            public_stream_url("BTCUSDT", PublicStreamKind.AGG_TRADE)
        )
        connection.close()

    for name, probe in (
        ("Binance public REST reachable", rest_probe or default_rest_probe),
        ("Public WebSocket handshake", websocket_probe or default_ws_probe),
    ):
        try:
            probe()
            checks.append(SelfTestCheck(name, True, "PASS"))
        except Exception as exc:
            checks.append(SelfTestCheck(name, False, f"{type(exc).__name__}: {exc}"))
    try:
        disk = inspect_disk(config, clock=clock)
        checks.append(
            SelfTestCheck(
                "Disk capacity",
                disk.level != "CRITICAL",
                f"{disk.free_gb:.2f} GB free; {disk.level}",
            )
        )
    except OSError as exc:
        checks.append(SelfTestCheck("Disk capacity", False, str(exc)))
    return tuple(checks)


def _format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    days, remainder = divmod(seconds, 86_400)
    hours, remainder = divmod(remainder, 3_600)
    minutes, seconds = divmod(remainder, 60)
    return f"{days}d {hours:02d}:{minutes:02d}:{seconds:02d}"


def status_snapshot(
    config: ServiceRunnerConfig,
    operations: ArchiveOperationsStore,
    *,
    now: datetime | None = None,
    process_probe: Callable[[int], ProcessIdentity] = probe_process_identity,
) -> Mapping[str, object]:
    moment = _utc(now or utc_now())
    service = operations.latest_service_status(config.archive_id)
    lease = operations.current_lease(config.archive_id)
    collector_id = (
        lease.owner_id
        if lease is not None and lease.expires_at > moment
        else None if service is None else service.collector_instance_id
    )
    heartbeat = operations.latest_heartbeat(collector_id)
    checkpoint = operations.load_checkpoint(config.archive_id)
    gaps = operations.gaps(unresolved_only=True)
    process = None if service is None else process_probe(service.pid)
    heartbeat_age = (
        None if heartbeat is None else max(0.0, (moment - heartbeat.timestamp).total_seconds())
    )
    identity_ok = bool(
        service is not None
        and process is not None
        and process.alive
        and process.started_at is not None
        and service.started_at - timedelta(seconds=5)
        <= process.started_at
        <= service.started_at + timedelta(seconds=30)
        and service.collector_instance_id is not None
        and heartbeat is not None
        and heartbeat.collector_id == service.collector_instance_id
        and (lease is None or lease.owner_id == service.collector_instance_id)
    )
    heartbeat_fresh = bool(
        heartbeat_age is not None
        and heartbeat_age <= config.host_offline_after_seconds
    )
    health_reason = None
    effective_service_state = ServiceState.STOPPED.value if service is None else service.state.value
    effective_collector_status = None if heartbeat is None else heartbeat.status.value
    health_ok = service is not None
    if service is None:
        health_reason = "NO_PERSISTED_SERVICE"
    if service is not None and service.state in {ServiceState.RUNNING, ServiceState.DEGRADED}:
        if not identity_ok:
            health_ok = False
            health_reason = "PROCESS_DEAD_OR_IDENTITY_MISMATCH"
            effective_service_state = "FAILED"
            effective_collector_status = "FAILED"
        elif not heartbeat_fresh:
            health_ok = False
            health_reason = "HEARTBEAT_STALE"
            effective_service_state = "STALE"
            effective_collector_status = "STALE"
        if not health_ok:
            alert_key = f"STALE_RUNNING:{service.service_instance_id}:{health_reason}"
            operations.emit_alert(LocalAlert(
                alert_id=str(uuid.uuid5(uuid.NAMESPACE_URL, alert_key)),
                timestamp=moment,
                severity=AlertSeverity.CRITICAL,
                event="STALE_RUNNING_SERVICE",
                message=f"Persisted RUNNING state failed live process health: {health_reason}",
                collector_id=service.collector_instance_id,
                details={
                    "service_instance_id": service.service_instance_id,
                    "pid": service.pid,
                    "process_alive": None if process is None else process.alive,
                    "process_started_at": None if process is None or process.started_at is None else process.started_at.isoformat(),
                    "heartbeat_age_seconds": heartbeat_age,
                    "reason": health_reason,
                },
            ))
    try:
        disk = inspect_disk(config)
    except OSError:
        disk = None
    daily = operations.daily_operations_summaries(archive_id=config.archive_id)
    growth = None
    if len(daily) >= 2:
        first, last = daily[0], daily[-1]
        days = max(1, (last.day - first.day).days)
        bytes_per_day = max(0.0, (last.archive_bytes - first.archive_bytes) / days)
        growth = {
            "bytes_per_day": bytes_per_day,
            "gb_30_days": bytes_per_day * 30 / 1_000_000_000,
            "gb_90_days": bytes_per_day * 90 / 1_000_000_000,
        }
    return {
        "archive_id": config.archive_id,
        "service_state": (
            effective_service_state
        ),
        "service_instance_id": (
            None if service is None else service.service_instance_id
        ),
        "collector_instance_id": collector_id,
        "pid": None if service is None else service.pid,
        "started_at": None if service is None else service.started_at.isoformat(),
        "uptime_seconds": (
            0.0 if service is None
            else max(
                0.0,
                (
                    (
                        moment if service.active else service.last_state_change
                    )
                    - service.started_at
                ).total_seconds(),
            )
        ),
        "last_heartbeat": (
            None if heartbeat is None else heartbeat.timestamp.isoformat()
        ),
        "collector_status": (
            effective_collector_status
        ),
        "health_ok": health_ok,
        "health_reason": health_reason,
        "process_alive": None if process is None else process.alive,
        "process_started_at": None if process is None or process.started_at is None else process.started_at.isoformat(),
        "heartbeat_age_seconds": heartbeat_age,
        "restart_count": 0 if service is None else service.restart_count,
        "crash_count": 0 if service is None else service.crash_count,
        "last_exit_code": None if service is None else service.last_exit_code,
        "last_failure_reason": (
            None if service is None else service.last_failure_reason
        ),
        "shutdown_reason": (
            None if checkpoint is None else checkpoint.shutdown_reason
        ),
        "unresolved_gap_count": len(gaps),
        "archive_bytes": None if disk is None else disk.archive_bytes,
        "disk_free_bytes": None if disk is None else disk.free_bytes,
        "disk_level": None if disk is None else disk.level,
        "growth": growth,
    }


def current_reliability_report(
    config: ServiceRunnerConfig,
    operations: ArchiveOperationsStore,
    *,
    now: datetime | None = None,
):
    """Evaluate the separate Phase 4D process gate from durable evidence."""

    from .reliability import (
        CollectorReliabilitySnapshot,
        evaluate_collector_reliability,
        project_archive_growth_from_daily_summaries,
    )

    moment = _utc(now or utc_now())
    service = operations.latest_service_status(config.archive_id)
    collector_id = None if service is None else service.collector_instance_id
    heartbeat = operations.latest_heartbeat(collector_id)
    fresh = bool(
        service is not None
        and service.state in {ServiceState.RUNNING, ServiceState.DEGRADED}
        and heartbeat is not None
        and moment - heartbeat.timestamp
        <= timedelta(seconds=config.host_offline_after_seconds)
    )
    interval_start = (
        moment - timedelta(seconds=1)
        if service is None else min(service.started_at, moment - timedelta(seconds=1))
    )
    try:
        storage = operations.storage_health(
            config.raw_root,
            minimum_free_bytes=int(config.minimum_free_disk_gb * 1_000_000_000),
            minimum_free_pct=0,
        )
        storage_ok = storage.sqlite_ok and storage.manifest_ok
    except (OSError, sqlite3.Error):
        storage_ok = False
    audits = operations.fingerprint_audits(through=moment)
    fingerprint_ok = bool(audits) and all(
        item.status is FingerprintAuditStatus.PASS for item in audits
    )
    alerts = tuple(
        item for item in operations.alerts(limit=100_000)
        if interval_start <= item.timestamp <= moment
        and item.severity is AlertSeverity.CRITICAL
        and item.acknowledged_at is None
    )
    gaps = operations.gaps(unresolved_only=True)
    stream_health = (
        {} if heartbeat is None
        else {key: value.value for key, value in heartbeat.stream_health.items()}
    )
    projection = project_archive_growth_from_daily_summaries(
        operations.daily_operations_summaries(archive_id=config.archive_id)
    )
    snapshot = CollectorReliabilitySnapshot(
        archive_id=config.archive_id,
        interval_start=interval_start,
        interval_end=moment,
        service_uptime_pct=100.0 if fresh else 0.0,
        storage_integrity_ok=storage_ok,
        fingerprint_integrity_ok=fingerprint_ok,
        critical_unresolved_gap_count=len(gaps),
        critical_alert_count=len(alerts),
        stream_health=stream_health,
        expected_stream_count=len(config.symbols) * len(config.streams),
        details={"live_snapshot": True},
    )
    return evaluate_collector_reliability(
        snapshot, evaluated_at=moment, growth_projection=projection
    )


def render_status_text(payload: Mapping[str, object]) -> str:
    growth = payload.get("growth")
    if isinstance(growth, Mapping):
        projection = (
            f"{float(growth['bytes_per_day']):,.0f} bytes/day · "
            f"{float(growth['gb_30_days']):.3f} GB/30d · "
            f"{float(growth['gb_90_days']):.3f} GB/90d"
        )
    else:
        projection = "INSUFFICIENT HISTORY"
    started = payload.get("started_at") or "UNAVAILABLE"
    heartbeat = payload.get("last_heartbeat") or "UNAVAILABLE"
    disk_free = payload.get("disk_free_bytes")
    free_text = (
        "UNAVAILABLE"
        if disk_free is None else f"{int(disk_free) / 1_000_000_000:.2f} GB"
    )
    return "\n".join(
        (
            "ALFRED DERIVATIVES SERVICE",
            "",
            f"Service: {payload['service_state']}",
            f"Collector: {payload.get('collector_status') or 'STOPPED'}",
            f"Started: {started}",
            f"Uptime: {_format_duration(float(payload.get('uptime_seconds', 0)))}",
            f"Last heartbeat: {heartbeat}",
            f"Restarts: {payload.get('restart_count', 0)}",
            f"Crashes: {payload.get('crash_count', 0)}",
            f"Open gaps: {payload.get('unresolved_gap_count', 0)}",
            f"Disk free: {free_text} ({payload.get('disk_level') or 'UNKNOWN'})",
            f"Archive projection: {projection}",
        )
    )


def _add_paths(parser: argparse.ArgumentParser) -> None:
    defaults = ServiceRunnerConfig.from_environment()
    parser.add_argument("--operations-db", default=str(defaults.operations_db))
    parser.add_argument("--raw-root", default=str(defaults.raw_root))
    parser.add_argument("--database", default=str(defaults.intelligence_db))
    parser.add_argument("--derivatives-db", default=str(defaults.derivatives_db))
    parser.add_argument("--log-path", default=str(defaults.log_path))
    parser.add_argument("--archive-id", default=defaults.archive_id)


def _config_from_args(args) -> ServiceRunnerConfig:
    base = ServiceRunnerConfig.from_environment()
    return replace(
        base,
        archive_id=args.archive_id,
        operations_db=Path(args.operations_db),
        raw_root=Path(args.raw_root),
        intelligence_db=Path(args.database),
        derivatives_db=Path(args.derivatives_db),
        log_path=Path(args.log_path),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Supervise the public-only ALFRED derivatives archive."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "status", "health", "self-test", "stop"):
        child = commands.add_parser(name)
        _add_paths(child)
        if name in {"status", "health", "self-test"}:
            child.add_argument("--json", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)
    config = _config_from_args(args)
    operations = ArchiveOperationsStore(config.operations_db)
    if args.command == "run":
        logger = configure_rotating_operational_logger(
            config.log_path,
            max_bytes=config.log_max_bytes,
            backup_count=config.log_backup_count,
        )
        supervisor = ServiceSupervisor(
            config=config,
            operations=operations,
            collector_factory=build_collector_factory(config, operations, logger),
            logger=logger,
            alert_dispatcher=(
                __import__(
                    "alfred_trader.derivatives.alerts", fromlist=["AlertDispatcher"]
                ).AlertDispatcher(operations)
            ),
        )
        result = supervisor.run()
        return 1 if result.state is ServiceState.FAILED else 0
    if args.command == "stop":
        current = operations.latest_service_status(config.archive_id)
        if current is None or not current.active:
            print("ALFRED service is not running; no process was signalled.")
            return 1
        accepted = operations.request_service_stop(
            config.archive_id,
            service_instance_id=current.service_instance_id,
            pid=current.pid,
            started_at=current.started_at,
            requested_by="SERVICE_RUNNER_CLI",
        )
        if not accepted:
            print("Stop refused because the persisted service identity changed.")
            return 2
        print(
            "Graceful stop requested for validated ALFRED service "
            f"{current.service_instance_id}; no OS process was killed."
        )
        return 0
    if args.command == "self-test":
        checks = run_self_test(config)
        if args.json:
            print(json.dumps([asdict(item) for item in checks], indent=2))
        else:
            print("ALFRED DERIVATIVES SERVICE SELF-TEST")
            for item in checks:
                print(f"{'PASS' if item.passed else 'FAIL'}  {item.name}: {item.detail}")
        return 0 if all(item.passed or not item.critical for item in checks) else 1
    if args.command == "health":
        raw = (
            ParquetRawArchive(config.raw_root)
            if (config.raw_root / "manifest.sqlite3").exists() else None
        )
        service = ArchiveHealthService(
            operations=operations,
            low_frequency=DerivativesArchiveStore(config.intelligence_db),
            raw_archive=raw,
            historical_store=(
                DerivativesHistoricalDataService(config.derivatives_db).store
                if config.derivatives_db.exists() else None
            ),
        )
        rows = service.all_symbols(period=config.period)
        payload = {
            "service": status_snapshot(config, operations),
            "symbols": [
                {
                    "symbol": row.symbol,
                    "status": row.status.value,
                    "days_collected": row.days_collected,
                    "unresolved_gaps": row.unresolved_gaps,
                    "sources": [
                        {
                            "source": source.stream,
                            "status": source.status.value,
                            "coverage_pct": source.coverage_pct,
                            "last_update": (
                                None if source.last_event is None
                                else source.last_event.isoformat()
                            ),
                        }
                        for source in row.streams
                    ],
                }
                for row in rows
            ],
        }
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(render_status_text(payload["service"]))
            for row in payload["symbols"]:
                print(f"\n{row['symbol']}: {row['status']}")
                for source in row["sources"]:
                    coverage = source["coverage_pct"]
                    coverage_text = "N/A" if coverage is None else f"{coverage:.2f}%"
                    print(
                        f"  {source['source']}: {source['status']} · "
                        f"coverage {coverage_text}"
                    )
        return 0 if bool(payload["service"].get("health_ok")) else 1
    payload = status_snapshot(config, operations)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(render_status_text(payload))
    return 0 if bool(payload.get("health_ok")) else 1


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())


__all__ = [
    "BINANCE_PUBLIC_PING_URL", "DEFAULT_ARCHIVE_ID", "DiskGuardResult",
    "RestartPolicy", "SelfTestCheck", "ServiceRunnerConfig",
    "ServiceSupervisor", "build_collector_factory",
    "build_daily_operations_summary",
    "configure_rotating_operational_logger", "inspect_disk", "main",
    "current_reliability_report", "render_status_text", "run_self_test",
    "status_snapshot",
]
