"""Durable operational state for the Phase 4C derivatives archive.

This module deliberately keeps mutable service state outside the immutable raw
evidence stores.  It contains no exchange credentials and performs no trading.
All timestamps are UTC and every state-changing operation is transactional.
"""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import shutil
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Iterator, Mapping, Sequence


OPERATIONS_SCHEMA_VERSION = 4
OPERATIONS_DATASET_VERSION = "derivatives-archive-operations-v1"
DAILY_SUMMARY_POLICY_VERSION = "derivatives-daily-summary-v4"
DAILY_OPERATIONS_POLICY_VERSION = "derivatives-daily-operations-v1"
REGIME_CATALOG_VERSION = "derivatives-regime-catalog-v1"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime, name: str = "timestamp") -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware UTC.")
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else _utc(value).isoformat()


def _from_iso(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value).astimezone(timezone.utc)


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


class CollectorMode(str, Enum):
    ONCE = "ONCE"
    BOUNDED = "BOUNDED"
    CONTINUOUS = "CONTINUOUS"


class CollectorStatus(str, Enum):
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    DEGRADED = "DEGRADED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    FAILED = "FAILED"


class ServiceState(str, Enum):
    """Persisted state of the Phase 4D process supervisor.

    This is intentionally separate from :class:`CollectorStatus`: a
    collector can be stopped while its supervisor is backing off before a
    bounded restart.
    """

    STOPPED = "STOPPED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    DEGRADED = "DEGRADED"
    RESTARTING = "RESTARTING"
    FAILED = "FAILED"
    STOPPING = "STOPPING"


class FeedHealth(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    STALE = "STALE"
    FAILED = "FAILED"
    SOURCE_LIMITED = "SOURCE_LIMITED"
    UNAVAILABLE = "UNAVAILABLE"


class GapReason(str, Enum):
    NETWORK_OUTAGE = "NETWORK_OUTAGE"
    BINANCE_DISCONNECT = "BINANCE_DISCONNECT"
    SOURCE_RETENTION_LIMIT = "SOURCE_RETENTION_LIMIT"
    ORDERBOOK_SEQUENCE_BREAK = "ORDERBOOK_SEQUENCE_BREAK"
    LOCAL_PROCESS_DOWN = "LOCAL_PROCESS_DOWN"
    HOST_OFFLINE = "HOST_OFFLINE"
    STORAGE_FAILURE = "STORAGE_FAILURE"
    BACKPRESSURE_DROP = "BACKPRESSURE_DROP"
    UNKNOWN = "UNKNOWN"


class GapRecoveryStatus(str, Enum):
    OPEN = "OPEN"
    RECOVERED = "RECOVERED"
    PARTIALLY_RECOVERED = "PARTIALLY_RECOVERED"
    UNRECOVERABLE = "UNRECOVERABLE"


class AlertSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class RuntimeState(str, Enum):
    CONNECTED = "CONNECTED"
    DISCONNECTED = "DISCONNECTED"
    BOOK_VALID = "BOOK_VALID"
    BOOK_INVALID = "BOOK_INVALID"


class FingerprintAuditStatus(str, Enum):
    PASS = "PASS"
    MISSING = "MISSING"
    MODIFIED = "MODIFIED"
    CORRUPT = "CORRUPT"
    SCHEMA_MISMATCH = "SCHEMA_MISMATCH"


class LeaseUnavailableError(RuntimeError):
    """Raised when another non-stale collector owns the archive lease."""


@dataclass(frozen=True)
class CollectorLease:
    archive_id: str
    owner_id: str
    acquired_at: datetime
    heartbeat_at: datetime
    expires_at: datetime
    stale_owner_recovered: str | None = None

    def __post_init__(self) -> None:
        for name in ("acquired_at", "heartbeat_at", "expires_at"):
            object.__setattr__(self, name, _utc(getattr(self, name), name))
        if self.expires_at <= self.heartbeat_at:
            raise ValueError("Lease expiry must follow its heartbeat.")


@dataclass(frozen=True)
class CollectorCheckpoint:
    archive_id: str
    collector_id: str
    updated_at: datetime
    last_successful_timestamps: Mapping[str, str] = field(default_factory=dict)
    last_oi_observation: Mapping[str, str] = field(default_factory=dict)
    last_taker_observation: Mapping[str, str] = field(default_factory=dict)
    last_aggregate_trade_ids: Mapping[str, int] = field(default_factory=dict)
    orderbook_sequences: Mapping[str, int] = field(default_factory=dict)
    partition_state: Mapping[str, str] = field(default_factory=dict)
    heartbeat_at: datetime | None = None
    shutdown_reason: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "updated_at", _utc(self.updated_at, "updated_at"))
        if self.heartbeat_at is not None:
            object.__setattr__(self, "heartbeat_at", _utc(self.heartbeat_at, "heartbeat_at"))


@dataclass(frozen=True)
class CollectorHeartbeat:
    collector_id: str
    timestamp: datetime
    status: CollectorStatus
    rest_health: FeedHealth
    websocket_health: FeedHealth
    storage_health: FeedHealth
    last_events: Mapping[str, str] = field(default_factory=dict)
    queue_size: int = 0
    queue_capacity: int = 0
    dropped_events: int = 0
    retry_count: int = 0
    receive_latency_ms: float | None = None
    write_latency_ms: float | None = None
    stream_health: Mapping[str, FeedHealth] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _utc(self.timestamp))
        object.__setattr__(
            self,
            "stream_health",
            {
                str(key): FeedHealth(value)
                for key, value in self.stream_health.items()
            },
        )
        for name in ("queue_size", "queue_capacity", "dropped_events", "retry_count"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} cannot be negative.")


@dataclass(frozen=True)
class DataGap:
    gap_id: str
    source: str
    symbol: str
    stream: str
    start_time: datetime
    end_time: datetime
    reason: GapReason
    recoverable: bool
    recovery_attempted: bool = False
    recovery_status: GapRecoveryStatus = GapRecoveryStatus.OPEN
    created_at: datetime = field(default_factory=utc_now)
    resolved_at: datetime | None = None
    details: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("start_time", "end_time", "created_at"):
            object.__setattr__(self, name, _utc(getattr(self, name), name))
        if self.resolved_at is not None:
            object.__setattr__(self, "resolved_at", _utc(self.resolved_at, "resolved_at"))
        if self.end_time < self.start_time:
            raise ValueError("Gap end cannot precede start.")
        if self.recovery_status is not GapRecoveryStatus.OPEN and self.resolved_at is None:
            raise ValueError("Resolved recovery status requires resolved_at.")

    @property
    def duration_seconds(self) -> float:
        return (self.end_time - self.start_time).total_seconds()


@dataclass(frozen=True)
class StreamRuntimeInterval:
    interval_id: str
    collector_id: str
    source: str
    symbol: str
    stream: str
    state: RuntimeState
    start_time: datetime
    end_time: datetime
    details: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "start_time", _utc(self.start_time, "start_time"))
        object.__setattr__(self, "end_time", _utc(self.end_time, "end_time"))
        if self.end_time < self.start_time:
            raise ValueError("Runtime interval end cannot precede start.")


@dataclass(frozen=True)
class ReconnectOutage:
    outage_id: str
    collector_id: str
    source: str
    symbol: str
    stream: str
    disconnected_at: datetime
    reconnected_at: datetime | None
    attempt_count: int
    reason: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "disconnected_at", _utc(self.disconnected_at))
        if self.reconnected_at is not None:
            object.__setattr__(self, "reconnected_at", _utc(self.reconnected_at))
            if self.reconnected_at < self.disconnected_at:
                raise ValueError("Reconnect cannot precede disconnect.")
        if self.attempt_count < 0:
            raise ValueError("attempt_count cannot be negative.")

    @property
    def duration_seconds(self) -> float | None:
        if self.reconnected_at is None:
            return None
        return (self.reconnected_at - self.disconnected_at).total_seconds()


@dataclass(frozen=True)
class OperationalMetric:
    collector_id: str
    timestamp: datetime
    symbol: str
    stream: str
    events_received: int = 0
    events_written: int = 0
    events_dropped: int = 0
    rows_archived: int = 0
    reconnects: int = 0
    resyncs: int = 0
    gap_count: int = 0
    storage_bytes: int = 0
    queue_size: int = 0
    queue_capacity: int = 0
    receive_latency_ms: float | None = None
    write_latency_ms: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _utc(self.timestamp))
        numeric = (
            "events_received", "events_written", "events_dropped", "rows_archived",
            "reconnects", "resyncs", "gap_count", "storage_bytes", "queue_size",
            "queue_capacity",
        )
        if any(getattr(self, name) < 0 for name in numeric):
            raise ValueError("Operational metric counters cannot be negative.")


@dataclass(frozen=True)
class LocalAlert:
    alert_id: str
    timestamp: datetime
    severity: AlertSeverity
    event: str
    message: str
    collector_id: str | None = None
    symbol: str | None = None
    stream: str | None = None
    details: Mapping[str, object] = field(default_factory=dict)
    acknowledged_at: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _utc(self.timestamp))
        if self.acknowledged_at is not None:
            object.__setattr__(self, "acknowledged_at", _utc(self.acknowledged_at))


@dataclass(frozen=True)
class StorageHealth:
    checked_at: datetime
    archive_bytes: int
    free_bytes: int
    free_pct: float
    sqlite_ok: bool
    manifest_ok: bool
    warning: bool
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class ServiceStatus:
    """Durable identity and health of one local service-runner instance."""

    service_instance_id: str
    archive_id: str
    collector_instance_id: str | None
    pid: int
    started_at: datetime
    last_state_change: datetime
    state: ServiceState
    restart_count: int = 0
    crash_count: int = 0
    last_exit_code: int | None = None
    last_failure_reason: str | None = None
    last_successful_heartbeat: datetime | None = None
    telemetry: Mapping[str, int | float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("started_at", "last_state_change"):
            object.__setattr__(self, name, _utc(getattr(self, name), name))
        if self.last_successful_heartbeat is not None:
            object.__setattr__(
                self,
                "last_successful_heartbeat",
                _utc(self.last_successful_heartbeat, "last_successful_heartbeat"),
            )
        object.__setattr__(self, "state", ServiceState(self.state))
        if not self.service_instance_id.strip() or not self.archive_id.strip():
            raise ValueError("Service and archive identities cannot be empty.")
        if self.pid <= 0:
            raise ValueError("Service PID must be positive.")
        if self.last_state_change < self.started_at:
            raise ValueError("Service state change cannot predate service start.")
        if self.restart_count < 0 or self.crash_count < 0:
            raise ValueError("Service restart/crash counters cannot be negative.")
        normalized: dict[str, int | float] = {}
        for key, value in self.telemetry.items():
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise ValueError("Service telemetry values must be numeric.")
            if value < 0:
                raise ValueError("Service telemetry counters cannot be negative.")
            normalized[str(key)] = value
        object.__setattr__(self, "telemetry", normalized)

    @property
    def active(self) -> bool:
        return self.state in {
            ServiceState.STARTING,
            ServiceState.RUNNING,
            ServiceState.DEGRADED,
            ServiceState.RESTARTING,
            ServiceState.STOPPING,
        }


@dataclass(frozen=True)
class DailyOperationsSummary:
    """Immutable UTC-day summary of the collection *process* itself."""

    day: date
    archive_id: str
    created_at: datetime
    service_uptime_pct: float
    orderbook_valid_pct: float | None
    aggregate_trade_connected_pct: float | None
    liquidation_connected_pct: float | None
    critical_alert_count: int
    warning_count: int
    unresolved_gap_count: int
    restart_count: int
    events_received: int
    events_written: int
    events_dropped: int
    bytes_written: int
    archive_bytes: int
    readiness_day: float
    policy_version: str = DAILY_OPERATIONS_POLICY_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "created_at", _utc(self.created_at, "created_at"))
        if not self.archive_id.strip():
            raise ValueError("archive_id cannot be empty.")
        percentages = (
            self.service_uptime_pct,
            self.orderbook_valid_pct,
            self.aggregate_trade_connected_pct,
            self.liquidation_connected_pct,
        )
        if any(value is not None and not 0 <= value <= 100 for value in percentages):
            raise ValueError("Operational percentages must be within [0, 100].")
        counters = (
            self.critical_alert_count,
            self.warning_count,
            self.unresolved_gap_count,
            self.restart_count,
            self.events_received,
            self.events_written,
            self.events_dropped,
            self.bytes_written,
            self.archive_bytes,
        )
        if any(value < 0 for value in counters) or self.readiness_day < 0:
            raise ValueError("Operational summary counters cannot be negative.")

    @property
    def fingerprint(self) -> str:
        payload = asdict(self)
        payload["day"] = self.day.isoformat()
        payload["created_at"] = self.created_at.isoformat()
        return hashlib.sha256(_json(payload).encode()).hexdigest()


@dataclass(frozen=True)
class FingerprintAudit:
    audit_id: str
    timestamp: datetime
    dataset_id: str
    expected_fingerprint: str
    observed_fingerprint: str | None
    status: FingerprintAuditStatus
    relative_path: str | None
    details: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _utc(self.timestamp))


@dataclass(frozen=True)
class DailyArchiveSummary:
    day: date
    symbol: str
    oi_coverage_pct: float | None
    taker_coverage_pct: float | None
    agg_trade_connected_pct: float | None
    liquidation_connected_pct: float | None
    orderbook_valid_pct: float | None
    gap_count: int
    largest_gap_seconds: float
    status: FeedHealth
    created_at: datetime = field(default_factory=utc_now)
    policy_version: str = DAILY_SUMMARY_POLICY_VERSION
    row_counts_by_stream: Mapping[str, int] = field(default_factory=dict)
    coverage_by_stream: Mapping[str, float | None] = field(default_factory=dict)
    dataset_fingerprints: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "created_at", _utc(self.created_at))
        if any(int(value) < 0 for value in self.row_counts_by_stream.values()):
            raise ValueError("Daily stream row counts cannot be negative.")
        object.__setattr__(
            self, "row_counts_by_stream",
            {str(key): int(value) for key, value in self.row_counts_by_stream.items()},
        )
        object.__setattr__(
            self, "coverage_by_stream",
            {str(key): value for key, value in self.coverage_by_stream.items()},
        )
        object.__setattr__(
            self, "dataset_fingerprints", tuple(sorted(self.dataset_fingerprints)),
        )

    @property
    def fingerprint(self) -> str:
        payload = asdict(self)
        payload["day"] = self.day.isoformat()
        payload["created_at"] = self.created_at.isoformat()
        payload["status"] = self.status.value
        return hashlib.sha256(_json(payload).encode()).hexdigest()


@dataclass(frozen=True)
class DailyDatasetSeal:
    seal_id: str
    day: date
    symbol: str
    created_at: datetime
    manifest_fingerprints: tuple[str, ...]
    feature_versions: tuple[str, ...]
    fingerprint: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "created_at", _utc(self.created_at))

    @classmethod
    def build(
        cls,
        *,
        day: date,
        symbol: str,
        manifest_fingerprints: Iterable[str],
        feature_versions: Iterable[str] = (),
        created_at: datetime | None = None,
    ) -> "DailyDatasetSeal":
        manifests = tuple(sorted(manifest_fingerprints))
        versions = tuple(sorted(feature_versions))
        identity = _json({
            "day": day.isoformat(), "symbol": symbol.upper(),
            "manifests": manifests, "features": versions,
        })
        fingerprint = hashlib.sha256(identity.encode()).hexdigest()
        return cls(
            seal_id=f"seal-{day.isoformat()}-{symbol.upper()}-{fingerprint[:16]}",
            day=day,
            symbol=symbol.upper(),
            created_at=created_at or utc_now(),
            manifest_fingerprints=manifests,
            feature_versions=versions,
            fingerprint=fingerprint,
        )


@dataclass(frozen=True)
class FeatureProgress:
    symbol: str
    feature_version: str
    last_raw_input: str | None
    last_derived_timestamp: datetime | None
    updated_at: datetime
    dataset_fingerprint: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "updated_at", _utc(self.updated_at))
        if self.last_derived_timestamp is not None:
            object.__setattr__(
                self, "last_derived_timestamp", _utc(self.last_derived_timestamp)
            )


@dataclass(frozen=True)
class FeatureComponentProgress:
    """Readiness evidence for one independently derived feature family."""

    symbol: str
    feature_version: str
    component: str
    start_time: datetime
    end_time: datetime
    updated_at: datetime
    row_count: int
    dataset_fingerprint: str
    source_fingerprints: tuple[str, ...]
    point_in_time_integrity: bool = True

    def __post_init__(self) -> None:
        for name in ("start_time", "end_time", "updated_at"):
            object.__setattr__(self, name, _utc(getattr(self, name), name))
        if self.end_time <= self.start_time:
            raise ValueError("Feature component progress requires start < end.")
        if self.row_count < 0:
            raise ValueError("Feature component row_count cannot be negative.")
        if len(self.dataset_fingerprint) != 64:
            raise ValueError("Feature component fingerprint must be SHA-256.")
        fingerprints = tuple(sorted(set(self.source_fingerprints)))
        if not fingerprints or any(len(value) != 64 for value in fingerprints):
            raise ValueError(
                "Feature component source fingerprints must be non-empty SHA-256 values."
            )
        symbol = self.symbol.strip().upper()
        component = self.component.strip().upper()
        if not symbol or not component or not self.feature_version.strip():
            raise ValueError("Feature component identity cannot be empty.")
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "component", component)
        object.__setattr__(self, "source_fingerprints", fingerprints)


@dataclass(frozen=True)
class MarketRegimeEvidence:
    """Versioned, deterministic, point-in-time regime catalog entry."""

    evidence_id: str
    symbol: str
    regime: str
    start_time: datetime
    end_time: datetime
    available_at: datetime
    source_dataset_fingerprints: tuple[str, ...]
    method: str
    catalog_version: str = REGIME_CATALOG_VERSION
    fingerprint: str = ""

    def __post_init__(self) -> None:
        for name in ("start_time", "end_time", "available_at"):
            object.__setattr__(self, name, _utc(getattr(self, name), name))
        if self.end_time <= self.start_time:
            raise ValueError("Regime evidence requires start < end.")
        if self.available_at < self.end_time:
            raise ValueError("Regime evidence cannot be available before its interval ends.")
        if self.catalog_version != REGIME_CATALOG_VERSION:
            raise ValueError("Changed regime classification requires a new catalog version.")
        fingerprints = tuple(sorted(set(self.source_dataset_fingerprints)))
        if not fingerprints or any(len(value) != 64 for value in fingerprints):
            raise ValueError("Regime evidence requires source SHA-256 fingerprints.")
        symbol = self.symbol.strip().upper()
        regime = self.regime.strip().upper()
        method = self.method.strip()
        if not self.evidence_id.strip() or not symbol or not regime or not method:
            raise ValueError("Regime evidence identity, label, and method cannot be empty.")
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "regime", regime)
        object.__setattr__(self, "method", method)
        object.__setattr__(self, "source_dataset_fingerprints", fingerprints)
        payload = {
            "evidence_id": self.evidence_id,
            "symbol": symbol,
            "regime": regime,
            "start_time": self.start_time.isoformat(),
            "end_time": self.end_time.isoformat(),
            "available_at": self.available_at.isoformat(),
            "source_dataset_fingerprints": fingerprints,
            "method": method,
            "catalog_version": self.catalog_version,
        }
        expected = hashlib.sha256(_json(payload).encode()).hexdigest()
        if self.fingerprint and self.fingerprint != expected:
            raise ValueError("Regime evidence fingerprint does not match content.")
        object.__setattr__(self, "fingerprint", expected)


@dataclass(frozen=True)
class DerivativesResearchDatasetSeal:
    """Versioned evidence manifest created only after readiness is satisfied."""

    dataset_id: str
    dataset_version: str
    start_time: datetime
    end_time: datetime
    symbols: tuple[str, ...]
    raw_archive_fingerprints: tuple[str, ...]
    feature_versions: tuple[str, ...]
    coverage: Mapping[str, float]
    unresolved_gap_count: int
    quality_status: str
    created_at: datetime
    feature_fingerprints: tuple[str, ...] = ()
    readiness_report_fingerprint: str = ""
    regime_evidence_fingerprints: tuple[str, ...] = ()
    fingerprint: str = ""

    def __post_init__(self) -> None:
        for name in ("start_time", "end_time", "created_at"):
            object.__setattr__(self, name, _utc(getattr(self, name), name))
        if self.end_time <= self.start_time:
            raise ValueError("Research dataset seal requires start < end.")
        if self.unresolved_gap_count < 0:
            raise ValueError("unresolved_gap_count cannot be negative.")
        payload = {
            "dataset_id": self.dataset_id, "dataset_version": self.dataset_version,
            "start_time": self.start_time.isoformat(), "end_time": self.end_time.isoformat(),
            "symbols": sorted(self.symbols),
            "raw_archive_fingerprints": sorted(self.raw_archive_fingerprints),
            "feature_versions": sorted(self.feature_versions),
            "feature_fingerprints": sorted(self.feature_fingerprints),
            "readiness_report_fingerprint": self.readiness_report_fingerprint,
            "regime_evidence_fingerprints": sorted(self.regime_evidence_fingerprints),
            "coverage": dict(sorted(self.coverage.items())),
            "unresolved_gap_count": self.unresolved_gap_count,
            "quality_status": self.quality_status,
        }
        expected = hashlib.sha256(_json(payload).encode()).hexdigest()
        if self.fingerprint and self.fingerprint != expected:
            raise ValueError("Research dataset fingerprint does not match content.")
        object.__setattr__(self, "fingerprint", expected)


class ArchiveOperationsStore:
    """SQLite-backed operational registry with atomic lease semantics."""

    def __init__(self, path: str | Path, *, clock: Callable[[], datetime] = utc_now) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """Yield one transactional connection and always release its handle."""

        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS archive_leases (
                    archive_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                    acquired_at TEXT NOT NULL, heartbeat_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS collector_checkpoints (
                    archive_id TEXT PRIMARY KEY, collector_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL, last_successful_json TEXT NOT NULL,
                    last_oi_json TEXT NOT NULL, last_taker_json TEXT NOT NULL,
                    last_agg_json TEXT NOT NULL, orderbook_json TEXT NOT NULL,
                    partition_json TEXT NOT NULL, heartbeat_at TEXT,
                    shutdown_reason TEXT
                );
                CREATE TABLE IF NOT EXISTS collector_heartbeats (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, collector_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL, status TEXT NOT NULL,
                    rest_health TEXT NOT NULL, websocket_health TEXT NOT NULL,
                    storage_health TEXT NOT NULL, last_events_json TEXT NOT NULL,
                    queue_size INTEGER NOT NULL, queue_capacity INTEGER NOT NULL,
                    dropped_events INTEGER NOT NULL, retry_count INTEGER NOT NULL,
                    receive_latency_ms REAL, write_latency_ms REAL,
                    stream_health_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_heartbeat_latest
                    ON collector_heartbeats(collector_id, timestamp DESC);
                CREATE TABLE IF NOT EXISTS stream_runtime_intervals (
                    interval_id TEXT PRIMARY KEY, collector_id TEXT NOT NULL,
                    source TEXT NOT NULL, symbol TEXT NOT NULL, stream TEXT NOT NULL,
                    state TEXT NOT NULL, start_time TEXT NOT NULL,
                    end_time TEXT NOT NULL, details_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runtime_lookup
                    ON stream_runtime_intervals(symbol, stream, state, start_time);
                CREATE TABLE IF NOT EXISTS reconnect_outages (
                    outage_id TEXT PRIMARY KEY, collector_id TEXT NOT NULL,
                    source TEXT NOT NULL, symbol TEXT NOT NULL, stream TEXT NOT NULL,
                    disconnected_at TEXT NOT NULL, reconnected_at TEXT,
                    attempt_count INTEGER NOT NULL, reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS data_gaps (
                    gap_id TEXT PRIMARY KEY, source TEXT NOT NULL, symbol TEXT NOT NULL,
                    stream TEXT NOT NULL, start_time TEXT NOT NULL,
                    end_time TEXT NOT NULL, reason TEXT NOT NULL,
                    recoverable INTEGER NOT NULL, recovery_attempted INTEGER NOT NULL,
                    recovery_status TEXT NOT NULL, created_at TEXT NOT NULL,
                    resolved_at TEXT, details_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_gap_lookup
                    ON data_gaps(symbol, stream, recovery_status, start_time);
                CREATE TABLE IF NOT EXISTS operational_metrics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, collector_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL, symbol TEXT NOT NULL, stream TEXT NOT NULL,
                    events_received INTEGER NOT NULL, events_written INTEGER NOT NULL,
                    events_dropped INTEGER NOT NULL, rows_archived INTEGER NOT NULL,
                    reconnects INTEGER NOT NULL, resyncs INTEGER NOT NULL,
                    gap_count INTEGER NOT NULL, storage_bytes INTEGER NOT NULL,
                    queue_size INTEGER NOT NULL, queue_capacity INTEGER NOT NULL,
                    receive_latency_ms REAL, write_latency_ms REAL
                );
                CREATE TABLE IF NOT EXISTS local_alerts (
                    alert_id TEXT PRIMARY KEY, timestamp TEXT NOT NULL,
                    severity TEXT NOT NULL, event TEXT NOT NULL, message TEXT NOT NULL,
                    collector_id TEXT, symbol TEXT, stream TEXT,
                    details_json TEXT NOT NULL, acknowledged_at TEXT
                );
                CREATE TABLE IF NOT EXISTS fingerprint_audits (
                    audit_id TEXT PRIMARY KEY, timestamp TEXT NOT NULL,
                    dataset_id TEXT NOT NULL, expected_fingerprint TEXT NOT NULL,
                    observed_fingerprint TEXT, status TEXT NOT NULL,
                    relative_path TEXT, details TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS daily_archive_summaries (
                    day TEXT NOT NULL, symbol TEXT NOT NULL, payload_json TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, PRIMARY KEY(day, symbol)
                );
                CREATE TABLE IF NOT EXISTS daily_archive_summaries_versioned (
                    day TEXT NOT NULL, symbol TEXT NOT NULL,
                    policy_version TEXT NOT NULL, payload_json TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    PRIMARY KEY(day, symbol, policy_version)
                );
                CREATE TABLE IF NOT EXISTS daily_dataset_seals (
                    seal_id TEXT PRIMARY KEY, day TEXT NOT NULL, symbol TEXT NOT NULL,
                    created_at TEXT NOT NULL, manifest_fingerprints_json TEXT NOT NULL,
                    feature_versions_json TEXT NOT NULL, fingerprint TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS feature_progress (
                    symbol TEXT NOT NULL, feature_version TEXT NOT NULL,
                    last_raw_input TEXT, last_derived_timestamp TEXT,
                    updated_at TEXT NOT NULL, dataset_fingerprint TEXT,
                    PRIMARY KEY(symbol, feature_version)
                );
                CREATE TABLE IF NOT EXISTS feature_raw_inputs (
                    symbol TEXT NOT NULL, feature_version TEXT NOT NULL,
                    raw_input TEXT NOT NULL, raw_fingerprint TEXT NOT NULL,
                    processed_at TEXT NOT NULL,
                    PRIMARY KEY(symbol, feature_version, raw_input)
                );
                CREATE TABLE IF NOT EXISTS feature_component_progress (
                    symbol TEXT NOT NULL, feature_version TEXT NOT NULL,
                    component TEXT NOT NULL, start_time TEXT NOT NULL,
                    end_time TEXT NOT NULL, updated_at TEXT NOT NULL,
                    row_count INTEGER NOT NULL, dataset_fingerprint TEXT NOT NULL,
                    source_fingerprints_json TEXT NOT NULL,
                    point_in_time_integrity INTEGER NOT NULL,
                    PRIMARY KEY(symbol, feature_version, component)
                );
                CREATE TABLE IF NOT EXISTS market_regime_evidence (
                    evidence_id TEXT NOT NULL, catalog_version TEXT NOT NULL,
                    symbol TEXT NOT NULL, regime TEXT NOT NULL,
                    start_time TEXT NOT NULL, end_time TEXT NOT NULL,
                    available_at TEXT NOT NULL,
                    source_fingerprints_json TEXT NOT NULL,
                    method TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    PRIMARY KEY(evidence_id, catalog_version)
                );
                CREATE TABLE IF NOT EXISTS stop_requests (
                    archive_id TEXT PRIMARY KEY, requested_at TEXT NOT NULL,
                    requested_by TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS readiness_reports (
                    report_id TEXT PRIMARY KEY, policy_version TEXT NOT NULL,
                    evaluated_at TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_dataset_seals (
                    dataset_id TEXT NOT NULL, dataset_version TEXT NOT NULL,
                    payload_json TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    PRIMARY KEY(dataset_id, dataset_version)
                );
                CREATE TABLE IF NOT EXISTS service_instances (
                    service_instance_id TEXT PRIMARY KEY,
                    archive_id TEXT NOT NULL,
                    collector_instance_id TEXT,
                    pid INTEGER NOT NULL,
                    started_at TEXT NOT NULL,
                    last_state_change TEXT NOT NULL,
                    state TEXT NOT NULL,
                    restart_count INTEGER NOT NULL,
                    crash_count INTEGER NOT NULL,
                    last_exit_code INTEGER,
                    last_failure_reason TEXT,
                    last_successful_heartbeat TEXT,
                    telemetry_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_service_instances_latest
                    ON service_instances(archive_id, started_at DESC);
                CREATE TABLE IF NOT EXISTS service_state_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    service_instance_id TEXT NOT NULL,
                    archive_id TEXT NOT NULL,
                    collector_instance_id TEXT,
                    pid INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    restart_count INTEGER NOT NULL,
                    crash_count INTEGER NOT NULL,
                    last_exit_code INTEGER,
                    failure_reason TEXT,
                    telemetry_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_service_state_history
                    ON service_state_history(service_instance_id, timestamp);
                CREATE TABLE IF NOT EXISTS service_stop_requests (
                    archive_id TEXT PRIMARY KEY,
                    service_instance_id TEXT NOT NULL,
                    pid INTEGER NOT NULL,
                    service_started_at TEXT NOT NULL,
                    requested_at TEXT NOT NULL,
                    requested_by TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS daily_operations_summaries (
                    day TEXT NOT NULL,
                    archive_id TEXT NOT NULL,
                    policy_version TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    PRIMARY KEY(day, archive_id, policy_version)
                );
                """
            )
            heartbeat_columns = {
                str(row[1])
                for row in c.execute("PRAGMA table_info(collector_heartbeats)")
            }
            if "stream_health_json" not in heartbeat_columns:
                c.execute(
                    "ALTER TABLE collector_heartbeats ADD COLUMN "
                    "stream_health_json TEXT NOT NULL DEFAULT '{}'"
                )
            c.execute(f"PRAGMA user_version={OPERATIONS_SCHEMA_VERSION}")

    def acquire_lease(
        self,
        archive_id: str,
        owner_id: str,
        *,
        ttl: timedelta = timedelta(seconds=45),
        now: datetime | None = None,
    ) -> CollectorLease:
        moment = _utc(now or self._clock())
        if ttl.total_seconds() <= 0:
            raise ValueError("Lease ttl must be positive.")
        expires = moment + ttl
        connection = self._connect()
        stale_owner: str | None = None
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM archive_leases WHERE archive_id=?", (archive_id,)
            ).fetchone()
            if row is not None:
                current_expiry = _from_iso(str(row["expires_at"]))
                assert current_expiry is not None
                if str(row["owner_id"]) != owner_id and current_expiry > moment:
                    raise LeaseUnavailableError(
                        f"Archive {archive_id!r} is owned by {row['owner_id']!r} until {current_expiry.isoformat()}."
                    )
                if str(row["owner_id"]) != owner_id:
                    stale_owner = str(row["owner_id"])
            connection.execute(
                """INSERT INTO archive_leases
                   (archive_id, owner_id, acquired_at, heartbeat_at, expires_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(archive_id) DO UPDATE SET owner_id=excluded.owner_id,
                   acquired_at=excluded.acquired_at, heartbeat_at=excluded.heartbeat_at,
                   expires_at=excluded.expires_at""",
                (archive_id, owner_id, _iso(moment), _iso(moment), _iso(expires)),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return CollectorLease(archive_id, owner_id, moment, moment, expires, stale_owner)

    def renew_lease(
        self,
        archive_id: str,
        owner_id: str,
        *,
        ttl: timedelta = timedelta(seconds=45),
        now: datetime | None = None,
    ) -> CollectorLease:
        moment = _utc(now or self._clock())
        expires = moment + ttl
        with self._connection() as c:
            row = c.execute(
                "SELECT * FROM archive_leases WHERE archive_id=?", (archive_id,)
            ).fetchone()
            if row is None or str(row["owner_id"]) != owner_id:
                raise LeaseUnavailableError("Lease is not owned by this collector.")
            old_expiry = _from_iso(str(row["expires_at"]))
            assert old_expiry is not None
            if old_expiry <= moment:
                raise LeaseUnavailableError("Lease expired before renewal.")
            c.execute(
                "UPDATE archive_leases SET heartbeat_at=?, expires_at=? WHERE archive_id=?",
                (_iso(moment), _iso(expires), archive_id),
            )
            acquired = _from_iso(str(row["acquired_at"]))
        assert acquired is not None
        return CollectorLease(archive_id, owner_id, acquired, moment, expires)

    def release_lease(self, archive_id: str, owner_id: str) -> bool:
        with self._connection() as c:
            result = c.execute(
                "DELETE FROM archive_leases WHERE archive_id=? AND owner_id=?",
                (archive_id, owner_id),
            )
        return result.rowcount == 1

    def current_lease(self, archive_id: str) -> CollectorLease | None:
        with self._connection() as c:
            row = c.execute(
                "SELECT * FROM archive_leases WHERE archive_id=?", (archive_id,)
            ).fetchone()
        if row is None:
            return None
        return CollectorLease(
            archive_id=str(row["archive_id"]), owner_id=str(row["owner_id"]),
            acquired_at=_from_iso(str(row["acquired_at"])),
            heartbeat_at=_from_iso(str(row["heartbeat_at"])),
            expires_at=_from_iso(str(row["expires_at"])),
        )

    def save_checkpoint(self, value: CollectorCheckpoint) -> None:
        with self._connection() as c:
            c.execute(
                """INSERT INTO collector_checkpoints VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(archive_id) DO UPDATE SET
                   collector_id=excluded.collector_id, updated_at=excluded.updated_at,
                   last_successful_json=excluded.last_successful_json,
                   last_oi_json=excluded.last_oi_json, last_taker_json=excluded.last_taker_json,
                   last_agg_json=excluded.last_agg_json, orderbook_json=excluded.orderbook_json,
                   partition_json=excluded.partition_json, heartbeat_at=excluded.heartbeat_at,
                   shutdown_reason=excluded.shutdown_reason""",
                (
                    value.archive_id, value.collector_id, _iso(value.updated_at),
                    _json(value.last_successful_timestamps), _json(value.last_oi_observation),
                    _json(value.last_taker_observation), _json(value.last_aggregate_trade_ids),
                    _json(value.orderbook_sequences), _json(value.partition_state),
                    _iso(value.heartbeat_at), value.shutdown_reason,
                ),
            )

    def load_checkpoint(self, archive_id: str) -> CollectorCheckpoint | None:
        with self._connection() as c:
            row = c.execute(
                "SELECT * FROM collector_checkpoints WHERE archive_id=?", (archive_id,)
            ).fetchone()
        if row is None:
            return None
        return CollectorCheckpoint(
            archive_id=str(row["archive_id"]), collector_id=str(row["collector_id"]),
            updated_at=_from_iso(str(row["updated_at"])),
            last_successful_timestamps=json.loads(str(row["last_successful_json"])),
            last_oi_observation=json.loads(str(row["last_oi_json"])),
            last_taker_observation=json.loads(str(row["last_taker_json"])),
            last_aggregate_trade_ids=json.loads(str(row["last_agg_json"])),
            orderbook_sequences=json.loads(str(row["orderbook_json"])),
            partition_state=json.loads(str(row["partition_json"])),
            heartbeat_at=_from_iso(row["heartbeat_at"]),
            shutdown_reason=row["shutdown_reason"],
        )

    def save_heartbeat(self, value: CollectorHeartbeat) -> None:
        with self._connection() as c:
            c.execute(
                """INSERT INTO collector_heartbeats (
                   collector_id,timestamp,status,rest_health,websocket_health,storage_health,
                   last_events_json,queue_size,queue_capacity,dropped_events,retry_count,
                   receive_latency_ms,write_latency_ms,stream_health_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    value.collector_id, _iso(value.timestamp), value.status.value,
                    value.rest_health.value, value.websocket_health.value,
                    value.storage_health.value, _json(value.last_events), value.queue_size,
                    value.queue_capacity, value.dropped_events, value.retry_count,
                    value.receive_latency_ms, value.write_latency_ms,
                    _json({key: status.value for key, status in value.stream_health.items()}),
                ),
            )

    def latest_heartbeat(self, collector_id: str | None = None) -> CollectorHeartbeat | None:
        query = "SELECT * FROM collector_heartbeats"
        params: tuple[object, ...] = ()
        if collector_id is not None:
            query += " WHERE collector_id=?"
            params = (collector_id,)
        query += " ORDER BY timestamp DESC, id DESC LIMIT 1"
        with self._connection() as c:
            row = c.execute(query, params).fetchone()
        if row is None:
            return None
        return CollectorHeartbeat(
            collector_id=str(row["collector_id"]), timestamp=_from_iso(str(row["timestamp"])),
            status=CollectorStatus(str(row["status"])),
            rest_health=FeedHealth(str(row["rest_health"])),
            websocket_health=FeedHealth(str(row["websocket_health"])),
            storage_health=FeedHealth(str(row["storage_health"])),
            last_events=json.loads(str(row["last_events_json"])),
            queue_size=int(row["queue_size"]), queue_capacity=int(row["queue_capacity"]),
            dropped_events=int(row["dropped_events"]), retry_count=int(row["retry_count"]),
            receive_latency_ms=row["receive_latency_ms"], write_latency_ms=row["write_latency_ms"],
            stream_health={
                key: FeedHealth(value)
                for key, value in json.loads(str(row["stream_health_json"])).items()
            },
        )

    def record_runtime(self, value: StreamRuntimeInterval) -> bool:
        with self._connection() as c:
            result = c.execute(
                "INSERT OR IGNORE INTO stream_runtime_intervals VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    value.interval_id, value.collector_id, value.source, value.symbol,
                    value.stream, value.state.value, _iso(value.start_time),
                    _iso(value.end_time), _json(value.details),
                ),
            )
        return result.rowcount == 1

    def runtime_intervals(
        self,
        *,
        symbol: str | None = None,
        stream: str | None = None,
        state: RuntimeState | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> tuple[StreamRuntimeInterval, ...]:
        clauses: list[str] = []
        values: list[object] = []
        for column, value in (("symbol", symbol), ("stream", stream)):
            if value is not None:
                clauses.append(f"{column}=?")
                values.append(value.upper() if column == "symbol" else value)
        if state is not None:
            clauses.append("state=?")
            values.append(state.value)
        if start is not None:
            clauses.append("end_time>=?")
            values.append(_iso(start))
        if end is not None:
            clauses.append("start_time<=?")
            values.append(_iso(end))
        query = "SELECT * FROM stream_runtime_intervals"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY start_time, interval_id"
        with self._connection() as c:
            rows = c.execute(query, tuple(values)).fetchall()
        return tuple(
            StreamRuntimeInterval(
                interval_id=str(row["interval_id"]), collector_id=str(row["collector_id"]),
                source=str(row["source"]), symbol=str(row["symbol"]), stream=str(row["stream"]),
                state=RuntimeState(str(row["state"])), start_time=_from_iso(str(row["start_time"])),
                end_time=_from_iso(str(row["end_time"])),
                details=json.loads(str(row["details_json"])),
            ) for row in rows
        )

    def save_gap(self, value: DataGap) -> bool:
        with self._connection() as c:
            existing = c.execute("SELECT * FROM data_gaps WHERE gap_id=?", (value.gap_id,)).fetchone()
            if existing is not None:
                current = self._gap(existing)
                if current != value:
                    raise ValueError("DataGap identity is immutable; use resolve_gap().")
                return False
            c.execute(
                "INSERT INTO data_gaps VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    value.gap_id, value.source, value.symbol.upper(), value.stream,
                    _iso(value.start_time), _iso(value.end_time), value.reason.value,
                    int(value.recoverable), int(value.recovery_attempted),
                    value.recovery_status.value, _iso(value.created_at), _iso(value.resolved_at),
                    _json(value.details),
                ),
            )
        return True

    def resolve_gap(
        self,
        gap_id: str,
        status: GapRecoveryStatus,
        *,
        attempted: bool = True,
        resolved_at: datetime | None = None,
    ) -> DataGap:
        if status is GapRecoveryStatus.OPEN:
            raise ValueError("resolve_gap requires a terminal recovery status.")
        moment = _utc(resolved_at or self._clock())
        with self._connection() as c:
            row = c.execute("SELECT * FROM data_gaps WHERE gap_id=?", (gap_id,)).fetchone()
            if row is None:
                raise KeyError(gap_id)
            c.execute(
                """UPDATE data_gaps SET recovery_attempted=?, recovery_status=?, resolved_at=?
                   WHERE gap_id=?""",
                (int(attempted), status.value, _iso(moment), gap_id),
            )
            row = c.execute("SELECT * FROM data_gaps WHERE gap_id=?", (gap_id,)).fetchone()
        return self._gap(row)

    @staticmethod
    def _gap(row: sqlite3.Row) -> DataGap:
        return DataGap(
            gap_id=str(row["gap_id"]), source=str(row["source"]), symbol=str(row["symbol"]),
            stream=str(row["stream"]), start_time=_from_iso(str(row["start_time"])),
            end_time=_from_iso(str(row["end_time"])), reason=GapReason(str(row["reason"])),
            recoverable=bool(row["recoverable"]),
            recovery_attempted=bool(row["recovery_attempted"]),
            recovery_status=GapRecoveryStatus(str(row["recovery_status"])),
            created_at=_from_iso(str(row["created_at"])), resolved_at=_from_iso(row["resolved_at"]),
            details=json.loads(str(row["details_json"])),
        )

    def gaps(
        self,
        *,
        symbol: str | None = None,
        stream: str | None = None,
        unresolved_only: bool = False,
    ) -> tuple[DataGap, ...]:
        clauses: list[str] = []
        values: list[object] = []
        if symbol is not None:
            clauses.append("symbol=?")
            values.append(symbol.upper())
        if stream is not None:
            clauses.append("stream=?")
            values.append(stream)
        if unresolved_only:
            clauses.append("recovery_status IN (?, ?)")
            values.extend((GapRecoveryStatus.OPEN.value, GapRecoveryStatus.PARTIALLY_RECOVERED.value))
        query = "SELECT * FROM data_gaps"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY start_time, gap_id"
        with self._connection() as c:
            rows = c.execute(query, tuple(values)).fetchall()
        return tuple(self._gap(row) for row in rows)

    def save_outage(self, value: ReconnectOutage) -> bool:
        with self._connection() as c:
            result = c.execute(
                "INSERT OR IGNORE INTO reconnect_outages VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    value.outage_id, value.collector_id, value.source, value.symbol.upper(),
                    value.stream, _iso(value.disconnected_at), _iso(value.reconnected_at),
                    value.attempt_count, value.reason,
                ),
            )
        return result.rowcount == 1

    def outages(self, *, symbol: str | None = None, stream: str | None = None) -> tuple[ReconnectOutage, ...]:
        clauses: list[str] = []
        values: list[object] = []
        if symbol:
            clauses.append("symbol=?")
            values.append(symbol.upper())
        if stream:
            clauses.append("stream=?")
            values.append(stream)
        query = "SELECT * FROM reconnect_outages"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY disconnected_at"
        with self._connection() as c:
            rows = c.execute(query, tuple(values)).fetchall()
        return tuple(
            ReconnectOutage(
                outage_id=str(row["outage_id"]), collector_id=str(row["collector_id"]),
                source=str(row["source"]), symbol=str(row["symbol"]), stream=str(row["stream"]),
                disconnected_at=_from_iso(str(row["disconnected_at"])),
                reconnected_at=_from_iso(row["reconnected_at"]),
                attempt_count=int(row["attempt_count"]), reason=str(row["reason"]),
            ) for row in rows
        )

    def save_metric(self, value: OperationalMetric) -> None:
        with self._connection() as c:
            c.execute(
                """INSERT INTO operational_metrics (
                collector_id,timestamp,symbol,stream,events_received,events_written,
                events_dropped,rows_archived,reconnects,resyncs,gap_count,storage_bytes,
                queue_size,queue_capacity,receive_latency_ms,write_latency_ms)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    value.collector_id, _iso(value.timestamp), value.symbol.upper(), value.stream,
                    value.events_received, value.events_written, value.events_dropped,
                    value.rows_archived, value.reconnects, value.resyncs, value.gap_count,
                    value.storage_bytes, value.queue_size, value.queue_capacity,
                    value.receive_latency_ms, value.write_latency_ms,
                ),
            )

    def metrics(
        self,
        *,
        collector_id: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> tuple[OperationalMetric, ...]:
        clauses: list[str] = []
        values: list[object] = []
        if collector_id is not None:
            clauses.append("collector_id=?")
            values.append(collector_id)
        if start is not None:
            clauses.append("timestamp>=?")
            values.append(_iso(start))
        if end is not None:
            clauses.append("timestamp<=?")
            values.append(_iso(end))
        query = "SELECT * FROM operational_metrics"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY timestamp,id"
        with self._connection() as c:
            rows = c.execute(query, tuple(values)).fetchall()
        return tuple(
            OperationalMetric(
                collector_id=str(row["collector_id"]),
                timestamp=_from_iso(str(row["timestamp"])),
                symbol=str(row["symbol"]), stream=str(row["stream"]),
                events_received=int(row["events_received"]),
                events_written=int(row["events_written"]),
                events_dropped=int(row["events_dropped"]),
                rows_archived=int(row["rows_archived"]),
                reconnects=int(row["reconnects"]),
                resyncs=int(row["resyncs"]),
                gap_count=int(row["gap_count"]),
                storage_bytes=int(row["storage_bytes"]),
                queue_size=int(row["queue_size"]),
                queue_capacity=int(row["queue_capacity"]),
                receive_latency_ms=row["receive_latency_ms"],
                write_latency_ms=row["write_latency_ms"],
            )
            for row in rows
        )

    def emit_alert(self, value: LocalAlert) -> bool:
        with self._connection() as c:
            result = c.execute(
                "INSERT OR IGNORE INTO local_alerts VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    value.alert_id, _iso(value.timestamp), value.severity.value,
                    value.event, value.message, value.collector_id, value.symbol,
                    value.stream, _json(value.details), _iso(value.acknowledged_at),
                ),
            )
        return result.rowcount == 1

    def alerts(self, *, unacknowledged_only: bool = False, limit: int = 100) -> tuple[LocalAlert, ...]:
        where = " WHERE acknowledged_at IS NULL" if unacknowledged_only else ""
        with self._connection() as c:
            rows = c.execute(
                "SELECT * FROM local_alerts" + where + " ORDER BY timestamp DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return tuple(
            LocalAlert(
                alert_id=str(row["alert_id"]), timestamp=_from_iso(str(row["timestamp"])),
                severity=AlertSeverity(str(row["severity"])), event=str(row["event"]),
                message=str(row["message"]), collector_id=row["collector_id"],
                symbol=row["symbol"], stream=row["stream"],
                details=json.loads(str(row["details_json"])),
                acknowledged_at=_from_iso(row["acknowledged_at"]),
            ) for row in rows
        )

    def save_fingerprint_audit(self, value: FingerprintAudit) -> bool:
        with self._connection() as c:
            result = c.execute(
                "INSERT OR IGNORE INTO fingerprint_audits VALUES (?,?,?,?,?,?,?,?)",
                (
                    value.audit_id, _iso(value.timestamp), value.dataset_id,
                    value.expected_fingerprint, value.observed_fingerprint,
                    value.status.value, value.relative_path, value.details,
                ),
            )
        return result.rowcount == 1

    def fingerprint_audits(
        self, *, dataset_id: str | None = None, through: datetime | None = None
    ) -> tuple[FingerprintAudit, ...]:
        """Return persisted audits in evidence order.

        Readiness deliberately consumes this durable ledger instead of a
        process-local Boolean.  A partition created after the latest matching
        PASS therefore remains unready until it is actually audited.
        """

        clauses: list[str] = []
        values: list[object] = []
        if dataset_id is not None:
            clauses.append("dataset_id=?")
            values.append(dataset_id)
        if through is not None:
            clauses.append("timestamp<=?")
            values.append(_iso(through))
        query = "SELECT * FROM fingerprint_audits"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY timestamp,audit_id"
        with self._connection() as c:
            rows = c.execute(query, tuple(values)).fetchall()
        return tuple(
            FingerprintAudit(
                audit_id=str(row["audit_id"]),
                timestamp=_from_iso(str(row["timestamp"])),
                dataset_id=str(row["dataset_id"]),
                expected_fingerprint=str(row["expected_fingerprint"]),
                observed_fingerprint=row["observed_fingerprint"],
                status=FingerprintAuditStatus(str(row["status"])),
                relative_path=row["relative_path"],
                details=str(row["details"]),
            )
            for row in rows
        )

    def save_daily_summary(self, value: DailyArchiveSummary) -> bool:
        payload = asdict(value)
        payload.update(day=value.day.isoformat(), created_at=value.created_at.isoformat(), status=value.status.value)
        with self._connection() as c:
            row = c.execute(
                """SELECT fingerprint FROM daily_archive_summaries_versioned
                   WHERE day=? AND symbol=? AND policy_version=?""",
                (
                    value.day.isoformat(), value.symbol.upper(),
                    value.policy_version,
                ),
            ).fetchone()
            if row is not None:
                if str(row["fingerprint"]) != value.fingerprint:
                    raise ValueError("Daily summary is immutable once persisted.")
                return False
            c.execute(
                "INSERT INTO daily_archive_summaries_versioned VALUES (?,?,?,?,?)",
                (
                    value.day.isoformat(), value.symbol.upper(),
                    value.policy_version, _json(payload), value.fingerprint,
                ),
            )
        return True

    def daily_summaries(self, *, symbol: str | None = None) -> tuple[DailyArchiveSummary, ...]:
        queries = [
            "SELECT day,symbol,payload_json FROM daily_archive_summaries",
            "SELECT day,symbol,payload_json FROM daily_archive_summaries_versioned",
        ]
        values: tuple[object, ...] = ()
        if symbol:
            queries = [query + " WHERE symbol=?" for query in queries]
            values = (symbol.upper(),)
        with self._connection() as c:
            rows = []
            for query in queries:
                rows.extend(c.execute(query, values).fetchall())
        rows.sort(key=lambda row: (str(row["day"]), str(row["symbol"]), str(row["payload_json"])))
        result = []
        for row in rows:
            payload = json.loads(str(row["payload_json"]))
            payload.update(day=date.fromisoformat(payload["day"]), created_at=_from_iso(payload["created_at"]), status=FeedHealth(payload["status"]))
            result.append(DailyArchiveSummary(**payload))
        return tuple(result)

    def save_daily_seal(self, value: DailyDatasetSeal) -> bool:
        with self._connection() as c:
            row = c.execute("SELECT fingerprint FROM daily_dataset_seals WHERE seal_id=?", (value.seal_id,)).fetchone()
            if row is not None:
                if str(row["fingerprint"]) != value.fingerprint:
                    raise ValueError("Daily seal identity conflicts with immutable evidence.")
                return False
            c.execute(
                "INSERT INTO daily_dataset_seals VALUES (?,?,?,?,?,?,?)",
                (
                    value.seal_id, value.day.isoformat(), value.symbol, _iso(value.created_at),
                    _json(value.manifest_fingerprints), _json(value.feature_versions),
                    value.fingerprint,
                ),
            )
        return True

    def daily_seals(self) -> tuple[DailyDatasetSeal, ...]:
        with self._connection() as c:
            rows = c.execute("SELECT * FROM daily_dataset_seals ORDER BY day,symbol").fetchall()
        return tuple(
            DailyDatasetSeal(
                seal_id=str(row["seal_id"]), day=date.fromisoformat(str(row["day"])),
                symbol=str(row["symbol"]), created_at=_from_iso(str(row["created_at"])),
                manifest_fingerprints=tuple(json.loads(str(row["manifest_fingerprints_json"]))),
                feature_versions=tuple(json.loads(str(row["feature_versions_json"]))),
                fingerprint=str(row["fingerprint"]),
            ) for row in rows
        )

    def save_feature_progress(self, value: FeatureProgress) -> None:
        with self._connection() as c:
            c.execute(
                """INSERT INTO feature_progress VALUES (?,?,?,?,?,?)
                   ON CONFLICT(symbol,feature_version) DO UPDATE SET
                   last_raw_input=excluded.last_raw_input,
                   last_derived_timestamp=excluded.last_derived_timestamp,
                   updated_at=excluded.updated_at,
                   dataset_fingerprint=excluded.dataset_fingerprint""",
                (
                    value.symbol.upper(), value.feature_version, value.last_raw_input,
                    _iso(value.last_derived_timestamp), _iso(value.updated_at),
                    value.dataset_fingerprint,
                ),
            )

    def commit_feature_input(
        self,
        value: FeatureProgress,
        *,
        raw_input: str,
        raw_fingerprint: str,
    ) -> bool:
        """Atomically record one immutable raw input and its feature progress.

        ``feature_progress.last_raw_input`` remains a convenient high-water
        display value, while this append-only ledger is the authoritative
        resume state.  A single positional cursor is insufficient because a
        newly downloaded backfill can sort before the previous high-water
        manifest.
        """

        normalized = value.symbol.upper()
        if not raw_input.strip():
            raise ValueError("raw_input cannot be empty.")
        if len(raw_fingerprint) != 64:
            raise ValueError("raw_fingerprint must be SHA-256.")
        with self._connection() as c:
            existing = c.execute(
                """SELECT raw_fingerprint FROM feature_raw_inputs
                   WHERE symbol=? AND feature_version=? AND raw_input=?""",
                (normalized, value.feature_version, raw_input),
            ).fetchone()
            inserted = existing is None
            if existing is not None and str(existing["raw_fingerprint"]) != raw_fingerprint:
                raise ValueError(
                    "Feature raw-input identity conflicts with immutable evidence."
                )
            if inserted:
                c.execute(
                    "INSERT INTO feature_raw_inputs VALUES (?,?,?,?,?)",
                    (
                        normalized,
                        value.feature_version,
                        raw_input,
                        raw_fingerprint,
                        _iso(value.updated_at),
                    ),
                )
            c.execute(
                """INSERT INTO feature_progress VALUES (?,?,?,?,?,?)
                   ON CONFLICT(symbol,feature_version) DO UPDATE SET
                   last_raw_input=excluded.last_raw_input,
                   last_derived_timestamp=excluded.last_derived_timestamp,
                   updated_at=excluded.updated_at,
                   dataset_fingerprint=excluded.dataset_fingerprint""",
                (
                    normalized,
                    value.feature_version,
                    value.last_raw_input,
                    _iso(value.last_derived_timestamp),
                    _iso(value.updated_at),
                    value.dataset_fingerprint,
                ),
            )
        return inserted

    def processed_feature_inputs(
        self, symbol: str, feature_version: str
    ) -> Mapping[str, str]:
        """Return ``raw_input -> immutable fingerprint`` resume evidence."""

        with self._connection() as c:
            rows = c.execute(
                """SELECT raw_input,raw_fingerprint FROM feature_raw_inputs
                   WHERE symbol=? AND feature_version=? ORDER BY processed_at,raw_input""",
                (symbol.upper(), feature_version),
            ).fetchall()
        return {
            str(row["raw_input"]): str(row["raw_fingerprint"])
            for row in rows
        }

    def feature_progress(self, symbol: str, feature_version: str) -> FeatureProgress | None:
        with self._connection() as c:
            row = c.execute(
                "SELECT * FROM feature_progress WHERE symbol=? AND feature_version=?",
                (symbol.upper(), feature_version),
            ).fetchone()
        if row is None:
            return None
        return FeatureProgress(
            symbol=str(row["symbol"]), feature_version=str(row["feature_version"]),
            last_raw_input=row["last_raw_input"],
            last_derived_timestamp=_from_iso(row["last_derived_timestamp"]),
            updated_at=_from_iso(str(row["updated_at"])),
            dataset_fingerprint=row["dataset_fingerprint"],
        )

    def save_feature_component_progress(self, value: FeatureComponentProgress) -> None:
        with self._connection() as c:
            existing = c.execute(
                """SELECT * FROM feature_component_progress
                   WHERE symbol=? AND feature_version=? AND component=?""",
                (value.symbol, value.feature_version, value.component),
            ).fetchone()
            if existing is not None:
                prior_start = _from_iso(str(existing["start_time"]))
                prior_end = _from_iso(str(existing["end_time"]))
                if value.start_time > prior_start or value.end_time < prior_end:
                    raise ValueError("Feature component progress cannot shrink its proven interval.")
            c.execute(
                """INSERT INTO feature_component_progress VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(symbol,feature_version,component) DO UPDATE SET
                   start_time=excluded.start_time,end_time=excluded.end_time,
                   updated_at=excluded.updated_at,row_count=excluded.row_count,
                   dataset_fingerprint=excluded.dataset_fingerprint,
                   source_fingerprints_json=excluded.source_fingerprints_json,
                   point_in_time_integrity=excluded.point_in_time_integrity""",
                (
                    value.symbol, value.feature_version, value.component,
                    _iso(value.start_time), _iso(value.end_time), _iso(value.updated_at),
                    value.row_count, value.dataset_fingerprint,
                    _json(value.source_fingerprints), int(value.point_in_time_integrity),
                ),
            )

    def feature_component_progress(
        self,
        symbol: str,
        feature_version: str,
        component: str | None = None,
    ) -> tuple[FeatureComponentProgress, ...]:
        query = (
            "SELECT * FROM feature_component_progress "
            "WHERE symbol=? AND feature_version=?"
        )
        values: list[object] = [symbol.upper(), feature_version]
        if component is not None:
            query += " AND component=?"
            values.append(str(component).upper())
        query += " ORDER BY component"
        with self._connection() as c:
            rows = c.execute(query, tuple(values)).fetchall()
        return tuple(
            FeatureComponentProgress(
                symbol=str(row["symbol"]),
                feature_version=str(row["feature_version"]),
                component=str(row["component"]),
                start_time=_from_iso(str(row["start_time"])),
                end_time=_from_iso(str(row["end_time"])),
                updated_at=_from_iso(str(row["updated_at"])),
                row_count=int(row["row_count"]),
                dataset_fingerprint=str(row["dataset_fingerprint"]),
                source_fingerprints=tuple(json.loads(str(row["source_fingerprints_json"]))),
                point_in_time_integrity=bool(row["point_in_time_integrity"]),
            )
            for row in rows
        )

    def save_regime_evidence(self, value: MarketRegimeEvidence) -> bool:
        payload = (
            value.evidence_id, value.catalog_version, value.symbol, value.regime,
            _iso(value.start_time), _iso(value.end_time), _iso(value.available_at),
            _json(value.source_dataset_fingerprints), value.method, value.fingerprint,
        )
        with self._connection() as c:
            row = c.execute(
                """SELECT fingerprint FROM market_regime_evidence
                   WHERE evidence_id=? AND catalog_version=?""",
                (value.evidence_id, value.catalog_version),
            ).fetchone()
            if row is not None:
                if str(row["fingerprint"]) != value.fingerprint:
                    raise ValueError("Regime evidence identity conflicts with immutable evidence.")
                return False
            c.execute("INSERT INTO market_regime_evidence VALUES (?,?,?,?,?,?,?,?,?,?)", payload)
        return True

    def regime_evidence(
        self,
        *,
        catalog_version: str = REGIME_CATALOG_VERSION,
        through: datetime | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> tuple[MarketRegimeEvidence, ...]:
        clauses = ["catalog_version=?"]
        values: list[object] = [catalog_version]
        if through is not None:
            clauses.append("available_at<=?")
            values.append(_iso(through))
        if start is not None:
            clauses.append("end_time>?")
            values.append(_iso(start))
        if end is not None:
            clauses.append("start_time<?")
            values.append(_iso(end))
        with self._connection() as c:
            rows = c.execute(
                "SELECT * FROM market_regime_evidence WHERE "
                + " AND ".join(clauses)
                + " ORDER BY start_time,evidence_id",
                tuple(values),
            ).fetchall()
        return tuple(
            MarketRegimeEvidence(
                evidence_id=str(row["evidence_id"]),
                catalog_version=str(row["catalog_version"]),
                symbol=str(row["symbol"]), regime=str(row["regime"]),
                start_time=_from_iso(str(row["start_time"])),
                end_time=_from_iso(str(row["end_time"])),
                available_at=_from_iso(str(row["available_at"])),
                source_dataset_fingerprints=tuple(
                    json.loads(str(row["source_fingerprints_json"]))
                ),
                method=str(row["method"]), fingerprint=str(row["fingerprint"]),
            )
            for row in rows
        )

    def save_readiness_report(
        self,
        *,
        report_id: str,
        policy_version: str,
        evaluated_at: datetime,
        fingerprint: str,
        payload: Mapping[str, object],
    ) -> bool:
        encoded = _json(payload)
        with self._connection() as c:
            row = c.execute(
                "SELECT fingerprint,payload_json FROM readiness_reports WHERE report_id=?",
                (report_id,),
            ).fetchone()
            if row is not None:
                if str(row["fingerprint"]) != fingerprint or str(row["payload_json"]) != encoded:
                    raise ValueError("Readiness report identity conflicts with immutable evidence.")
                return False
            c.execute(
                "INSERT INTO readiness_reports VALUES (?,?,?,?,?)",
                (report_id, policy_version, _iso(evaluated_at), fingerprint, encoded),
            )
        return True

    def latest_readiness_report(self, policy_version: str | None = None) -> Mapping[str, object] | None:
        query = "SELECT * FROM readiness_reports"
        values: tuple[object, ...] = ()
        if policy_version is not None:
            query += " WHERE policy_version=?"
            values = (policy_version,)
        query += " ORDER BY evaluated_at DESC, report_id DESC LIMIT 1"
        with self._connection() as c:
            row = c.execute(query, values).fetchone()
        if row is None:
            return None
        return {
            "report_id": str(row["report_id"]),
            "policy_version": str(row["policy_version"]),
            "evaluated_at": str(row["evaluated_at"]),
            "fingerprint": str(row["fingerprint"]),
            "payload": json.loads(str(row["payload_json"])),
        }

    def save_research_dataset_seal(self, value: DerivativesResearchDatasetSeal) -> bool:
        payload = {
            "dataset_id": value.dataset_id, "dataset_version": value.dataset_version,
            "start_time": value.start_time.isoformat(), "end_time": value.end_time.isoformat(),
            "symbols": list(value.symbols),
            "raw_archive_fingerprints": list(value.raw_archive_fingerprints),
            "feature_versions": list(value.feature_versions),
            "feature_fingerprints": list(value.feature_fingerprints),
            "readiness_report_fingerprint": value.readiness_report_fingerprint,
            "regime_evidence_fingerprints": list(value.regime_evidence_fingerprints),
            "coverage": dict(value.coverage),
            "unresolved_gap_count": value.unresolved_gap_count,
            "quality_status": value.quality_status,
            "created_at": value.created_at.isoformat(), "fingerprint": value.fingerprint,
        }
        encoded = _json(payload)
        with self._connection() as c:
            row = c.execute(
                "SELECT fingerprint,payload_json FROM research_dataset_seals WHERE dataset_id=? AND dataset_version=?",
                (value.dataset_id, value.dataset_version),
            ).fetchone()
            if row is not None:
                if str(row["fingerprint"]) != value.fingerprint or str(row["payload_json"]) != encoded:
                    raise ValueError("Research dataset seal is immutable.")
                return False
            c.execute(
                "INSERT INTO research_dataset_seals VALUES (?,?,?,?)",
                (value.dataset_id, value.dataset_version, encoded, value.fingerprint),
            )
        return True

    def save_service_status(self, value: ServiceStatus) -> bool:
        """Persist one supervisor snapshot and append genuine state changes.

        The PID/start tuple is immutable for an instance.  This is the durable
        token used by cooperative stop operations, so a recycled PID alone can
        never identify an ALFRED service.
        """

        allowed = {
            ServiceState.STARTING: {
                ServiceState.STARTING, ServiceState.RUNNING,
                ServiceState.DEGRADED, ServiceState.RESTARTING,
                ServiceState.STOPPING, ServiceState.FAILED,
            },
            ServiceState.RUNNING: {
                ServiceState.RUNNING, ServiceState.DEGRADED,
                ServiceState.RESTARTING, ServiceState.STOPPING,
                ServiceState.FAILED,
            },
            ServiceState.DEGRADED: {
                ServiceState.DEGRADED, ServiceState.RUNNING,
                ServiceState.RESTARTING, ServiceState.STOPPING,
                ServiceState.FAILED,
            },
            ServiceState.RESTARTING: {
                ServiceState.RESTARTING, ServiceState.STARTING,
                ServiceState.RUNNING, ServiceState.STOPPING,
                ServiceState.FAILED,
            },
            ServiceState.STOPPING: {
                ServiceState.STOPPING, ServiceState.STOPPED,
                ServiceState.FAILED,
            },
            ServiceState.STOPPED: {ServiceState.STOPPED},
            ServiceState.FAILED: {ServiceState.FAILED},
        }
        with self._connection() as c:
            row = c.execute(
                "SELECT * FROM service_instances WHERE service_instance_id=?",
                (value.service_instance_id,),
            ).fetchone()
            changed = row is None or str(row["state"]) != value.state.value
            if row is not None:
                if (
                    str(row["archive_id"]) != value.archive_id
                    or int(row["pid"]) != value.pid
                    or str(row["started_at"]) != _iso(value.started_at)
                ):
                    raise ValueError("Service instance PID/start identity is immutable.")
                prior = ServiceState(str(row["state"]))
                if value.state not in allowed[prior]:
                    raise ValueError(
                        f"Invalid service transition {prior.value}->{value.state.value}."
                    )
                if value.restart_count < int(row["restart_count"]):
                    raise ValueError("Service restart_count cannot decrease.")
                if value.crash_count < int(row["crash_count"]):
                    raise ValueError("Service crash_count cannot decrease.")
                if value.last_state_change < _from_iso(str(row["last_state_change"])):
                    raise ValueError("Service state time cannot move backward.")
            c.execute(
                """INSERT INTO service_instances (
                   service_instance_id,archive_id,collector_instance_id,pid,
                   started_at,last_state_change,state,restart_count,crash_count,
                   last_exit_code,last_failure_reason,last_successful_heartbeat,
                   telemetry_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(service_instance_id) DO UPDATE SET
                   collector_instance_id=excluded.collector_instance_id,
                   last_state_change=excluded.last_state_change,
                   state=excluded.state,restart_count=excluded.restart_count,
                   crash_count=excluded.crash_count,
                   last_exit_code=excluded.last_exit_code,
                   last_failure_reason=excluded.last_failure_reason,
                   last_successful_heartbeat=excluded.last_successful_heartbeat,
                   telemetry_json=excluded.telemetry_json""",
                (
                    value.service_instance_id, value.archive_id,
                    value.collector_instance_id, value.pid,
                    _iso(value.started_at), _iso(value.last_state_change),
                    value.state.value, value.restart_count, value.crash_count,
                    value.last_exit_code, value.last_failure_reason,
                    _iso(value.last_successful_heartbeat), _json(value.telemetry),
                ),
            )
            if changed:
                c.execute(
                    """INSERT INTO service_state_history (
                       service_instance_id,archive_id,collector_instance_id,pid,
                       state,timestamp,restart_count,crash_count,last_exit_code,
                       failure_reason,telemetry_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        value.service_instance_id, value.archive_id,
                        value.collector_instance_id, value.pid,
                        value.state.value, _iso(value.last_state_change),
                        value.restart_count, value.crash_count,
                        value.last_exit_code, value.last_failure_reason,
                        _json(value.telemetry),
                    ),
                )
        return changed

    @staticmethod
    def _service_from_row(row: sqlite3.Row) -> ServiceStatus:
        return ServiceStatus(
            service_instance_id=str(row["service_instance_id"]),
            archive_id=str(row["archive_id"]),
            collector_instance_id=row["collector_instance_id"],
            pid=int(row["pid"]),
            started_at=_from_iso(str(row["started_at"])),
            last_state_change=_from_iso(str(row["last_state_change"])),
            state=ServiceState(str(row["state"])),
            restart_count=int(row["restart_count"]),
            crash_count=int(row["crash_count"]),
            last_exit_code=(
                None if row["last_exit_code"] is None
                else int(row["last_exit_code"])
            ),
            last_failure_reason=row["last_failure_reason"],
            last_successful_heartbeat=_from_iso(row["last_successful_heartbeat"]),
            telemetry=json.loads(str(row["telemetry_json"])),
        )

    def latest_service_status(self, archive_id: str) -> ServiceStatus | None:
        with self._connection() as c:
            row = c.execute(
                """SELECT * FROM service_instances WHERE archive_id=?
                   ORDER BY started_at DESC LIMIT 1""",
                (archive_id,),
            ).fetchone()
        return None if row is None else self._service_from_row(row)

    def service_status(self, service_instance_id: str) -> ServiceStatus | None:
        with self._connection() as c:
            row = c.execute(
                "SELECT * FROM service_instances WHERE service_instance_id=?",
                (service_instance_id,),
            ).fetchone()
        return None if row is None else self._service_from_row(row)

    def service_state_history(
        self, service_instance_id: str
    ) -> tuple[Mapping[str, object], ...]:
        with self._connection() as c:
            rows = c.execute(
                """SELECT * FROM service_state_history
                   WHERE service_instance_id=? ORDER BY id""",
                (service_instance_id,),
            ).fetchall()
        return tuple(
            {
                "state": ServiceState(str(row["state"])),
                "timestamp": _from_iso(str(row["timestamp"])),
                "collector_instance_id": row["collector_instance_id"],
                "restart_count": int(row["restart_count"]),
                "crash_count": int(row["crash_count"]),
                "last_exit_code": row["last_exit_code"],
                "failure_reason": row["failure_reason"],
                "telemetry": json.loads(str(row["telemetry_json"])),
            }
            for row in rows
        )

    def request_service_stop(
        self,
        archive_id: str,
        *,
        service_instance_id: str,
        pid: int,
        started_at: datetime,
        requested_by: str = "CLI",
        at: datetime | None = None,
    ) -> bool:
        """Request a cooperative stop only for an exact persisted identity."""

        moment = _utc(at or self._clock())
        started = _utc(started_at, "started_at")
        with self._connection() as c:
            row = c.execute(
                """SELECT * FROM service_instances
                   WHERE archive_id=? ORDER BY started_at DESC LIMIT 1""",
                (archive_id,),
            ).fetchone()
            if row is None:
                return False
            current = self._service_from_row(row)
            if (
                current.service_instance_id != service_instance_id
                or current.pid != pid
                or current.started_at != started
                or not current.active
            ):
                return False
            c.execute(
                """INSERT INTO service_stop_requests VALUES (?,?,?,?,?,?)
                   ON CONFLICT(archive_id) DO UPDATE SET
                   service_instance_id=excluded.service_instance_id,
                   pid=excluded.pid,service_started_at=excluded.service_started_at,
                   requested_at=excluded.requested_at,
                   requested_by=excluded.requested_by""",
                (
                    archive_id, service_instance_id, pid, _iso(started),
                    _iso(moment), requested_by,
                ),
            )
            # Preserve the Phase 4C collector's cooperative stop path.  No OS
            # process is signalled or killed here.
            c.execute(
                "INSERT OR REPLACE INTO stop_requests VALUES (?,?,?)",
                (archive_id, _iso(moment), requested_by),
            )
        return True

    def service_stop_requested(
        self, archive_id: str, service_instance_id: str
    ) -> bool:
        with self._connection() as c:
            row = c.execute(
                """SELECT service_instance_id FROM service_stop_requests
                   WHERE archive_id=?""",
                (archive_id,),
            ).fetchone()
        return row is not None and str(row["service_instance_id"]) == service_instance_id

    def clear_service_stop_request(
        self, archive_id: str, service_instance_id: str
    ) -> None:
        with self._connection() as c:
            c.execute(
                """DELETE FROM service_stop_requests
                   WHERE archive_id=? AND service_instance_id=?""",
                (archive_id, service_instance_id),
            )

    def save_daily_operations_summary(
        self, value: DailyOperationsSummary
    ) -> bool:
        payload = asdict(value)
        payload.update(
            day=value.day.isoformat(), created_at=value.created_at.isoformat()
        )
        with self._connection() as c:
            row = c.execute(
                """SELECT fingerprint FROM daily_operations_summaries
                   WHERE day=? AND archive_id=? AND policy_version=?""",
                (value.day.isoformat(), value.archive_id, value.policy_version),
            ).fetchone()
            if row is not None:
                if str(row["fingerprint"]) != value.fingerprint:
                    raise ValueError("Daily operations summary is immutable.")
                return False
            c.execute(
                "INSERT INTO daily_operations_summaries VALUES (?,?,?,?,?)",
                (
                    value.day.isoformat(), value.archive_id,
                    value.policy_version, _json(payload), value.fingerprint,
                ),
            )
        return True

    def daily_operations_summaries(
        self, *, archive_id: str | None = None
    ) -> tuple[DailyOperationsSummary, ...]:
        query = "SELECT payload_json FROM daily_operations_summaries"
        values: tuple[object, ...] = ()
        if archive_id is not None:
            query += " WHERE archive_id=?"
            values = (archive_id,)
        query += " ORDER BY day,archive_id"
        with self._connection() as c:
            rows = c.execute(query, values).fetchall()
        result = []
        for row in rows:
            payload = json.loads(str(row["payload_json"]))
            payload["day"] = date.fromisoformat(payload["day"])
            payload["created_at"] = _from_iso(payload["created_at"])
            result.append(DailyOperationsSummary(**payload))
        return tuple(result)

    def request_stop(self, archive_id: str, *, requested_by: str = "CLI", at: datetime | None = None) -> None:
        with self._connection() as c:
            c.execute(
                "INSERT OR REPLACE INTO stop_requests VALUES (?,?,?)",
                (archive_id, _iso(at or self._clock()), requested_by),
            )

    def stop_requested(self, archive_id: str) -> bool:
        with self._connection() as c:
            return c.execute("SELECT 1 FROM stop_requests WHERE archive_id=?", (archive_id,)).fetchone() is not None

    def clear_stop_request(self, archive_id: str) -> None:
        with self._connection() as c:
            c.execute("DELETE FROM stop_requests WHERE archive_id=?", (archive_id,))

    def storage_health(
        self,
        archive_root: str | Path,
        *,
        minimum_free_bytes: int = 2_000_000_000,
        minimum_free_pct: float = 5.0,
    ) -> StorageHealth:
        root = Path(archive_root)
        root.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(root)
        archive_bytes = sum(path.stat().st_size for path in root.rglob("*") if path.is_file())
        free_pct = 100.0 * usage.free / usage.total if usage.total else 0.0
        reasons: list[str] = []
        sqlite_ok = True
        try:
            with self._connection() as c:
                sqlite_ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        except sqlite3.DatabaseError:
            sqlite_ok = False
        if not sqlite_ok:
            reasons.append("SQLITE_INTEGRITY_FAILED")
        # The Phase 4C raw archive has one authoritative SQLite manifest at
        # ``<archive_root>/manifest.sqlite3``.  An empty glob must not pass
        # health checks: without that database immutable Parquet parts cannot
        # be tied to their durable identities, ranges or fingerprints.
        manifest = root / "manifest.sqlite3"
        manifest_ok = False
        try:
            manifest_ok = manifest.is_file() and manifest.stat().st_size > 0
            if manifest_ok:
                with sqlite3.connect(manifest, timeout=5) as connection:
                    manifest_ok = (
                        connection.execute("PRAGMA integrity_check").fetchone()[0]
                        == "ok"
                        and connection.execute(
                            "SELECT 1 FROM sqlite_master "
                            "WHERE type='table' AND name='raw_archive_manifests'"
                        ).fetchone()
                        is not None
                    )
        except (OSError, sqlite3.DatabaseError):
            manifest_ok = False
        if not manifest_ok:
            reasons.append("MANIFEST_HEALTH_FAILED")
        if usage.free < minimum_free_bytes:
            reasons.append("DISK_FREE_BYTES_LOW")
        if free_pct < minimum_free_pct:
            reasons.append("DISK_FREE_PERCENT_LOW")
        return StorageHealth(
            checked_at=_utc(self._clock()), archive_bytes=archive_bytes,
            free_bytes=usage.free, free_pct=free_pct, sqlite_ok=sqlite_ok,
            manifest_ok=manifest_ok, warning=bool(reasons), reasons=tuple(reasons),
        )


class BoundedEventQueue:
    """Small blocking queue that reports every forced drop."""

    def __init__(
        self,
        capacity: int,
        *,
        put_timeout_seconds: float = 0.25,
        on_drop: Callable[[object], None] | None = None,
    ) -> None:
        if capacity <= 0:
            raise ValueError("Queue capacity must be positive.")
        if put_timeout_seconds < 0:
            raise ValueError("Queue timeout cannot be negative.")
        self._queue: queue.Queue[object] = queue.Queue(maxsize=capacity)
        self.put_timeout_seconds = put_timeout_seconds
        self.on_drop = on_drop
        self.received = 0
        self.dropped = 0
        self.peak_size = 0

    @property
    def capacity(self) -> int:
        return self._queue.maxsize

    @property
    def size(self) -> int:
        return self._queue.qsize()

    @property
    def utilization(self) -> float:
        return self.size / self.capacity

    def put(self, value: object) -> bool:
        self.received += 1
        try:
            self._queue.put(value, timeout=self.put_timeout_seconds)
            self.peak_size = max(self.peak_size, self._queue.qsize())
            return True
        except queue.Full:
            self.dropped += 1
            if self.on_drop is not None:
                self.on_drop(value)
            return False

    def drain(self, limit: int | None = None) -> tuple[object, ...]:
        values: list[object] = []
        while limit is None or len(values) < limit:
            try:
                values.append(self._queue.get_nowait())
                self._queue.task_done()
            except queue.Empty:
                break
        return tuple(values)


def covered_seconds(
    intervals: Sequence[tuple[datetime, datetime]],
    *,
    start: datetime,
    end: datetime,
) -> float:
    """Return unioned interval duration clipped to a requested window."""

    left, right = _utc(start), _utc(end)
    if right <= left:
        return 0.0
    clipped = sorted(
        (max(left, _utc(a)), min(right, _utc(b)))
        for a, b in intervals
        if min(right, _utc(b)) > max(left, _utc(a))
    )
    merged: list[tuple[datetime, datetime]] = []
    for a, b in clipped:
        if not merged or a > merged[-1][1]:
            merged.append((a, b))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
    return sum((b - a).total_seconds() for a, b in merged)


def coverage_pct(
    intervals: Sequence[tuple[datetime, datetime]],
    *,
    start: datetime,
    end: datetime,
) -> float:
    total = (_utc(end) - _utc(start)).total_seconds()
    return 0.0 if total <= 0 else min(100.0, 100.0 * covered_seconds(intervals, start=start, end=end) / total)


class StructuredOperationalLogger:
    """JSON-line operational logger; high-volume events remain debug-only."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self.logger = logger or logging.getLogger("alfred.derivatives.archive")

    def emit(
        self,
        *,
        event: str,
        severity: str = "INFO",
        service_instance_id: str | None = None,
        collector_id: str | None = None,
        component: str | None = None,
        symbol: str | None = None,
        stream: str | None = None,
        message: str | None = None,
        details: Mapping[str, object] | None = None,
    ) -> None:
        payload = {
            "timestamp": utc_now().isoformat(),
            "service_instance_id": service_instance_id,
            "collector_id": collector_id, "component": component,
            "symbol": symbol, "stream": stream, "severity": severity,
            "event": event, "message": message,
            "details": dict(details or {}),
        }
        level = getattr(logging, severity.upper(), logging.INFO)
        self.logger.log(level, _json(payload))


__all__ = [
    "DAILY_OPERATIONS_POLICY_VERSION", "DAILY_SUMMARY_POLICY_VERSION", "OPERATIONS_DATASET_VERSION", "OPERATIONS_SCHEMA_VERSION", "REGIME_CATALOG_VERSION", "AlertSeverity",
    "ArchiveOperationsStore", "BoundedEventQueue", "CollectorCheckpoint",
    "CollectorHeartbeat", "CollectorLease", "CollectorMode", "CollectorStatus",
    "DailyArchiveSummary", "DailyDatasetSeal", "DailyOperationsSummary", "DataGap", "DerivativesResearchDatasetSeal", "FeatureProgress", "FeatureComponentProgress",
    "FeedHealth", "FingerprintAudit", "FingerprintAuditStatus", "GapReason",
    "GapRecoveryStatus", "LeaseUnavailableError", "LocalAlert", "MarketRegimeEvidence", "OperationalMetric",
    "ReconnectOutage", "RuntimeState", "ServiceState", "ServiceStatus", "StorageHealth", "StreamRuntimeInterval",
    "StructuredOperationalLogger", "coverage_pct", "covered_seconds", "utc_now",
]
