"""Foreground, restart-safe Phase 4C public derivatives archive service."""

from __future__ import annotations

import hashlib
import signal
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping

from .archive import ArchiveRunStatus, ArchiveStream, DerivativesArchiveJob, DerivativesArchiveStore
from .binance_intelligence import BINANCE_RESEARCH_RETENTION_DAYS
from .collectors import (
    _stream_event,
    archive_aggregate_trades,
    fetch_depth_snapshot_event,
    write_depth_snapshot_event,
)
from .events import DataQualityStatus
from .historical import DerivativesHistoricalDataService
from .models import BINANCE_USDTM_SOURCE, DatasetKind
from .operations import (
    AlertSeverity,
    ArchiveOperationsStore,
    BoundedEventQueue,
    CollectorCheckpoint,
    CollectorHeartbeat,
    CollectorMode,
    CollectorStatus,
    DataGap,
    FeedHealth,
    FingerprintAudit,
    FingerprintAuditStatus,
    GapReason,
    GapRecoveryStatus,
    LocalAlert,
    OperationalMetric,
    ReconnectOutage,
    RuntimeState,
    StreamRuntimeInterval,
    StructuredOperationalLogger,
    utc_now,
)
from .orderbook import BookSyncState, LocalOrderBook, parse_binance_depth_diff, parse_binance_depth_snapshot
from .raw_archive import (
    PHASE4C_RAW_ARCHIVE_DATASET_VERSION,
    ParquetRawArchive,
    RawArchiveEvent,
    RawArchiveManifest,
    RawStream,
    is_auditable_empty_manifest,
    raw_events_fingerprint,
)
from .streaming import (
    BoundedPublicStreamCollector,
    PublicStreamKind,
    ReconnectPolicy,
    default_websocket_connection_factory,
)
from .trade_flow import BINANCE_AGGREGATE_TRADE_REST_RETENTION
from .validation import DerivativesNetworkError, normalize_symbol, timeframe_delta


DEFAULT_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
DEFAULT_STREAMS = (
    "oi", "taker", "global", "funding", "mark", "index", "agg", "depth-snapshot",
    "agg-live", "liquidation-live", "depth-live",
)

_GAP_STREAM_BY_LABEL = {
    "oi": ArchiveStream.OPEN_INTEREST_HISTORY.value,
    "taker": ArchiveStream.TAKER_BUY_SELL.value,
    "global": ArchiveStream.GLOBAL_ACCOUNT_RATIO.value,
    "funding": DatasetKind.FUNDING_RATES.value,
    "mark": DatasetKind.MARK_PRICE_CANDLES.value,
    "index": DatasetKind.INDEX_PRICE_CANDLES.value,
    "agg": RawStream.AGGREGATE_TRADE.value,
    "agg-live": RawStream.AGGREGATE_TRADE.value,
    "liquidation-live": RawStream.FORCE_ORDER.value,
    "depth-snapshot": RawStream.DEPTH_SNAPSHOT.value,
    "depth-live": RawStream.DEPTH_DIFF.value,
}

_HISTORICALLY_RECOVERABLE_STREAM_LABELS = {
    "oi", "taker", "global", "funding", "mark", "index", "agg",
    # Live aggregate trades have a bounded public REST recovery path. The
    # recovery planner still preserves any portion outside venue retention.
    "agg-live",
}

_REST_STREAM_LABELS = frozenset(
    {"oi", "taker", "global", "funding", "mark", "index", "agg", "depth-snapshot"}
)
_WEBSOCKET_STREAM_LABELS = frozenset(
    {"agg-live", "liquidation-live", "depth-live"}
)


def _heartbeat_stream_key(symbol: str, label: str) -> str:
    """Return the stable heartbeat identity for one configured source probe."""

    stream = _GAP_STREAM_BY_LABEL[label]
    if label == "agg":
        return f"{symbol}:{stream}:REST"
    if label in _WEBSOCKET_STREAM_LABELS:
        return f"{symbol}:{stream}:LIVE"
    return f"{symbol}:{stream}"


def _aggregate_feed_health(
    expected: tuple[str, ...],
    observed: Mapping[str, FeedHealth],
) -> FeedHealth:
    """Fail closed across configured probes instead of masking one with another."""

    if not expected:
        return FeedHealth.UNAVAILABLE
    ranking = {
        FeedHealth.HEALTHY: 0,
        FeedHealth.SOURCE_LIMITED: 1,
        FeedHealth.DEGRADED: 2,
        FeedHealth.STALE: 3,
        FeedHealth.UNAVAILABLE: 4,
        FeedHealth.FAILED: 5,
    }
    return max(
        (observed.get(key, FeedHealth.UNAVAILABLE) for key in expected),
        key=ranking.get,
    )


def _quality_feed_health(value: DataQualityStatus) -> FeedHealth:
    return {
        DataQualityStatus.VALID: FeedHealth.HEALTHY,
        DataQualityStatus.RESYNCED: FeedHealth.DEGRADED,
        DataQualityStatus.PARTIAL: FeedHealth.DEGRADED,
        DataQualityStatus.SOURCE_LIMITED: FeedHealth.SOURCE_LIMITED,
        DataQualityStatus.UNAVAILABLE: FeedHealth.UNAVAILABLE,
    }.get(DataQualityStatus(value), FeedHealth.DEGRADED)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Collector clocks must be timezone-aware.")
    normalized = value.astimezone(timezone.utc)
    # Binance public derivative records use millisecond timestamps. Keep
    # service-created REST boundaries on the same typed contract so a normal
    # system clock cannot fail a live cycle before collection begins.
    return normalized.replace(microsecond=(normalized.microsecond // 1_000) * 1_000)


def _identity(*parts: object, prefix: str) -> str:
    digest = hashlib.sha256("|".join(str(v) for v in parts).encode()).hexdigest()[:24]
    return f"{prefix}-{digest}"


@dataclass(frozen=True)
class ArchiveServiceConfig:
    archive_id: str = "alfred-derivatives-public-v1"
    symbols: tuple[str, ...] = DEFAULT_SYMBOLS
    streams: tuple[str, ...] = DEFAULT_STREAMS
    period: str = "15m"
    mode: CollectorMode = CollectorMode.BOUNDED
    duration_seconds: float | None = 60.0
    live_chunk_seconds: float = 60.0
    max_events_per_chunk: int = 50_000
    queue_capacity: int = 50_000
    batch_size: int = 500
    rest_lookback: timedelta = timedelta(hours=1)
    lease_ttl: timedelta = timedelta(seconds=45)
    heartbeat_interval: timedelta = timedelta(seconds=15)
    cycle_pause_seconds: float = 1.0
    minimum_free_bytes: int = 2_000_000_000
    minimum_free_pct: float = 5.0
    startup_gap_reason: GapReason = GapReason.LOCAL_PROCESS_DOWN

    def __post_init__(self) -> None:
        mode = CollectorMode(self.mode)
        symbols = tuple(normalize_symbol(value) for value in self.symbols)
        if not symbols or any(value not in DEFAULT_SYMBOLS for value in symbols):
            raise ValueError("Phase 4C supports BTCUSDT, ETHUSDT and SOLUSDT only.")
        if not self.streams or any(value not in DEFAULT_STREAMS for value in self.streams):
            raise ValueError("Unsupported archive stream.")
        if mode is CollectorMode.CONTINUOUS and self.duration_seconds is not None:
            raise ValueError("Continuous mode has no duration; it stops explicitly.")
        if mode is CollectorMode.BOUNDED and (
            self.duration_seconds is None or self.duration_seconds <= 0
        ):
            raise ValueError("Bounded mode requires a positive duration.")
        if min(self.live_chunk_seconds, self.cycle_pause_seconds) < 0:
            raise ValueError("Collector timing values cannot be negative.")
        if self.live_chunk_seconds <= 0:
            raise ValueError("live_chunk_seconds must be positive.")
        if min(self.max_events_per_chunk, self.queue_capacity, self.batch_size) <= 0:
            raise ValueError("Queue, event and batch limits must be positive.")
        if self.batch_size > self.queue_capacity:
            raise ValueError("batch_size cannot exceed queue_capacity.")
        if self.lease_ttl <= self.heartbeat_interval:
            raise ValueError("Lease TTL must exceed the heartbeat interval.")
        object.__setattr__(self, "symbols", symbols)
        object.__setattr__(self, "mode", mode)
        object.__setattr__(
            self, "startup_gap_reason", GapReason(self.startup_gap_reason)
        )


@dataclass(frozen=True)
class CycleCollectionResult:
    started_at: datetime
    ended_at: datetime
    last_successful_timestamps: Mapping[str, str] = field(default_factory=dict)
    last_oi_observation: Mapping[str, str] = field(default_factory=dict)
    last_taker_observation: Mapping[str, str] = field(default_factory=dict)
    last_aggregate_trade_ids: Mapping[str, int] = field(default_factory=dict)
    orderbook_sequences: Mapping[str, int] = field(default_factory=dict)
    partition_state: Mapping[str, str] = field(default_factory=dict)
    last_events: Mapping[str, str] = field(default_factory=dict)
    events_received: int = 0
    events_written: int = 0
    events_dropped: int = 0
    reconnects: int = 0
    resyncs: int = 0
    gap_count: int = 0
    queue_peak_size: int = 0
    receive_latency_ms: float | None = None
    write_latency_ms: float | None = None
    stream_health: Mapping[str, FeedHealth] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "started_at", _utc(self.started_at))
        object.__setattr__(self, "ended_at", _utc(self.ended_at))
        if self.ended_at < self.started_at:
            raise ValueError("Cycle end cannot precede start.")
        object.__setattr__(
            self,
            "stream_health",
            {key: FeedHealth(value) for key, value in self.stream_health.items()},
        )


@dataclass(frozen=True)
class ServiceRunResult:
    collector_id: str
    mode: CollectorMode
    started_at: datetime
    ended_at: datetime
    cycles_completed: int
    shutdown_reason: str
    events_received: int
    events_written: int
    events_dropped: int


class ArchiveWatchdog:
    """Deterministic operational checks; it never fabricates missing records."""

    def __init__(
        self,
        *,
        stale_after: timedelta = timedelta(minutes=30),
        queue_warning_pct: float = 80.0,
        receive_latency_warning_ms: float = 5_000.0,
        retry_warning_count: int = 3,
        resync_warning_count: int = 3,
        funding_settlement_cadence: timedelta = timedelta(hours=8),
    ) -> None:
        if stale_after <= timedelta(0):
            raise ValueError("stale_after must be positive.")
        if funding_settlement_cadence <= timedelta(0):
            raise ValueError("funding_settlement_cadence must be positive.")
        self.stale_after = stale_after
        self.funding_settlement_cadence = funding_settlement_cadence
        self.queue_warning_pct = queue_warning_pct
        self.receive_latency_warning_ms = receive_latency_warning_ms
        self.retry_warning_count = retry_warning_count
        self.resync_warning_count = resync_warning_count

    def evaluate(
        self,
        heartbeat: CollectorHeartbeat,
        *,
        now: datetime,
        depth_expected: bool = False,
        orderbook_states: Mapping[str, BookSyncState] | None = None,
        resync_count: int = 0,
        expected_streams: tuple[str, ...] | None = None,
    ) -> tuple[tuple[str, AlertSeverity, str], ...]:
        alerts: list[tuple[str, AlertSeverity, str]] = []
        expected = tuple(expected_streams or heartbeat.stream_health)
        if expected:
            for stream_key in expected:
                health = heartbeat.stream_health.get(
                    stream_key, FeedHealth.UNAVAILABLE
                )
                if health in {FeedHealth.UNAVAILABLE, FeedHealth.FAILED}:
                    alerts.append((
                        "SOURCE_UNAVAILABLE",
                        AlertSeverity.ERROR,
                        f"{stream_key} probe is {health.value}.",
                    ))
                health_declares_stale = health is FeedHealth.STALE
                if health_declares_stale:
                    alerts.append((
                        "SOURCE_STALE",
                        AlertSeverity.ERROR,
                        f"{stream_key} probe is STALE.",
                    ))
                timestamp = heartbeat.last_events.get(stream_key)
                # Realized perpetual funding is an event-time stream, not a
                # continuously ticking quote.  Binance USDT-M contracts
                # normally settle no less often than every eight hours (and
                # may temporarily settle more often).  Treat the latest
                # durable event/checkpoint as fresh for one maximum standard
                # cadence plus the ordinary watchdog grace period.  This
                # avoids declaring a healthy public source stale between
                # settlements without inventing a future funding rate or
                # weakening fail-closed probe-health checks.
                stream_stale_after = self.stale_after
                if DatasetKind.FUNDING_RATES.value in stream_key.split(":"):
                    stream_stale_after += self.funding_settlement_cadence
                if not health_declares_stale and timestamp is not None and (
                    datetime.fromisoformat(timestamp).astimezone(timezone.utc)
                    < _utc(now) - stream_stale_after
                ):
                    alerts.append((
                        "SOURCE_STALE",
                        AlertSeverity.ERROR,
                        f"{stream_key} has no fresh durable event.",
                    ))
        else:
            # Backward-compatible evaluation of legacy heartbeat rows which
            # predate per-stream probe health.
            latest = tuple(
                datetime.fromisoformat(value).astimezone(timezone.utc)
                for value in heartbeat.last_events.values()
            )
            if latest and max(latest) < _utc(now) - self.stale_after:
                alerts.append((
                    "SOURCE_STALE", AlertSeverity.ERROR,
                    "No source has produced a fresh durable event.",
                ))
        if heartbeat.websocket_health in {FeedHealth.FAILED, FeedHealth.STALE}:
            alerts.append(("WEBSOCKET_UNHEALTHY", AlertSeverity.ERROR, heartbeat.websocket_health.value))
        if heartbeat.storage_health is not FeedHealth.HEALTHY:
            alerts.append(("STORAGE_UNHEALTHY", AlertSeverity.ERROR, heartbeat.storage_health.value))
        if heartbeat.queue_capacity and 100 * heartbeat.queue_size / heartbeat.queue_capacity >= self.queue_warning_pct:
            alerts.append(("QUEUE_PRESSURE", AlertSeverity.WARNING, "Collector queue utilization is high."))
        if heartbeat.dropped_events:
            alerts.append(("EVENTS_DROPPED", AlertSeverity.CRITICAL, "Backpressure dropped events; a gap was recorded."))
        if heartbeat.retry_count >= self.retry_warning_count:
            alerts.append(("HIGH_RETRY_COUNT", AlertSeverity.WARNING, "Collector retry count is elevated."))
        if heartbeat.receive_latency_ms is not None and heartbeat.receive_latency_ms >= self.receive_latency_warning_ms:
            alerts.append(("RECEIVE_LATENCY_HIGH", AlertSeverity.WARNING, "Receive latency exceeded policy."))
        if depth_expected:
            depth_keys = tuple(
                key for key in expected if ":DEPTH_DIFF" in key
            ) or tuple(
                key for key in heartbeat.last_events if ":DEPTH_DIFF" in key
            )
            if not depth_keys:
                alerts.append((
                    "DEPTH_STALE", AlertSeverity.ERROR,
                    "No durable depth source has been probed.",
                ))
            for depth_key in depth_keys:
                value = heartbeat.last_events.get(depth_key)
                if value is None or (
                    datetime.fromisoformat(value).astimezone(timezone.utc)
                    < _utc(now) - self.stale_after
                ):
                    alerts.append((
                        "DEPTH_STALE", AlertSeverity.ERROR,
                        f"{depth_key} has no fresh durable depth update.",
                    ))
            invalid = tuple(
                symbol for symbol, state in (orderbook_states or {}).items()
                if state is not BookSyncState.SYNCHRONIZED
            )
            if invalid:
                alerts.append((
                    "ORDERBOOK_INVALID", AlertSeverity.ERROR,
                    "Local order book is invalid for " + ", ".join(sorted(invalid)),
                ))
            if resync_count >= self.resync_warning_count:
                alerts.append((
                    "ORDERBOOK_REPEATED_RESYNC", AlertSeverity.WARNING,
                    f"Order-book resync count {resync_count} reached the warning threshold.",
                ))
        return tuple(alerts)


CycleRunner = Callable[[CollectorCheckpoint | None], CycleCollectionResult]


class ContinuousDerivativesArchiveService:
    """Lease-protected foreground service built from bounded public sessions."""

    def __init__(
        self,
        *,
        config: ArchiveServiceConfig,
        operations: ArchiveOperationsStore,
        low_store: DerivativesArchiveStore,
        raw_archive: ParquetRawArchive,
        historical: DerivativesHistoricalDataService | None = None,
        collector_id: str | None = None,
        cycle_runner: CycleRunner | None = None,
        connection_factory=default_websocket_connection_factory,
        clock=utc_now,
        monotonic=time.monotonic,
        wait: Callable[[float], bool] | None = None,
        logger: StructuredOperationalLogger | None = None,
        watchdog: ArchiveWatchdog | None = None,
    ) -> None:
        self.config = config
        self.operations = operations
        self.low_store = low_store
        self.raw_archive = raw_archive
        self.historical = historical
        self.collector_id = collector_id or f"collector-{uuid.uuid4()}"
        self.clock = clock
        self.monotonic = monotonic
        self.connection_factory = connection_factory
        self.logger = logger or StructuredOperationalLogger()
        self.watchdog = watchdog or ArchiveWatchdog()
        self._stop = threading.Event()
        self._wait = wait or self._stop.wait
        self._cycle_runner = cycle_runner or self._default_cycle
        self._orderbooks = {symbol: LocalOrderBook(symbol) for symbol in config.symbols}
        self._live_session_lock = threading.Lock()
        self._active_collectors_lock = threading.Lock()
        self._active_collectors: set[BoundedPublicStreamCollector] = set()
        self._last_live_session_end: dict[tuple[str, RawStream], datetime] = {}
        self._last_checkpoint: CollectorCheckpoint | None = None
        self._last_heartbeat: CollectorHeartbeat | None = None
        if any(
            stream in self.config.streams for stream in ("funding", "mark", "index")
        ) and self.historical is None:
            raise ValueError(
                "Funding/mark/index archive streams require the Phase 4A historical store."
            )

    def request_stop(self, reason: str = "STOP_REQUESTED") -> None:
        self._shutdown_reason = reason
        self._stop.set()
        # A persisted stop used to be observed only between complete live
        # chunks. Close active public sockets cooperatively so shutdown can
        # flush the accepted bounded buffer and release the archive lease
        # promptly. No process is killed and no authenticated connection is
        # involved.
        with self._active_collectors_lock:
            active = tuple(self._active_collectors)
        for collector in active:
            collector.stop()

    def run(self) -> ServiceRunResult:
        started = _utc(self.clock())
        start_tick = self.monotonic()
        self._shutdown_reason = "MODE_COMPLETE"
        # Sub-second expiry windows are not dependable across OS schedulers and
        # SQLite fsync latency.  Production uses 45 seconds; the one-second
        # floor only affects deliberately tiny test/development settings.
        steady_lease_ttl = max(
            self.config.lease_ttl,
            self.config.heartbeat_interval * 5,
            timedelta(seconds=1),
        )
        # The first import/index audit can briefly hold the Python runtime on a
        # cold machine.  Use a bounded bootstrap lease for that startup phase,
        # then revert to the configured TTL before collection begins.
        bootstrap_lease_ttl = max(steady_lease_ttl, timedelta(seconds=5))
        lease = self.operations.acquire_lease(
            self.config.archive_id,
            self.collector_id,
            ttl=bootstrap_lease_ttl,
            now=started,
        )
        checkpoint: CollectorCheckpoint | None = None
        previous_handlers: Mapping[object, object] = {}
        keeper_stop = threading.Event()
        startup_complete = threading.Event()
        keeper_errors: list[Exception] = []
        keeper_thread: threading.Thread | None = None
        cycles = received = written = dropped = 0
        try:
            checkpoint = self.operations.load_checkpoint(self.config.archive_id)
            self._last_checkpoint = checkpoint
            self.operations.clear_stop_request(self.config.archive_id)
            # Any time with no collector process is real missing high-frequency
            # coverage, even after a clean/manual stop. A stale lease adds
            # crash evidence but is not required for downtime accounting.
            self._record_startup_downtime(
                checkpoint, lease.stale_owner_recovered, started
            )
            # Establish the lease keeper before any full disk scan. Startup
            # feed health remains explicitly UNAVAILABLE until a cycle proves
            # otherwise; storage is checked by the first cycle heartbeat.
            self._write_heartbeat(
                CollectorStatus.STARTING, checkpoint, check_storage=False
            )
            keeper_thread = threading.Thread(
                target=self._keep_lease_alive,
                args=(
                    keeper_stop,
                    startup_complete,
                    steady_lease_ttl,
                    bootstrap_lease_ttl,
                    keeper_errors,
                ),
                name=f"{self.collector_id}-lease-keeper",
                daemon=True,
            )
            keeper_thread.start()
            self._startup_partition_audit()
            checkpoint = self._reconcile_checkpoint_from_raw(checkpoint, started)
            self._last_checkpoint = checkpoint
            startup_complete.set()
            previous_handlers = self._install_signal_handlers()
            while not self._stop.is_set():
                if keeper_errors:
                    raise keeper_errors[0]
                if self.operations.stop_requested(self.config.archive_id):
                    self.request_stop("PERSISTED_STOP_REQUEST")
                    break
                cycle = self._cycle_runner(checkpoint)
                if keeper_errors:
                    raise keeper_errors[0]
                cycles += 1
                received += cycle.events_received
                written += cycle.events_written
                dropped += cycle.events_dropped
                checkpoint = self._checkpoint_from_cycle(cycle, None)
                self.operations.save_checkpoint(checkpoint)
                self._update_operational_views(cycle, checkpoint)
                self._last_checkpoint = checkpoint
                heartbeat = self._write_heartbeat(CollectorStatus.RUNNING, checkpoint, cycle)
                self._emit_watchdog_alerts(heartbeat, cycle.ended_at, cycle)
                if self.config.mode is CollectorMode.ONCE:
                    break
                if self.config.mode is CollectorMode.BOUNDED:
                    assert self.config.duration_seconds is not None
                    if self.monotonic() - start_tick >= self.config.duration_seconds:
                        self._shutdown_reason = "BOUNDED_DURATION_COMPLETE"
                        break
                self._wait(min(self.config.cycle_pause_seconds, 5.0))
        except KeyboardInterrupt:
            self.request_stop("KEYBOARD_INTERRUPT")
        except Exception as exc:
            self._shutdown_reason = f"UNEXPECTED_EXIT:{type(exc).__name__}"
            self._write_heartbeat(CollectorStatus.FAILED, checkpoint)
            self._alert("UNEXPECTED_COLLECTOR_EXIT", AlertSeverity.CRITICAL, str(exc))
            raise
        finally:
            startup_complete.set()
            keeper_stop.set()
            if keeper_thread is not None:
                keeper_thread.join(timeout=max(1.0, self.config.heartbeat_interval.total_seconds()))
            ended = _utc(self.clock())
            final = self._checkpoint_with_shutdown(checkpoint, ended, self._shutdown_reason)
            try:
                self.operations.save_checkpoint(final)
                self._write_heartbeat(CollectorStatus.STOPPING, final)
            finally:
                try:
                    self.operations.release_lease(self.config.archive_id, self.collector_id)
                    self._write_heartbeat(CollectorStatus.STOPPED, final)
                    self.operations.clear_stop_request(self.config.archive_id)
                finally:
                    self._restore_signal_handlers(previous_handlers)
                    if not self._shutdown_reason.startswith("UNEXPECTED_EXIT:"):
                        # One persisted lifecycle event per normal run makes a
                        # clean/manual stop observable without a heartbeat or
                        # watchdog loop repeatedly emitting the same notice.
                        self._alert(
                            "COLLECTOR_STOPPED",
                            AlertSeverity.INFO,
                            f"{self._shutdown_reason}; cycles={cycles}",
                        )
                    else:
                        self.logger.emit(
                            event="COLLECTOR_STOPPED",
                            collector_id=self.collector_id,
                            details={
                                "reason": self._shutdown_reason,
                                "cycles": cycles,
                            },
                        )
        return ServiceRunResult(
            self.collector_id, self.config.mode, started, ended, cycles,
            self._shutdown_reason, received, written, dropped,
        )

    def _keep_lease_alive(
        self,
        stop: threading.Event,
        startup_complete: threading.Event,
        steady_ttl: timedelta,
        bootstrap_ttl: timedelta,
        errors: list[Exception],
    ) -> None:
        """Renew ownership during slow REST/audit cycles.

        This thread owns no collection work.  A renewal failure stops the main
        loop and is re-raised after the bounded cycle returns, preventing a
        collector that lost ownership from continuing to commit future cycles.
        """

        interval = max(0.01, self.config.heartbeat_interval.total_seconds())
        # Renew immediately when the keeper starts.  Waiting one full interval
        # before the first renewal creates an avoidable expiry window during
        # startup audits on slower disks (and with deliberately short test
        # leases).  Subsequent renewals retain the configured cadence.
        while not stop.is_set():
            try:
                self.operations.renew_lease(
                    self.config.archive_id,
                    self.collector_id,
                    ttl=(
                        steady_ttl
                        if startup_complete.is_set()
                        else bootstrap_ttl
                    ),
                    now=_utc(self.clock()),
                )
                # Lease maintenance must stay lightweight enough that the
                # heartbeat work itself cannot consume the lease TTL. Full
                # disk/SQLite health is checked by normal cycle heartbeats.
                self._write_heartbeat(
                    CollectorStatus.RUNNING,
                    self._last_checkpoint,
                    check_storage=False,
                )
            except Exception as exc:
                errors.append(exc)
                self._stop.set()
                return
            if stop.wait(interval):
                return

    def _default_cycle(self, checkpoint: CollectorCheckpoint | None) -> CycleCollectionResult:
        started = _utc(self.clock())
        last_success = dict(checkpoint.last_successful_timestamps) if checkpoint else {}
        last_oi = dict(checkpoint.last_oi_observation) if checkpoint else {}
        last_taker = dict(checkpoint.last_taker_observation) if checkpoint else {}
        last_agg = dict(checkpoint.last_aggregate_trade_ids) if checkpoint else {}
        book_sequences = dict(checkpoint.orderbook_sequences) if checkpoint else {}
        partitions = dict(checkpoint.partition_state) if checkpoint else {}
        last_events: dict[str, str] = {}
        received = written = dropped = reconnects = resyncs = gaps = queue_peak = 0
        receive_latencies: list[float] = []
        write_latencies: list[float] = []
        stream_health: dict[str, FeedHealth] = {}
        low_job = DerivativesArchiveJob(self.low_store)
        low_map = {
            "oi": ArchiveStream.OPEN_INTEREST_HISTORY,
            "taker": ArchiveStream.TAKER_BUY_SELL,
            "global": ArchiveStream.GLOBAL_ACCOUNT_RATIO,
        }

        def collect_live_jobs() -> None:
            """Collect bounded WebSocket windows before historical REST work.

            A stale REST cursor can require many paginated requests and rate
            limiter waits.  Live capture must not wait behind that recovery;
            each bounded session writes its immutable raw evidence before the
            slower historical phase continues.
            """

            nonlocal received, written, dropped, reconnects, resyncs, gaps, queue_peak
            live_map = {
                "agg-live": PublicStreamKind.AGG_TRADE,
                "liquidation-live": PublicStreamKind.FORCE_ORDER,
                "depth-live": PublicStreamKind.DIFF_DEPTH,
            }
            jobs = [
                (symbol, kind)
                for symbol in self.config.symbols
                for label, kind in live_map.items()
                if label in self.config.streams
            ]
            if not jobs:
                return
            with ThreadPoolExecutor(
                max_workers=len(jobs), thread_name_prefix="alfred-archive"
            ) as pool:
                futures = {
                    pool.submit(self._collect_live, symbol, kind): (symbol, kind)
                    for symbol, kind in jobs
                }
                for future in as_completed(futures):
                    manifest, values = future.result()
                    key = f"{manifest.symbol}:{manifest.stream.value}:LIVE"
                    partitions[key] = manifest.dataset_id
                    stream_health[key] = (
                        FeedHealth.DEGRADED
                        if values["gaps"] or values["dropped"]
                        else _quality_feed_health(manifest.quality_status)
                    )
                    received += values["received"]
                    written += int(values["written"])
                    dropped += values["dropped"]
                    reconnects += values["reconnects"]
                    resyncs += int(values.get("resyncs", 0))
                    gaps += values["gaps"]
                    queue_peak = max(queue_peak, int(values["queue_peak_size"]))
                    if values.get("receive_latency_ms") is not None:
                        receive_latencies.append(float(values["receive_latency_ms"]))
                    if values.get("write_latency_ms") is not None:
                        write_latencies.append(float(values["write_latency_ms"]))
                    if values.get("last_event"):
                        last_events[key] = str(values["last_event"])
                    if (
                        manifest.stream is RawStream.AGGREGATE_TRADE
                        and values.get("last_sequence") is not None
                    ):
                        last_agg[manifest.symbol] = int(values["last_sequence"])
                    if (
                        manifest.stream is RawStream.DEPTH_DIFF
                        and self._orderbooks[manifest.symbol].last_update_id is not None
                    ):
                        book_sequences[manifest.symbol] = self._orderbooks[
                            manifest.symbol
                        ].last_update_id
                    if values.get("snapshot_dataset_id"):
                        partitions[
                            f"{manifest.symbol}:{RawStream.DEPTH_SNAPSHOT.value}"
                        ] = str(values["snapshot_dataset_id"])

        collect_live_jobs()
        now = _utc(self.clock())
        low_interval = timeframe_delta(self.config.period)
        low_interval_seconds = int(low_interval.total_seconds())
        low_completed_end = datetime.fromtimestamp(
            int(now.timestamp()) // low_interval_seconds * low_interval_seconds,
            tz=timezone.utc,
        )
        for symbol in self.config.symbols:
            for label, stream in low_map.items():
                if label not in self.config.streams:
                    continue
                key = f"{symbol}:{stream.value}"
                cursor = last_success.get(key)
                if cursor:
                    cursor_time = datetime.fromisoformat(cursor).astimezone(
                        timezone.utc
                    )
                    aligned_cursor = datetime.fromtimestamp(
                        int(cursor_time.timestamp())
                        // low_interval_seconds
                        * low_interval_seconds,
                        tz=timezone.utc,
                    )
                    # Re-read at least the preceding completed interval.  This
                    # catches a source row that was published just after an
                    # earlier poll without treating wall-clock poll time as
                    # evidence that the interval itself was covered.
                    start = aligned_cursor - low_interval
                else:
                    lookback_start = low_completed_end - self.config.rest_lookback
                    start = datetime.fromtimestamp(
                        int(lookback_start.timestamp())
                        // low_interval_seconds
                        * low_interval_seconds,
                        tz=timezone.utc,
                    )
                # Recovery is deliberately bounded per cycle.  Older outage
                # evidence remains open rather than allowing a stale cursor
                # to turn an always-on cycle into an unbounded REST backfill.
                start = max(start, low_completed_end - self.config.rest_lookback)
                if start >= low_completed_end:
                    continue
                result = low_job.run(
                    symbol=symbol, stream=stream, period=self.config.period,
                    start=start, end=low_completed_end,
                )
                stream_health[key] = (
                    _quality_feed_health(result.run.quality_status)
                    if result.run.quality_status is DataQualityStatus.PARTIAL
                    else {
                        ArchiveRunStatus.COMPLETE: FeedHealth.HEALTHY,
                        ArchiveRunStatus.SOURCE_LIMITED: FeedHealth.SOURCE_LIMITED,
                        ArchiveRunStatus.UNAVAILABLE: FeedHealth.UNAVAILABLE,
                    }.get(result.run.status, FeedHealth.DEGRADED)
                )
                # An exact repeated overlap is an idempotent archive replay,
                # not another source receive or durable write.
                if not result.idempotent_replay:
                    written += result.run.row_count
                    received += result.run.row_count
                if result.records:
                    value = result.records[-1].timestamp.isoformat()
                    last_events[key] = value
                    if stream is ArchiveStream.OPEN_INTEREST_HISTORY:
                        last_oi[symbol] = value
                    if stream is ArchiveStream.TAKER_BUY_SELL:
                        last_taker[symbol] = value
                coverage_start = result.run.effective_start or start
                coverage_end = result.run.effective_end or low_completed_end
                proven_coverage = (
                    (
                        result.run.quality_status is DataQualityStatus.VALID
                        or (
                            result.run.quality_status
                            is DataQualityStatus.SOURCE_LIMITED
                            and result.run.row_count > 0
                        )
                    )
                    and result.run.effective_end is not None
                )
                if proven_coverage:
                    # The cursor is a completed source boundary, never the
                    # collector's wall clock.  SOURCE_LIMITED may advance only
                    # through the effective range the public source proved.
                    proven_end = min(result.run.effective_end, low_completed_end)
                    last_success[key] = proven_end.isoformat()
                self._resolve_backfilled_gaps(
                    symbol, stream.value, coverage_start, coverage_end,
                    complete=proven_coverage,
                )
                self._expire_retention_limited_gaps(
                    symbol,
                    stream.value,
                    retention_floor=now - timedelta(days=BINANCE_RESEARCH_RETENTION_DAYS),
                    checked_at=now,
                )
            reference_counts, reference_events = self._collect_reference_datasets(
                symbol,
                now=now,
                last_success=last_success,
                partitions=partitions,
                stream_health=stream_health,
            )
            received += reference_counts
            written += reference_counts
            last_events.update(reference_events)
            if "agg" in self.config.streams:
                key = f"{symbol}:{RawStream.AGGREGATE_TRADE.value}:REST"
                # The preceding low-frequency requests can take several
                # seconds.  Use a fresh clock sample for the retention floor
                # and range end; otherwise a request computed from the cycle's
                # initial timestamp can cross Binance's strict 48-hour REST
                # boundary before the HTTP request is made.
                aggregate_now = _utc(self.clock())
                cursor = last_success.get(key)
                start = (
                    datetime.fromisoformat(cursor).astimezone(timezone.utc)
                    if cursor else aggregate_now - min(self.config.rest_lookback, timedelta(hours=48))
                )
                start = max(
                    start,
                    aggregate_now - BINANCE_AGGREGATE_TRADE_REST_RETENTION
                    + timedelta(seconds=1),
                )
                # Manifest/index inspection and REST recovery are bounded so
                # a stale checkpoint cannot materialize up to 48 hours of
                # aggregate trades in one Python process. Normal near-real-time
                # polling keeps its existing range; larger backlogs advance in
                # one-lookback chunks across successive cycles.
                aggregate_now = _utc(self.clock())
                start = max(
                    start,
                    aggregate_now - BINANCE_AGGREGATE_TRADE_REST_RETENTION
                    + timedelta(seconds=1),
                )
                request_end = aggregate_now
                if aggregate_now - start > self.config.rest_lookback + timedelta(minutes=5):
                    request_end = min(
                        aggregate_now,
                        start + self.config.rest_lookback,
                    )
                known_sequences = self._known_aggregate_sequences(
                    symbol, start=start, end=request_end
                )
                # Index inspection may take long enough for a request sitting
                # on Binance's strict 48-hour boundary to age out. Re-sample
                # immediately before the REST fetch and clip away only history
                # that is no longer publicly recoverable.
                request_now = _utc(self.clock())
                fresh_floor = (
                    request_now
                    - BINANCE_AGGREGATE_TRADE_REST_RETENTION
                    + timedelta(seconds=1)
                )
                if start < fresh_floor:
                    start = fresh_floor
                    known_sequences = self._known_aggregate_sequences(
                        symbol, start=start, end=request_end
                    )
                aggregate_now = request_now
                manifest = archive_aggregate_trades(
                    self.raw_archive, symbol=symbol, start=start, end=request_end,
                    dataset_version=PHASE4C_RAW_ARCHIVE_DATASET_VERSION,
                    excluded_sequences=known_sequences,
                )
                partitions[key] = manifest.dataset_id
                stream_health[key] = (
                    FeedHealth.HEALTHY
                    if manifest.historical_coverage_reason
                    == "PUBLIC_RANGE_ALREADY_PRESENT_IN_RAW_ARCHIVE"
                    else _quality_feed_health(manifest.quality_status)
                )
                written += manifest.row_count
                received += manifest.row_count
                if manifest.row_count:
                    self._audit_committed_manifest(manifest)
                    events = self.raw_archive.replay(manifest)
                    if events[-1].sequence is not None:
                        last_agg[symbol] = events[-1].sequence
                    last_events[key] = events[-1].event_time.isoformat()
                last_success[key] = request_end.isoformat()
                self._resolve_backfilled_gaps(
                    symbol, RawStream.AGGREGATE_TRADE.value, start, request_end,
                    complete=(
                        manifest.requested_start == start
                        and manifest.requested_end == request_end
                    ),
                )
                self._expire_retention_limited_gaps(
                    symbol,
                    RawStream.AGGREGATE_TRADE.value,
                    retention_floor=aggregate_now - BINANCE_AGGREGATE_TRADE_REST_RETENTION,
                    checked_at=aggregate_now,
                )
            if (
                "depth-snapshot" in self.config.streams
                and "depth-live" not in self.config.streams
            ):
                key = f"{symbol}:{RawStream.DEPTH_SNAPSHOT.value}"
                try:
                    snapshot_event = fetch_depth_snapshot_event(
                        symbol=symbol,
                        clock=lambda: _utc(self.clock()),
                    )
                except Exception as exc:
                    self._record_depth_snapshot_source_failure(
                        symbol,
                        exc,
                        phase="DEPTH_SNAPSHOT_FETCH_OR_VALIDATION",
                    )
                    raise
                try:
                    manifest = write_depth_snapshot_event(
                        self.raw_archive,
                        event=snapshot_event,
                        dataset_version=PHASE4C_RAW_ARCHIVE_DATASET_VERSION,
                    )
                    self._audit_committed_manifest(manifest)
                    events = self.raw_archive.replay(manifest)
                    if not events:
                        raise RuntimeError(
                            "A depth snapshot contained no durable event."
                        )
                    event = events[0]
                    snapshot = parse_binance_depth_snapshot(
                        event.payload,
                        symbol=symbol,
                        received_time=event.received_time,
                        stored_time=event.stored_time,
                    )
                except Exception as exc:
                    self._record_depth_snapshot_storage_failure(
                        symbol,
                        exc,
                        phase="DEPTH_SNAPSHOT_WRITE_REPLAY_OR_INTEGRITY",
                    )
                    raise
                partitions[f"{symbol}:{RawStream.DEPTH_SNAPSHOT.value}"] = manifest.dataset_id
                last_events[key] = event.event_time.isoformat()
                stream_health[key] = _quality_feed_health(
                    manifest.quality_status
                )
                result = self._orderbooks[symbol].apply_snapshot(snapshot)
                resyncs += int(result.quality_status is DataQualityStatus.RESYNCED)
                if self._orderbooks[symbol].last_update_id is not None:
                    book_sequences[symbol] = self._orderbooks[symbol].last_update_id

        ended = _utc(self.clock())
        if dropped:
            gaps += 1
        return CycleCollectionResult(
            started, ended, last_success, last_oi, last_taker, last_agg,
            book_sequences, partitions, last_events, received, written,
            dropped, reconnects, resyncs, gaps, queue_peak,
            (None if not receive_latencies else max(receive_latencies)),
            (None if not write_latencies else max(write_latencies)),
            stream_health,
        )

    def _collect_reference_datasets(
        self,
        symbol: str,
        *,
        now: datetime,
        last_success: dict[str, str],
        partitions: dict[str, str],
        stream_health: dict[str, FeedHealth] | None = None,
    ) -> tuple[int, dict[str, str]]:
        """Archive completed mark/index bars and realized funding ranges.

        These reuse the immutable Phase 4A store and contracts.  They are kept
        separate from Phase 4B low-frequency research tables, and future
        realized funding never enters decision-time features here.
        """

        if self.historical is None:
            return 0, {}
        rows = 0
        events: dict[str, str] = {}
        interval = timeframe_delta(self.config.period)
        seconds = int(interval.total_seconds())
        completed_end = datetime.fromtimestamp(
            int(now.timestamp()) // seconds * seconds,
            tz=timezone.utc,
        )
        for label, getter in (
            ("mark", self.historical.get_mark_price_candle_dataset),
            ("index", self.historical.get_index_price_candle_dataset),
        ):
            if label not in self.config.streams:
                continue
            key = f"{symbol}:{label.upper()}_PRICE_CANDLES"
            cursor = last_success.get(key)
            start = (
                datetime.fromisoformat(cursor).astimezone(timezone.utc)
                if cursor else completed_end - self.config.rest_lookback
            )
            stream_name = f"{label.upper()}_PRICE_CANDLES"
            recoverable_gaps = tuple(
                gap for gap in self.operations.gaps(
                    symbol=symbol, stream=stream_name, unresolved_only=True
                )
                if gap.recoverable
            )
            if recoverable_gaps:
                # A prior run may have advanced its checkpoint after archiving
                # only the first part of a downtime interval.  Re-open the
                # request at the oldest unresolved boundary so recovery is
                # proven by one explicit, complete public range rather than
                # inferred from disjoint checkpoints.
                start = min(start, *(gap.start_time for gap in recoverable_gaps))
            # Keep each candle recovery request bounded to this cycle's
            # lookback.  The gap remains explicit when its older portion is
            # outside the current recovery budget.
            start = max(start, completed_end - self.config.rest_lookback)
            if start >= completed_end:
                continue
            dataset = getter(symbol, self.config.period, start, completed_end)
            if stream_health is not None:
                stream_health[key] = _quality_feed_health(
                    getattr(
                        dataset.metadata,
                        "quality_status",
                        DataQualityStatus.VALID,
                    )
                )
            rows += dataset.metadata.row_count
            partitions[key] = dataset.metadata.dataset_id
            last_success[key] = completed_end.isoformat()
            if dataset.records:
                events[key] = dataset.records[-1].close_time.isoformat()
            self._resolve_backfilled_gaps(
                symbol, stream_name,
                # The public endpoint can only return completed candles.  A
                # restart inside the current candle is nevertheless fully
                # covered once every candle that could exist at ``now`` has
                # been fetched.  Using ``now`` as the recovery boundary keeps
                # the final partial-candle interval from becoming an
                # impossible-to-close operational gap on the next cycle.
                start, now, complete=True,
            )

        if "funding" in self.config.streams:
            key = f"{symbol}:FUNDING_RATES"
            # Realized funding is sparse (normally hours apart).  A service
            # cycle may run every few seconds, so using ``now`` in the dataset
            # identity would create thousands of unique empty micro-ranges.
            # Poll one stable standard funding boundary at a time and overlap
            # the preceding boundary.  If Binance temporarily uses a shorter
            # funding interval, the bounded historical request still returns
            # every event inside the eight-hour range; collection is delayed,
            # not skipped, and no future rate enters the archive early.
            funding_poll_interval = timedelta(hours=8)
            funding_overlap = timedelta(hours=8)
            funding_poll_seconds = int(funding_poll_interval.total_seconds())
            funding_boundary = datetime.fromtimestamp(
                int(now.timestamp())
                // funding_poll_seconds
                * funding_poll_seconds,
                tz=timezone.utc,
            )
            # Venue timestamps may settle up to one second off the nominal UTC
            # grid.  The half-open request therefore ends 1.001 seconds after
            # the boundary so all source timestamps accepted by the funding
            # validator are included.
            boundary_epsilon = timedelta(seconds=1, milliseconds=1)
            if funding_boundary + boundary_epsilon > now:
                funding_boundary -= funding_poll_interval
            funding_end = funding_boundary + boundary_epsilon
            cursor = last_success.get(key)
            if cursor:
                cursor_time = datetime.fromisoformat(cursor).astimezone(timezone.utc)
                cursor_boundary = datetime.fromtimestamp(
                    int(cursor_time.timestamp())
                    // funding_poll_seconds
                    * funding_poll_seconds,
                    tz=timezone.utc,
                )
                start = cursor_boundary - funding_overlap
            else:
                start = funding_boundary - max(
                    self.config.rest_lookback, funding_overlap
                )
            recoverable_gaps = tuple(
                gap for gap in self.operations.gaps(
                    symbol=symbol,
                    stream=DatasetKind.FUNDING_RATES.value,
                    unresolved_only=True,
                )
                if gap.recoverable
            )
            if recoverable_gaps:
                start = min(start, *(gap.start_time for gap in recoverable_gaps))
                # Normal polling deliberately uses stable eight-hour
                # boundaries so an always-on service does not persist a new
                # empty dataset every few seconds.  Startup recovery is a
                # different operation: the exact downtime interval must be
                # queried through its end before it can be called recovered.
                # Extending this one request to the latest elapsed gap end is
                # bounded by ``now`` and asks Binance for historical realized
                # events only.  An empty tail is therefore source evidence of
                # no settled funding event in that interval, not fabricated
                # coverage and not a future-funding feature.
                funding_end = max(
                    funding_end,
                    min(now, max(gap.end_time for gap in recoverable_gaps)),
                )
            if (cursor is None or cursor_time < funding_end) and start < funding_end:
                dataset = self.historical.get_funding_rate_dataset(
                    symbol, start, funding_end
                )
                if stream_health is not None:
                    stream_health[key] = _quality_feed_health(
                        getattr(
                            dataset.metadata,
                            "quality_status",
                            DataQualityStatus.VALID,
                        )
                    )
                rows += dataset.metadata.row_count
                partitions[key] = dataset.metadata.dataset_id
                last_success[key] = funding_end.isoformat()
                if dataset.records:
                    events[key] = dataset.records[-1].funding_time.isoformat()
                self._resolve_backfilled_gaps(
                    symbol, DatasetKind.FUNDING_RATES.value,
                    start, funding_end, complete=True,
                )
        return rows, events

    def _record_depth_snapshot_source_failure(
        self,
        symbol: str,
        exc: Exception,
        *,
        phase: str,
    ) -> None:
        """Persist a public REST/validation failure without calling it storage."""

        detected_at = _utc(self.clock())
        reason = (
            GapReason.NETWORK_OUTAGE
            if isinstance(exc, DerivativesNetworkError)
            else GapReason.UNKNOWN
        )
        classification = (
            "REST_NETWORK" if reason is GapReason.NETWORK_OUTAGE
            else "SOURCE_VALIDATION"
        )
        details = {
            "reason": reason.value,
            "phase": phase,
            "classification": classification,
            "error_type": type(exc).__name__,
            "error": str(exc),
            "recovery_source": "BINANCE_PUBLIC_DEPTH_RETRY",
        }
        self.operations.record_runtime(StreamRuntimeInterval(
            interval_id=_identity(
                self.collector_id,
                symbol,
                RawStream.DEPTH_SNAPSHOT.value,
                RuntimeState.DISCONNECTED.value,
                detected_at,
                reason.value,
                prefix="snapshot-source-runtime",
            ),
            collector_id=self.collector_id,
            source=BINANCE_USDTM_SOURCE,
            symbol=symbol,
            stream=RawStream.DEPTH_SNAPSHOT.value,
            state=RuntimeState.DISCONNECTED,
            start_time=detected_at,
            end_time=detected_at,
            details=details,
        ))
        self._record_gap(
            symbol=symbol,
            stream=RawStream.DEPTH_SNAPSHOT.value,
            start=detected_at,
            end=detected_at,
            reason=reason,
            recoverable=True,
            details=details,
        )
        self._alert(
            "DEPTH_SNAPSHOT_SOURCE_FAILURE",
            AlertSeverity.ERROR,
            f"{phase}: {type(exc).__name__}: {exc}",
            symbol=symbol,
            stream=RawStream.DEPTH_SNAPSHOT.value,
        )

    def _record_depth_snapshot_storage_failure(
        self,
        symbol: str,
        exc: Exception,
        *,
        phase: str,
    ) -> None:
        """Persist a true local write/replay failure for a depth snapshot."""

        detected_at = _utc(self.clock())
        details = {
            "reason": GapReason.STORAGE_FAILURE.value,
            "phase": phase,
            "classification": "LOCAL_STORAGE",
            "error_type": type(exc).__name__,
            "error": str(exc),
            "events_at_risk": 1,
            "recovery_source": "UNAVAILABLE",
        }
        self.operations.record_runtime(StreamRuntimeInterval(
            interval_id=_identity(
                self.collector_id,
                symbol,
                RawStream.DEPTH_SNAPSHOT.value,
                RuntimeState.DISCONNECTED.value,
                detected_at,
                GapReason.STORAGE_FAILURE.value,
                prefix="snapshot-storage-runtime",
            ),
            collector_id=self.collector_id,
            source=BINANCE_USDTM_SOURCE,
            symbol=symbol,
            stream=RawStream.DEPTH_SNAPSHOT.value,
            state=RuntimeState.DISCONNECTED,
            start_time=detected_at,
            end_time=detected_at,
            details=details,
        ))
        gap = self._record_gap(
            symbol=symbol,
            stream=RawStream.DEPTH_SNAPSHOT.value,
            start=detected_at,
            end=detected_at,
            reason=GapReason.STORAGE_FAILURE,
            recoverable=False,
            details=details,
        )
        self.operations.resolve_gap(
            gap.gap_id,
            GapRecoveryStatus.UNRECOVERABLE,
            resolved_at=detected_at,
        )
        self._alert(
            "STORAGE_FAILURE",
            AlertSeverity.CRITICAL,
            f"{RawStream.DEPTH_SNAPSHOT.value} {phase}: "
            f"{type(exc).__name__}: {exc}",
            symbol=symbol,
            stream=RawStream.DEPTH_SNAPSHOT.value,
        )

    def _collect_live(self, symbol: str, kind: PublicStreamKind) -> tuple[RawArchiveManifest, dict[str, object]]:
        raw_stream = {
            PublicStreamKind.AGG_TRADE: RawStream.AGGREGATE_TRADE,
            PublicStreamKind.FORCE_ORDER: RawStream.FORCE_ORDER,
            PublicStreamKind.DIFF_DEPTH: RawStream.DEPTH_DIFF,
        }[kind]
        dropped_times: list[datetime] = []
        buffer = BoundedEventQueue(
            self.config.queue_capacity,
            on_drop=lambda _: dropped_times.append(_utc(self.clock())),
        )
        collector = BoundedPublicStreamCollector(
            symbol=symbol, stream_kind=kind,
            connection_factory=self.connection_factory,
            reconnect_policy=ReconnectPolicy(max_reconnects=5),
            clock=self.clock,
            monotonic=self.monotonic,
        )
        pending_depth_snapshot = None
        depth_snapshot_manifest: RawArchiveManifest | None = None
        book_valid_from: datetime | None = None
        book_valid_intervals: list[tuple[datetime, datetime]] = []
        depth_resyncs = 0
        sequence_gap_count = 0
        sequence_gap_ids: list[str] = []
        archived_batches: list[RawArchiveManifest] = []
        observed_edges: list[RawArchiveEvent] = []
        writer_errors: list[Exception] = []
        source_errors: list[Exception] = []
        storage_failure_recorded = False
        maximum_receive_latency_ms: float | None = None
        maximum_batch_write_latency_ms = 0.0
        if kind is PublicStreamKind.DIFF_DEPTH:
            self._orderbooks[symbol].mark_disconnected(
                "new_depth_session_requires_snapshot_bridge"
            )

        def record_storage_failure(
            exc: Exception,
            *,
            failed_stream: RawStream = raw_stream,
            start: datetime | None = None,
            end: datetime | None = None,
            phase: str,
            events_at_risk: int = 0,
        ) -> None:
            nonlocal storage_failure_recorded
            if storage_failure_recorded:
                return
            storage_failure_recorded = True
            detected_at = _utc(self.clock())
            failed_start = _utc(start) if start is not None else detected_at
            failed_end = max(
                failed_start,
                _utc(end) if end is not None else detected_at,
            )
            details = {
                "reason": GapReason.STORAGE_FAILURE.value,
                "phase": phase,
                "error_type": type(exc).__name__,
                "error": str(exc),
                "events_at_risk": events_at_risk,
            }
            self.operations.record_runtime(StreamRuntimeInterval(
                interval_id=_identity(
                    self.collector_id,
                    symbol,
                    failed_stream.value,
                    RuntimeState.DISCONNECTED.value,
                    failed_start,
                    failed_end,
                    GapReason.STORAGE_FAILURE.value,
                    prefix="storage-failure-runtime",
                ),
                collector_id=self.collector_id,
                source=BINANCE_USDTM_SOURCE,
                symbol=symbol,
                stream=failed_stream.value,
                state=RuntimeState.DISCONNECTED,
                start_time=failed_start,
                end_time=failed_end,
                details=details,
            ))
            recoverable = failed_stream is RawStream.AGGREGATE_TRADE
            gap = self._record_gap(
                symbol=symbol,
                stream=failed_stream.value,
                start=failed_start,
                end=failed_end,
                reason=GapReason.STORAGE_FAILURE,
                recoverable=recoverable,
                details={
                    **details,
                    "recovery_source": (
                        "BINANCE_AGG_TRADES_REST" if recoverable else "UNAVAILABLE"
                    ),
                },
            )
            if not recoverable:
                self.operations.resolve_gap(
                    gap.gap_id,
                    GapRecoveryStatus.UNRECOVERABLE,
                    resolved_at=detected_at,
                )
            self._alert(
                "STORAGE_FAILURE",
                AlertSeverity.CRITICAL,
                f"{failed_stream.value} {phase}: {type(exc).__name__}: {exc}",
                symbol=symbol,
                stream=failed_stream.value,
            )

        def load_depth_snapshot():
            nonlocal depth_snapshot_manifest
            try:
                snapshot_event = fetch_depth_snapshot_event(
                    symbol=symbol,
                    clock=lambda: _utc(self.clock()),
                )
            except Exception as exc:
                self._record_depth_snapshot_source_failure(
                    symbol,
                    exc,
                    phase="DEPTH_SNAPSHOT_FETCH_OR_VALIDATION",
                )
                source_errors.append(exc)
                collector.stop()
                raise
            try:
                depth_snapshot_manifest = write_depth_snapshot_event(
                    self.raw_archive,
                    event=snapshot_event,
                    dataset_version=PHASE4C_RAW_ARCHIVE_DATASET_VERSION,
                )
                self._audit_committed_manifest(depth_snapshot_manifest)
                snapshot_events = self.raw_archive.replay(depth_snapshot_manifest)
                if not snapshot_events:
                    raise RuntimeError(
                        "A depth resync snapshot contained no durable event."
                    )
                snapshot_event = snapshot_events[0]
                return parse_binance_depth_snapshot(
                    snapshot_event.payload,
                    symbol=symbol,
                    received_time=snapshot_event.received_time,
                    stored_time=snapshot_event.stored_time,
                )
            except Exception as exc:
                record_storage_failure(
                    exc,
                    failed_stream=RawStream.DEPTH_SNAPSHOT,
                    phase="DEPTH_SNAPSHOT_WRITE_REPLAY_OR_INTEGRITY",
                )
                writer_errors.append(exc)
                collector.stop()
                raise

        def close_book_valid(at: datetime) -> None:
            nonlocal book_valid_from
            if book_valid_from is not None and at > book_valid_from:
                book_valid_intervals.append((book_valid_from, at))
            book_valid_from = None

        def on_stream_gap(gap) -> None:
            nonlocal pending_depth_snapshot
            if kind is not PublicStreamKind.DIFF_DEPTH:
                return
            close_book_valid(gap.started_at)
            pending_depth_snapshot = None
            self._orderbooks[symbol].mark_disconnected(
                f"stream_disconnect:{gap.reason}"
            )

        def flush_batch() -> None:
            nonlocal maximum_batch_write_latency_ms
            batch = tuple(
                value for value in buffer.drain(self.config.batch_size)
                if isinstance(value, RawArchiveEvent)
            )
            if not batch:
                return
            first, last = batch[0], batch[-1]
            requested_start = first.received_time
            requested_end = max(
                last.received_time,
                requested_start + timedelta(milliseconds=1),
            )
            dataset_id = _identity(
                symbol, raw_stream.value, first.event_time.isoformat(),
                last.event_time.isoformat(), first.sequence, last.sequence,
                first.received_time.isoformat(), last.received_time.isoformat(),
                len(batch), prefix="phase4c-batch",
            )
            write_started = self.monotonic()
            try:
                committed = self.raw_archive.write(
                    dataset_id=dataset_id,
                    events=batch,
                    requested_start=requested_start,
                    requested_end=requested_end,
                    dataset_version=PHASE4C_RAW_ARCHIVE_DATASET_VERSION,
                    quality_status=(
                        DataQualityStatus.SOURCE_LIMITED
                        if kind is PublicStreamKind.FORCE_ORDER
                        else DataQualityStatus.VALID
                    ),
                    historical_coverage_reason=(
                        "BINANCE_FORCE_ORDER_IS_EVENT_DRIVEN"
                        if kind is PublicStreamKind.FORCE_ORDER else None
                    ),
                )
                self._audit_committed_manifest(committed)
                archived_batches.append(committed)
            except Exception as exc:
                record_storage_failure(
                    exc,
                    start=requested_start,
                    end=requested_end,
                    phase="LIVE_BATCH_WRITE",
                    events_at_risk=len(batch),
                )
                raise
            maximum_batch_write_latency_ms = max(
                maximum_batch_write_latency_ms,
                (self.monotonic() - write_started) * 1_000,
            )

        def on_event(payload, received):
            nonlocal pending_depth_snapshot, book_valid_from, depth_resyncs
            nonlocal sequence_gap_count
            nonlocal maximum_receive_latency_ms
            if writer_errors:
                raise writer_errors[0]
            event = _stream_event(payload, received, symbol, kind)
            if not observed_edges:
                observed_edges.append(event)
            elif len(observed_edges) == 1:
                observed_edges.append(event)
            else:
                observed_edges[-1] = event
            latency = abs(
                (event.received_time - event.event_time).total_seconds()
            ) * 1_000
            maximum_receive_latency_ms = max(
                latency, maximum_receive_latency_ms or 0.0
            )
            accepted = buffer.put(event)
            if accepted and buffer.size >= self.config.batch_size:
                try:
                    flush_batch()
                except Exception as exc:
                    writer_errors.append(exc)
                    collector.stop()
                    raise
            if kind is PublicStreamKind.DIFF_DEPTH:
                row = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
                previous_state = self._orderbooks[symbol].state
                update = parse_binance_depth_diff(row, received_time=received, stored_time=received)
                result = self._orderbooks[symbol].buffer_update(update)
                if previous_state is BookSyncState.SYNCHRONIZED and result.state in {BookSyncState.INVALID, BookSyncState.RESYNC_REQUIRED}:
                    close_book_valid(received)
                    saved = self._record_gap(
                        symbol=symbol, stream=raw_stream.value,
                        start=received, end=received,
                        reason=GapReason.ORDERBOOK_SEQUENCE_BREAK, recoverable=True,
                        details={
                            "reason": result.reason,
                            "raw_diff_recovery": "NOT_CLAIMED",
                            "book_state_recovery": "PENDING_RESYNC",
                        },
                    )
                    sequence_gap_count += 1
                    sequence_gap_ids.append(saved.gap_id)
                    # The failed update was not applied. Buffer it against a
                    # fresh snapshot so recovery can restore state without
                    # claiming that any missed raw diff was reconstructed.
                    self._orderbooks[symbol].buffer_update(update)
                    pending_depth_snapshot = None
                if self._orderbooks[symbol].state is not BookSyncState.SYNCHRONIZED:
                    if pending_depth_snapshot is None:
                        pending_depth_snapshot = load_depth_snapshot()
                    if update.final_update_id >= pending_depth_snapshot.last_update_id:
                        applied = self._orderbooks[symbol].apply_snapshot(
                            pending_depth_snapshot
                        )
                        if applied.state is BookSyncState.SYNCHRONIZED:
                            book_valid_from = pending_depth_snapshot.metadata.point_in_time_available_at
                            depth_resyncs += 1
                            for gap_id in sequence_gap_ids:
                                self.operations.resolve_gap(
                                    gap_id,
                                    GapRecoveryStatus.PARTIALLY_RECOVERED,
                                    resolved_at=book_valid_from,
                                )
                            sequence_gap_ids.clear()
                            pending_depth_snapshot = None
                        elif applied.state in {
                            BookSyncState.INVALID,
                            BookSyncState.RESYNC_REQUIRED,
                        }:
                            self._orderbooks[symbol].mark_disconnected(
                                "snapshot_bridge_failed"
                            )
                            pending_depth_snapshot = None

        with self._active_collectors_lock:
            self._active_collectors.add(collector)
        try:
            result = collector.start(
                # Session event/runtime limits are independent of
                # ``batch_size``; accepted events are durably flushed in
                # immutable batches above.
                on_event,
                max_events=min(
                    self.config.max_events_per_chunk,
                    self.config.queue_capacity,
                ),
                max_runtime_seconds=self.config.live_chunk_seconds,
                on_gap=on_stream_gap,
            )
        finally:
            with self._active_collectors_lock:
                self._active_collectors.discard(collector)
        if writer_errors:
            raise writer_errors[0]
        if source_errors:
            raise source_errors[0]
        flush_batch()
        if (
            kind is PublicStreamKind.DIFF_DEPTH
            and book_valid_from is not None
            and self._orderbooks[symbol].state is BookSyncState.SYNCHRONIZED
        ):
            close_book_valid(result.ended_at)
        handoff_gap = self._persist_bounded_session_handoff(
            symbol, raw_stream,
            started_at=result.started_at,
            ended_at=result.ended_at,
        )
        events = tuple(observed_edges)
        start = result.started_at
        end = max(result.ended_at, start + timedelta(milliseconds=1))
        dataset_id = _identity(
            symbol, raw_stream.value, start.isoformat(), end.isoformat(),
            "session-summary", prefix="phase4c",
        )
        write_started = self.monotonic()
        try:
            manifest = self.raw_archive.record_unavailable(
                dataset_id=dataset_id, symbol=symbol, stream=raw_stream,
                requested_start=start, requested_end=end,
                reason=(
                    "BOUNDED_SESSION_COVERAGE_SUMMARY"
                    if result.event_count
                    else "NO_LIQUIDATION_OBSERVED_DURING_CONNECTED_WINDOW"
                    if kind is PublicStreamKind.FORCE_ORDER
                    else "NO_EVENT_OBSERVED_DURING_STREAM_WINDOW"
                ),
                dataset_version=PHASE4C_RAW_ARCHIVE_DATASET_VERSION,
                quality_status=(
                    DataQualityStatus.SOURCE_LIMITED
                    if kind is PublicStreamKind.FORCE_ORDER
                    else DataQualityStatus.VALID
                    if result.event_count
                    else DataQualityStatus.UNAVAILABLE
                ),
                gap_count=(
                    len(result.gaps)
                    + sequence_gap_count
                    + int(bool(dropped_times))
                    + int(handoff_gap)
                ),
                reconnect_count=result.reconnect_count,
                resync_count=depth_resyncs,
            )
            self._audit_committed_manifest(manifest)
        except Exception as exc:
            record_storage_failure(
                exc,
                start=start,
                end=end,
                phase="SESSION_SUMMARY_WRITE",
            )
            raise
        written_count = sum(value.row_count for value in archived_batches)
        write_latency_ms = max(
            maximum_batch_write_latency_ms,
            max(0.0, (self.monotonic() - write_started) * 1_000),
        )
        self._persist_stream_runtime(
            symbol,
            raw_stream,
            result,
            events,
            book_valid_from=book_valid_from,
            book_valid_intervals=tuple(book_valid_intervals),
        )
        for index, gap in enumerate(result.gaps):
            status = (
                GapRecoveryStatus.PARTIALLY_RECOVERED
                if kind is PublicStreamKind.AGG_TRADE and gap.recovered
                else GapRecoveryStatus.OPEN
                if kind is PublicStreamKind.AGG_TRADE
                else GapRecoveryStatus.UNRECOVERABLE
            )
            saved = self._record_gap(
                symbol=symbol, stream=raw_stream.value, start=gap.started_at,
                end=gap.ended_at, reason=GapReason.BINANCE_DISCONNECT,
                recoverable=(kind is PublicStreamKind.AGG_TRADE),
                details={"source_reason": gap.reason},
            )
            if status is not GapRecoveryStatus.OPEN:
                self.operations.resolve_gap(saved.gap_id, status, resolved_at=gap.ended_at)
            outage = ReconnectOutage(
                outage_id=_identity(self.collector_id, symbol, raw_stream.value, gap.started_at.isoformat(), index, prefix="outage"),
                collector_id=self.collector_id, source=BINANCE_USDTM_SOURCE,
                symbol=symbol, stream=raw_stream.value, disconnected_at=gap.started_at,
                reconnected_at=(gap.ended_at if gap.recovered else None),
                attempt_count=result.reconnect_count, reason=gap.reason,
            )
            self.operations.save_outage(outage)
        if dropped_times:
            self._record_gap(
                symbol=symbol, stream=raw_stream.value,
                start=min(dropped_times), end=max(dropped_times),
                reason=GapReason.BACKPRESSURE_DROP, recoverable=False,
                details={"dropped_events": len(dropped_times)},
            )
            self._alert(
                "BACKPRESSURE_DROP", AlertSeverity.CRITICAL,
                f"Dropped {len(dropped_times)} {raw_stream.value} events.",
                symbol=symbol, stream=raw_stream.value,
            )
        metric = OperationalMetric(
            collector_id=self.collector_id, timestamp=end, symbol=symbol,
            stream=raw_stream.value, events_received=result.event_count,
            events_written=written_count, events_dropped=buffer.dropped,
            rows_archived=written_count, reconnects=result.reconnect_count,
            resyncs=depth_resyncs,
            gap_count=manifest.gap_count, queue_size=buffer.size,
            queue_capacity=buffer.capacity,
            receive_latency_ms=maximum_receive_latency_ms,
            write_latency_ms=write_latency_ms,
        )
        self.operations.save_metric(metric)
        return manifest, {
            "received": result.event_count, "written": written_count,
            "dropped": buffer.dropped,
            "reconnects": result.reconnect_count, "gaps": manifest.gap_count,
            "last_event": None if not events else events[-1].event_time.isoformat(),
            "last_sequence": None if not events else events[-1].sequence,
            "queue_peak_size": buffer.peak_size,
            "receive_latency_ms": metric.receive_latency_ms,
            "write_latency_ms": write_latency_ms,
            "resyncs": depth_resyncs,
            "snapshot_dataset_id": (
                None
                if depth_snapshot_manifest is None
                else depth_snapshot_manifest.dataset_id
            ),
        }

    def _persist_bounded_session_handoff(
        self,
        symbol: str,
        stream: RawStream,
        *,
        started_at: datetime,
        ended_at: datetime,
    ) -> bool:
        """Persist the uncovered interval between two bounded WebSocket runs."""

        started = _utc(started_at)
        ended = _utc(ended_at)
        key = (symbol, stream)
        with self._live_session_lock:
            previous_end = self._last_live_session_end.get(key)
            self._last_live_session_end[key] = max(
                ended,
                previous_end if previous_end is not None else ended,
            )
        if previous_end is None or started <= previous_end:
            return False

        details = {
            "reason": "BOUNDED_SESSION_HANDOFF",
            "previous_session_end": previous_end.isoformat(),
            "next_session_start": started.isoformat(),
        }
        self.operations.record_runtime(StreamRuntimeInterval(
            interval_id=_identity(
                self.collector_id, symbol, stream.value,
                RuntimeState.DISCONNECTED.value, previous_end, started,
                prefix="handoff-runtime",
            ),
            collector_id=self.collector_id,
            source=BINANCE_USDTM_SOURCE,
            symbol=symbol,
            stream=stream.value,
            state=RuntimeState.DISCONNECTED,
            start_time=previous_end,
            end_time=started,
            details=details,
        ))
        recoverable = stream is RawStream.AGGREGATE_TRADE
        gap = self._record_gap(
            symbol=symbol,
            stream=stream.value,
            start=previous_end,
            end=started,
            reason=GapReason.LOCAL_PROCESS_DOWN,
            recoverable=recoverable,
            details={**details, "recovery_source": "BINANCE_AGG_TRADES_REST" if recoverable else "UNAVAILABLE"},
        )
        if not recoverable:
            self.operations.resolve_gap(
                gap.gap_id,
                GapRecoveryStatus.UNRECOVERABLE,
                resolved_at=started,
            )
        self.operations.save_outage(ReconnectOutage(
            outage_id=_identity(
                self.collector_id, symbol, stream.value,
                previous_end, started, "BOUNDED_SESSION_HANDOFF",
                prefix="handoff-outage",
            ),
            collector_id=self.collector_id,
            source=BINANCE_USDTM_SOURCE,
            symbol=symbol,
            stream=stream.value,
            disconnected_at=previous_end,
            reconnected_at=started,
            attempt_count=0,
            reason="BOUNDED_SESSION_HANDOFF",
        ))
        return True

    @staticmethod
    def _segments_excluding_gaps(start: datetime, end: datetime, gaps) -> tuple[tuple[datetime, datetime], ...]:
        if end <= start:
            return ()
        segments: list[tuple[datetime, datetime]] = []
        cursor = start
        for gap in sorted(gaps, key=lambda value: (value.started_at, value.ended_at)):
            gap_start = max(start, gap.started_at)
            gap_end = min(end, gap.ended_at)
            if gap_end <= gap_start or gap_end <= cursor:
                continue
            if gap_start > cursor:
                segments.append((cursor, gap_start))
            cursor = max(cursor, gap_end)
        if cursor < end:
            segments.append((cursor, end))
        return tuple(segments)

    @staticmethod
    def _merge_intervals(intervals) -> tuple[tuple[datetime, datetime], ...]:
        merged: list[tuple[datetime, datetime]] = []
        for start, end in sorted(intervals):
            if end <= start:
                continue
            if not merged or start > merged[-1][1]:
                merged.append((start, end))
            else:
                previous_start, previous_end = merged[-1]
                merged[-1] = (previous_start, max(previous_end, end))
        return tuple(merged)

    def _persist_stream_runtime(
        self,
        symbol,
        stream,
        result,
        events,
        *,
        book_valid_from: datetime | None = None,
        book_valid_intervals: tuple[tuple[datetime, datetime], ...] | None = None,
    ) -> None:
        connected = self._segments_excluding_gaps(
            result.started_at, result.ended_at, result.gaps
        )
        for index, (start, end) in enumerate(connected):
            self.operations.record_runtime(StreamRuntimeInterval(
                interval_id=_identity(
                    self.collector_id, symbol, stream.value, start, end, index,
                    prefix="runtime",
                ),
                collector_id=self.collector_id, source=BINANCE_USDTM_SOURCE,
                symbol=symbol, stream=stream.value, state=RuntimeState.CONNECTED,
                start_time=start, end_time=end,
                details=self._sequence_details(events),
            ))
        for index, gap in enumerate(sorted(result.gaps, key=lambda value: value.started_at)):
            start = max(result.started_at, gap.started_at)
            end = min(result.ended_at, gap.ended_at)
            if end <= start:
                continue
            self.operations.record_runtime(StreamRuntimeInterval(
                interval_id=_identity(
                    self.collector_id, symbol, stream.value,
                    RuntimeState.DISCONNECTED.value, start, end, index,
                    prefix="runtime",
                ),
                collector_id=self.collector_id, source=BINANCE_USDTM_SOURCE,
                symbol=symbol, stream=stream.value,
                state=RuntimeState.DISCONNECTED,
                start_time=start, end_time=end,
                details={"reason": gap.reason, "recovered": gap.recovered},
            ))
        if stream is RawStream.DEPTH_DIFF:
            candidates = book_valid_intervals
            if candidates is None:
                candidates = (
                    ()
                    if (
                        self._orderbooks[symbol].state is not BookSyncState.SYNCHRONIZED
                        or book_valid_from is None
                    )
                    else ((max(result.started_at, book_valid_from), result.ended_at),)
                )
            safe: list[tuple[datetime, datetime]] = []
            for start, end in candidates:
                safe.extend(self._segments_excluding_gaps(
                    max(result.started_at, start),
                    min(result.ended_at, end),
                    result.gaps,
                ))
            valid_intervals = self._merge_intervals(safe)
            for index, (start, end) in enumerate(valid_intervals):
                self.operations.record_runtime(StreamRuntimeInterval(
                    interval_id=_identity(
                        self.collector_id, symbol, stream.value,
                        RuntimeState.BOOK_VALID.value, start, end, index,
                        prefix="book",
                    ),
                    collector_id=self.collector_id, source=BINANCE_USDTM_SOURCE,
                    symbol=symbol, stream=stream.value,
                    state=RuntimeState.BOOK_VALID,
                    start_time=start, end_time=end,
                    details={
                        "sequence": self._orderbooks[symbol].last_update_id,
                        "reason": self._orderbooks[symbol].last_reason,
                    },
                ))
            cursor = result.started_at
            for index, (start, end) in enumerate(valid_intervals):
                if start > cursor:
                    self._persist_book_invalid(symbol, stream, cursor, start, index)
                cursor = max(cursor, end)
            if cursor < result.ended_at:
                self._persist_book_invalid(
                    symbol, stream, cursor, result.ended_at, len(valid_intervals)
                )

    def _persist_book_invalid(self, symbol, stream, start, end, index) -> None:
        self.operations.record_runtime(StreamRuntimeInterval(
            interval_id=_identity(
                self.collector_id, symbol, stream.value,
                RuntimeState.BOOK_INVALID.value, start, end, index,
                prefix="book",
            ),
            collector_id=self.collector_id, source=BINANCE_USDTM_SOURCE,
            symbol=symbol, stream=stream.value,
            state=RuntimeState.BOOK_INVALID,
            start_time=start, end_time=end,
            details={"reason": "outside_valid_snapshot_sequence_coverage"},
        ))

    @staticmethod
    def _sequence_details(events) -> dict[str, int | None]:
        values = [value.sequence for value in events if value.sequence is not None]
        return {"first_sequence": min(values, default=None), "last_sequence": max(values, default=None)}

    def _checkpoint_from_cycle(self, cycle: CycleCollectionResult, reason: str | None) -> CollectorCheckpoint:
        return CollectorCheckpoint(
            archive_id=self.config.archive_id, collector_id=self.collector_id,
            updated_at=cycle.ended_at,
            last_successful_timestamps=cycle.last_successful_timestamps,
            last_oi_observation=cycle.last_oi_observation,
            last_taker_observation=cycle.last_taker_observation,
            last_aggregate_trade_ids=cycle.last_aggregate_trade_ids,
            orderbook_sequences=cycle.orderbook_sequences,
            partition_state=cycle.partition_state,
            heartbeat_at=cycle.ended_at, shutdown_reason=reason,
        )

    def _checkpoint_with_shutdown(self, checkpoint, at, reason) -> CollectorCheckpoint:
        base = checkpoint or CollectorCheckpoint(
            self.config.archive_id, self.collector_id, at
        )
        return CollectorCheckpoint(
            base.archive_id, self.collector_id, at,
            base.last_successful_timestamps, base.last_oi_observation,
            base.last_taker_observation, base.last_aggregate_trade_ids,
            base.orderbook_sequences, base.partition_state, at, reason,
        )

    def _write_heartbeat(
        self,
        status,
        checkpoint,
        cycle=None,
        *,
        check_storage: bool = True,
    ) -> CollectorHeartbeat:
        previous = self._last_heartbeat
        if previous is None:
            previous = self.operations.latest_heartbeat(self.collector_id)
        storage = (
            self.operations.storage_health(
                self.raw_archive.root,
                minimum_free_bytes=self.config.minimum_free_bytes,
                minimum_free_pct=self.config.minimum_free_pct,
            )
            if check_storage
            else None
        )
        last_events: dict[str, str] = {}
        if previous is not None:
            last_events.update(previous.last_events)
        if checkpoint is not None:
            # Checkpoint cursors are durable source timestamps. Carry them
            # through keeper/start/stop heartbeats rather than replacing known
            # evidence with an empty mapping while a slow cycle is running.
            last_events.update(checkpoint.last_successful_timestamps)
            last_events.update({
                f"{symbol}:{ArchiveStream.OPEN_INTEREST_HISTORY.value}": value
                for symbol, value in checkpoint.last_oi_observation.items()
            })
            last_events.update({
                f"{symbol}:{ArchiveStream.TAKER_BUY_SELL.value}": value
                for symbol, value in checkpoint.last_taker_observation.items()
            })
        if cycle is not None:
            last_events.update(cycle.last_events)

        expected_rest = tuple(
            _heartbeat_stream_key(symbol, label)
            for symbol in self.config.symbols
            for label in self.config.streams
            if label in _REST_STREAM_LABELS
        )
        expected_websocket = tuple(
            _heartbeat_stream_key(symbol, label)
            for symbol in self.config.symbols
            for label in self.config.streams
            if label in _WEBSOCKET_STREAM_LABELS
        )
        expected_all = expected_rest + expected_websocket
        if status is CollectorStatus.FAILED:
            stream_health = {key: FeedHealth.FAILED for key in expected_all}
        elif status is CollectorStatus.STARTING:
            stream_health = {key: FeedHealth.UNAVAILABLE for key in expected_all}
        elif cycle is not None:
            stream_health = {
                key: cycle.stream_health.get(
                    key,
                    (
                        previous.stream_health.get(key, FeedHealth.UNAVAILABLE)
                        if previous is not None
                        else FeedHealth.UNAVAILABLE
                    ),
                )
                for key in expected_all
            }
        elif previous is not None:
            stream_health = {
                key: previous.stream_health.get(key, FeedHealth.UNAVAILABLE)
                for key in expected_all
            }
        else:
            stream_health = {key: FeedHealth.UNAVAILABLE for key in expected_all}

        rest_health = _aggregate_feed_health(expected_rest, stream_health)
        websocket_health = _aggregate_feed_health(
            expected_websocket, stream_health
        )

        heartbeat = CollectorHeartbeat(
            collector_id=self.collector_id, timestamp=_utc(self.clock()), status=status,
            rest_health=rest_health,
            websocket_health=websocket_health,
            storage_health=(
                FeedHealth.DEGRADED
                if storage is not None and storage.warning
                else FeedHealth.HEALTHY
                if storage is not None
                else previous.storage_health
                if previous is not None
                else FeedHealth.UNAVAILABLE
            ),
            last_events=last_events,
            queue_size=0 if cycle is None else cycle.queue_peak_size,
            queue_capacity=self.config.queue_capacity,
            dropped_events=0 if cycle is None else cycle.events_dropped,
            retry_count=0 if cycle is None else cycle.reconnects,
            receive_latency_ms=None if cycle is None else cycle.receive_latency_ms,
            write_latency_ms=None if cycle is None else cycle.write_latency_ms,
            stream_health=stream_health,
        )
        self.operations.save_heartbeat(heartbeat)
        self._last_heartbeat = heartbeat
        if storage is not None and storage.warning:
            self._alert("STORAGE_WARNING", AlertSeverity.ERROR, ", ".join(storage.reasons))
        return heartbeat

    def _emit_watchdog_alerts(self, heartbeat, now, cycle=None) -> None:
        for event, severity, message in self.watchdog.evaluate(
            heartbeat,
            now=now,
            depth_expected="depth-live" in self.config.streams,
            orderbook_states={
                symbol: book.state for symbol, book in self._orderbooks.items()
            },
            resync_count=0 if cycle is None else cycle.resyncs,
            expected_streams=tuple(
                _heartbeat_stream_key(symbol, label)
                for symbol in self.config.symbols
                for label in self.config.streams
            ),
        ):
            self._alert(event, severity, message)

    def _record_gap(self, *, symbol, stream, start, end, reason, recoverable, details) -> DataGap:
        gap = DataGap(
            gap_id=_identity(self.collector_id, symbol, stream, start.isoformat(), end.isoformat(), reason.value, prefix="gap"),
            source=BINANCE_USDTM_SOURCE, symbol=symbol, stream=stream,
            start_time=start, end_time=end, reason=reason,
            recoverable=recoverable, details=details,
        )
        self.operations.save_gap(gap)
        self._alert("UNRESOLVED_GAP_CREATED", AlertSeverity.WARNING, reason.value, symbol=symbol, stream=stream)
        return gap

    def _record_startup_downtime(self, checkpoint, stale_owner, now) -> None:
        if checkpoint and checkpoint.heartbeat_at and checkpoint.heartbeat_at < now:
            labels_by_stream: dict[str, list[str]] = {}
            for label in self.config.streams:
                # A depth snapshot is an on-demand resynchronization artifact,
                # not a continuously expected feed. DEPTH_DIFF downtime is
                # the honest coverage gap; a snapshot gap would double-count
                # the same outage.
                if label == "depth-snapshot":
                    continue
                labels_by_stream.setdefault(_GAP_STREAM_BY_LABEL[label], []).append(label)
            for symbol in self.config.symbols:
                for stream, labels in labels_by_stream.items():
                    recoverable = any(
                        label in _HISTORICALLY_RECOVERABLE_STREAM_LABELS
                        for label in labels
                    )
                    gap = self._record_gap(
                        symbol=symbol, stream=stream, start=checkpoint.heartbeat_at,
                        end=now, reason=self.config.startup_gap_reason,
                        recoverable=recoverable,
                        details={
                            "stale_owner": stale_owner,
                            "previous_owner": checkpoint.collector_id,
                            "restart_kind": (
                                "HOST_OFFLINE"
                                if self.config.startup_gap_reason
                                is GapReason.HOST_OFFLINE
                                else
                                "STALE_LEASE_RECOVERY"
                                if stale_owner else "PROCESS_NOT_RUNNING"
                            ),
                            "configured_labels": tuple(labels),
                        },
                    )
                    if not recoverable:
                        self.operations.resolve_gap(
                            gap.gap_id, GapRecoveryStatus.UNRECOVERABLE,
                            resolved_at=now,
                        )

    def _startup_partition_audit(self) -> None:
        values = self.raw_archive.audit_partitions(quarantine=True, include_valid=True)
        # ``all(())`` is True, but an empty archive is not fingerprint proof.
        self._fingerprint_integrity_ok = bool(values) and all(
            issue.issue == "PASS" for issue in values
        )
        for issue in values:
            status = (
                FingerprintAuditStatus.PASS if issue.issue == "PASS"
                else
                FingerprintAuditStatus.MISSING if issue.issue == "MISSING_PARTITION"
                else FingerprintAuditStatus.CORRUPT
            )
            audit = FingerprintAudit(
                audit_id=_identity(
                    issue.issue, issue.dataset_id, issue.relative_path,
                    issue.expected_fingerprint, self.clock(), prefix="audit",
                ),
                timestamp=_utc(self.clock()), dataset_id=issue.dataset_id or "UNREGISTERED",
                expected_fingerprint=issue.expected_fingerprint or "UNKNOWN",
                observed_fingerprint=issue.observed_fingerprint, status=status,
                relative_path=issue.relative_path,
                details=f"{issue.issue}; quarantined={issue.quarantined_path}",
            )
            self.operations.save_fingerprint_audit(audit)
            if status is not FingerprintAuditStatus.PASS:
                self._alert("DATA_FINGERPRINT_FAILURE", AlertSeverity.CRITICAL, audit.details)

    def _audit_committed_manifest(self, manifest: RawArchiveManifest) -> None:
        """Re-read one committed part and persist independent integrity proof."""

        empty_evidence = is_auditable_empty_manifest(manifest)
        if manifest.row_count <= 0 and not empty_evidence:
            return
        if manifest.row_count > 0 and manifest.relative_path is None:
            return
        observed: str | None = None
        status = FingerprintAuditStatus.PASS
        details = (
            "POST_COMMIT_EMPTY_MANIFEST_PASS"
            if empty_evidence else "POST_COMMIT_PASS"
        )
        try:
            observed = (
                raw_events_fingerprint(())
                if empty_evidence
                else raw_events_fingerprint(self.raw_archive.replay(manifest))
            )
            if observed != manifest.fingerprint:
                status = FingerprintAuditStatus.MODIFIED
                details = "POST_COMMIT_FINGERPRINT_MISMATCH"
        except Exception as exc:
            status = FingerprintAuditStatus.CORRUPT
            details = f"POST_COMMIT_REPLAY_FAILED: {type(exc).__name__}: {exc}"
        audit = FingerprintAudit(
            audit_id=_identity(
                manifest.dataset_id,
                manifest.dataset_version,
                manifest.fingerprint,
                "post-commit",
                prefix="audit",
            ),
            timestamp=_utc(self.clock()),
            dataset_id=manifest.dataset_id,
            expected_fingerprint=manifest.fingerprint,
            observed_fingerprint=observed,
            status=status,
            relative_path=manifest.relative_path,
            details=details,
        )
        self.operations.save_fingerprint_audit(audit)
        if status is not FingerprintAuditStatus.PASS:
            self._alert(
                "DATA_FINGERPRINT_FAILURE",
                AlertSeverity.CRITICAL,
                details,
                symbol=manifest.symbol,
                stream=manifest.stream.value,
            )
            raise RuntimeError(details)

    def _known_aggregate_sequences(
        self,
        symbol: str,
        *,
        start: datetime,
        end: datetime,
    ) -> frozenset[int]:
        """Return immutable aggregate-trade IDs already archived in a range.

        REST recovery deliberately overlaps live WebSocket coverage.  Binance
        aggregate-trade IDs, rather than partition identity or timestamp, are
        the source-level deduplication key.  Missing IDs remain eligible for
        recovery even when a later ID has already arrived.
        """

        return self.raw_archive.known_sequences(
            symbol,
            RawStream.AGGREGATE_TRADE,
            start=start,
            end=end,
        )

    def _reconcile_checkpoint_from_raw(
        self,
        checkpoint: CollectorCheckpoint | None,
        now: datetime,
    ) -> CollectorCheckpoint | None:
        """Advance stale cursors from fingerprint-verified immutable parts.

        A process may crash after the atomic Parquet/manifest commit but before
        its cycle checkpoint.  Startup fingerprint auditing runs first; only
        when every active partition passed may those committed ranges repair
        the mutable cursor.  Raw history itself is never rewritten.
        """

        if not getattr(self, "_fingerprint_integrity_ok", False):
            return checkpoint
        last_success = (
            {} if checkpoint is None
            else dict(checkpoint.last_successful_timestamps)
        )
        last_agg = (
            {} if checkpoint is None else dict(checkpoint.last_aggregate_trade_ids)
        )
        changes: list[str] = []
        for symbol in self.config.symbols:
            manifests = self.raw_archive.manifests(
                symbol=symbol, stream=RawStream.AGGREGATE_TRADE
            )
            # Continuous-service REST parts use the long-standing phase4b
            # range identity; live durable batches use phase4c-batch IDs.
            rest_parts = tuple(
                value for value in manifests
                if value.dataset_id.startswith("phase4b-")
                or value.historical_coverage_reason
                in {
                    "PUBLIC_SOURCE_RETURNED_NO_AGGREGATE_TRADES",
                    "PUBLIC_RANGE_ALREADY_PRESENT_IN_RAW_ARCHIVE",
                    "BINANCE_AGG_TRADES_REST_EXACT_RANGE",
                }
            )
            if rest_parts:
                recovered_end = max(value.requested_end for value in rest_parts)
                key = f"{symbol}:{RawStream.AGGREGATE_TRADE.value}:REST"
                previous_raw = last_success.get(key)
                previous = (
                    None
                    if previous_raw is None
                    else datetime.fromisoformat(previous_raw).astimezone(timezone.utc)
                )
                if previous is None or recovered_end > previous:
                    last_success[key] = recovered_end.isoformat()
                    changes.append(f"{key}={recovered_end.isoformat()}")
            maximum_sequence = self.raw_archive.event_index_stats(
                symbol, RawStream.AGGREGATE_TRADE
            ).max_sequence
            if maximum_sequence is not None and maximum_sequence > last_agg.get(symbol, -1):
                last_agg[symbol] = maximum_sequence
                changes.append(f"{symbol}:last_aggregate_trade_id={maximum_sequence}")
        if not changes:
            return checkpoint
        base = checkpoint or CollectorCheckpoint(
            self.config.archive_id, self.collector_id, now
        )
        reconciled = CollectorCheckpoint(
            archive_id=base.archive_id,
            collector_id=self.collector_id,
            # Preserve the prior cycle boundary so completed UTC days are
            # still summarized after recovery; the next successful cycle
            # advances updated_at normally.
            updated_at=base.updated_at,
            last_successful_timestamps=last_success,
            last_oi_observation=base.last_oi_observation,
            last_taker_observation=base.last_taker_observation,
            last_aggregate_trade_ids=last_agg,
            orderbook_sequences=base.orderbook_sequences,
            partition_state=base.partition_state,
            heartbeat_at=base.heartbeat_at,
            shutdown_reason=base.shutdown_reason,
        )
        self._alert(
            "CHECKPOINT_RECONCILED",
            AlertSeverity.INFO,
            "Fingerprint-verified raw evidence advanced stale cursor(s): "
            + "; ".join(changes),
        )
        return reconciled

    def _resolve_backfilled_gaps(self, symbol, stream, start, end, *, complete: bool) -> None:
        if not complete:
            return
        for gap in self.operations.gaps(symbol=symbol, stream=stream, unresolved_only=True):
            if gap.recoverable and start <= gap.start_time and end >= gap.end_time:
                self.operations.resolve_gap(
                    gap.gap_id, GapRecoveryStatus.RECOVERED, resolved_at=end
                )

    def _expire_retention_limited_gaps(
        self,
        symbol: str,
        stream: str,
        *,
        retention_floor: datetime,
        checked_at: datetime,
    ) -> None:
        """Close gaps that public REST can no longer fully reconstruct.

        The original gap remains in place and receives only its terminal
        recovery state. A separate immutable SOURCE_RETENTION_LIMIT gap binds
        the reason and retention boundary so this transition is auditable.
        """

        floor = _utc(retention_floor)
        moment = _utc(checked_at)
        unresolved = self.operations.gaps(
            symbol=symbol, stream=stream, unresolved_only=True
        )
        existing_ids = {
            gap.gap_id for gap in self.operations.gaps(symbol=symbol, stream=stream)
        }
        for gap in unresolved:
            if not gap.recoverable or gap.start_time >= floor:
                continue
            evidence_id = _identity(
                gap.gap_id,
                GapReason.SOURCE_RETENTION_LIMIT.value,
                prefix="gap-retention",
            )
            if evidence_id not in existing_ids:
                unavailable_end = min(gap.end_time, floor)
                evidence = DataGap(
                    gap_id=evidence_id,
                    source=gap.source,
                    symbol=gap.symbol,
                    stream=gap.stream,
                    start_time=gap.start_time,
                    end_time=unavailable_end,
                    reason=GapReason.SOURCE_RETENTION_LIMIT,
                    recoverable=False,
                    recovery_attempted=True,
                    recovery_status=GapRecoveryStatus.UNRECOVERABLE,
                    created_at=moment,
                    resolved_at=moment,
                    details={
                        "original_gap_id": gap.gap_id,
                        "retention_floor": floor.isoformat(),
                        "original_reason": gap.reason.value,
                    },
                )
                self.operations.save_gap(evidence)
                existing_ids.add(evidence_id)
                self._alert(
                    "SOURCE_RETENTION_LIMIT",
                    AlertSeverity.WARNING,
                    f"Gap {gap.gap_id} can no longer be fully recovered from public history.",
                    symbol=gap.symbol,
                    stream=gap.stream,
                )
            self.operations.resolve_gap(
                gap.gap_id,
                GapRecoveryStatus.UNRECOVERABLE,
                resolved_at=moment,
            )

    def _update_operational_views(self, cycle, checkpoint) -> None:
        """Persist readiness and completed-day summaries without starting research."""

        from .health import ArchiveHealthService
        from .readiness import evaluate_archive_readiness

        health = ArchiveHealthService(
            operations=self.operations, low_frequency=self.low_store,
            raw_archive=self.raw_archive,
            historical_store=getattr(self.historical, "store", None),
            clock=self.clock,
        )
        rows = health.all_symbols(period=self.config.period)
        evaluate_archive_readiness(
            rows, evaluated_at=cycle.ended_at,
            operations=self.operations,
            raw_archive=self.raw_archive,
            fingerprint_integrity=getattr(self, "_fingerprint_integrity_ok", False),
        )
        previous = self._last_checkpoint
        if previous is None or previous.updated_at.date() >= cycle.ended_at.date():
            return
        day = previous.updated_at.date()
        while day < cycle.ended_at.date():
            for symbol in self.config.symbols:
                try:
                    summary = health.generate_daily_summary(symbol, day)
                    fingerprints = summary.dataset_fingerprints
                    if fingerprints:
                        from .operations import DailyDatasetSeal
                        feature_versions = (
                            ("derivatives-features-v1",)
                            if self.operations.feature_progress(
                                symbol, "derivatives-features-v1"
                            ) is not None
                            else ()
                        )
                        self.operations.save_daily_seal(DailyDatasetSeal.build(
                            day=day, symbol=symbol,
                            manifest_fingerprints=fingerprints,
                            feature_versions=feature_versions,
                            created_at=cycle.ended_at,
                        ))
                except ValueError:
                    # Existing completed-day evidence is immutable. A changed
                    # calculation requires a new summary policy version.
                    pass
            day += timedelta(days=1)

    def _alert(self, event, severity, message, *, symbol=None, stream=None) -> None:
        moment = _utc(self.clock())
        value = LocalAlert(
            alert_id=_identity(self.collector_id, event, symbol, stream, moment.isoformat(), prefix="alert"),
            timestamp=moment, severity=severity, event=event, message=message,
            collector_id=self.collector_id, symbol=symbol, stream=stream,
        )
        self.operations.emit_alert(value)
        self.logger.emit(
            event=event, severity=severity.value, collector_id=self.collector_id,
            symbol=symbol, stream=stream, details={"message": message},
        )

    def _install_signal_handlers(self):
        if threading.current_thread() is not threading.main_thread():
            return {}
        previous = {}
        for code in (signal.SIGINT, signal.SIGTERM):
            previous[code] = signal.getsignal(code)
            signal.signal(code, lambda *_: self.request_stop("OS_SIGNAL"))
        return previous

    @staticmethod
    def _restore_signal_handlers(previous) -> None:
        if threading.current_thread() is threading.main_thread():
            for code, handler in previous.items():
                signal.signal(code, handler)


__all__ = [
    "ArchiveServiceConfig", "ArchiveWatchdog", "ContinuousDerivativesArchiveService",
    "CycleCollectionResult", "DEFAULT_STREAMS", "DEFAULT_SYMBOLS", "ServiceRunResult",
]
