"""Append-only Parquet archive for high-volume public derivatives events.

The low-frequency OI/taker/positioning archive lives in :mod:`archive`.
This module is the RAW layer for aggregate trades, diff-depth messages and
observed liquidation snapshots.  Every write creates an immutable Parquet
part plus a SQLite manifest.  It never deletes old research data and never
interprets an absent event as a zero-valued observation.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import shutil
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from enum import Enum
from pathlib import Path
from typing import Iterable, Iterator, Mapping

from .events import DataQualityStatus
from .models import BINANCE_USDTM_SOURCE, MarketType, utc_datetime
from .validation import DatasetConflictError, from_milliseconds, milliseconds, normalize_symbol


RAW_ARCHIVE_SCHEMA_VERSION = "derivatives-raw-event-v1"
RAW_ARCHIVE_DATASET_VERSION = "phase4b-public-raw-v1"
PHASE4C_RAW_ARCHIVE_DATASET_VERSION = "phase4c-public-raw-v1"
ALFRED_DERIVATIVES_ARCHIVE_START_KEY = "ALFRED_DERIVATIVES_ARCHIVE_START"
RAW_EVENT_INDEX_POLICY_KEY = "RAW_EVENT_INDEX_POLICY_VERSION"
RAW_EVENT_INDEX_POLICY_VERSION = "raw-event-index-policy-v2-decimal-8dp"
RAW_EVENT_INDEX_BUILD_LOCK_TTL_SECONDS = 900
RAW_EVENT_INDEX_BUILD_WAIT_SECONDS = 300


def _utc_now_milliseconds() -> datetime:
    value = datetime.now(timezone.utc)
    return value.replace(microsecond=(value.microsecond // 1_000) * 1_000)


class RawStream(str, Enum):
    AGGREGATE_TRADE = "AGGREGATE_TRADE"
    FORCE_ORDER = "FORCE_ORDER"
    DEPTH_SNAPSHOT = "DEPTH_SNAPSHOT"
    DEPTH_DIFF = "DEPTH_DIFF"


@dataclass(frozen=True)
class RawArchiveEvent:
    """One source message with explicit event/arrival/availability clocks."""

    source: str
    symbol: str
    market_type: MarketType
    stream: RawStream
    event_time: datetime
    received_time: datetime
    stored_time: datetime
    point_in_time_available_at: datetime
    payload: Mapping[str, object]
    sequence: int | None = None
    quality_status: DataQualityStatus = DataQualityStatus.VALID
    schema_version: str = RAW_ARCHIVE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not self.source.strip():
            raise ValueError("Raw event source cannot be empty.")
        symbol = normalize_symbol(self.symbol)
        if MarketType(self.market_type) is not MarketType.PERPETUAL:
            raise ValueError("The Phase 4B raw archive accepts PERPETUAL data only.")
        event_time = utc_datetime(self.event_time, "event_time")
        received_time = utc_datetime(self.received_time, "received_time")
        stored_time = utc_datetime(self.stored_time, "stored_time")
        available_at = utc_datetime(
            self.point_in_time_available_at, "point_in_time_available_at"
        )
        if stored_time < received_time:
            raise ValueError("stored_time cannot precede received_time.")
        if available_at > stored_time:
            raise ValueError("point-in-time availability cannot follow stored_time.")
        if self.sequence is not None and self.sequence < 0:
            raise ValueError("sequence must be non-negative when supplied.")
        if not self.schema_version.strip():
            raise ValueError("schema_version cannot be empty.")
        # Canonical serialization rejects NaN and unserializable source values.
        _canonical_json(dict(self.payload))
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "market_type", MarketType(self.market_type))
        object.__setattr__(self, "stream", RawStream(self.stream))
        object.__setattr__(self, "event_time", event_time)
        object.__setattr__(self, "received_time", received_time)
        object.__setattr__(self, "stored_time", stored_time)
        object.__setattr__(self, "point_in_time_available_at", available_at)
        object.__setattr__(self, "quality_status", DataQualityStatus(self.quality_status))


@dataclass(frozen=True)
class RawArchiveManifest:
    dataset_id: str
    dataset_version: str
    schema_version: str
    source: str
    symbol: str
    market_type: MarketType
    stream: RawStream
    requested_start: datetime
    requested_end: datetime
    archive_start: datetime
    created_at: datetime
    row_count: int
    fingerprint: str
    relative_path: str | None
    quality_status: DataQualityStatus
    historical_coverage_reason: str | None
    gap_count: int = 0
    late_event_count: int = 0
    reconnect_count: int = 0
    resync_count: int = 0
    idempotent_replay: bool = False

    def __post_init__(self) -> None:
        for name in ("dataset_id", "dataset_version", "schema_version", "source"):
            if not str(getattr(self, name)).strip():
                raise ValueError(f"{name} cannot be empty.")
        start = utc_datetime(self.requested_start, "requested_start")
        end = utc_datetime(self.requested_end, "requested_end")
        archive_start = utc_datetime(self.archive_start, "archive_start")
        created = utc_datetime(self.created_at, "created_at")
        if start >= end:
            raise ValueError("Raw archive range must satisfy start < end.")
        if self.row_count < 0 or min(
            self.gap_count,
            self.late_event_count,
            self.reconnect_count,
            self.resync_count,
        ) < 0:
            raise ValueError("Raw archive counts cannot be negative.")
        if len(self.fingerprint) != 64:
            raise ValueError("Raw archive fingerprint must be SHA-256.")
        if self.row_count and not self.relative_path:
            raise ValueError("A non-empty raw dataset needs a Parquet path.")
        object.__setattr__(self, "symbol", normalize_symbol(self.symbol))
        object.__setattr__(self, "market_type", MarketType(self.market_type))
        object.__setattr__(self, "stream", RawStream(self.stream))
        object.__setattr__(self, "requested_start", start)
        object.__setattr__(self, "requested_end", end)
        object.__setattr__(self, "archive_start", archive_start)
        object.__setattr__(self, "created_at", created)
        object.__setattr__(self, "quality_status", DataQualityStatus(self.quality_status))


@dataclass(frozen=True)
class RawArchiveHealth:
    archive_start: datetime | None
    last_manifest_time: datetime | None
    last_event_time: datetime | None
    dataset_count: int
    row_count: int
    gap_count: int
    late_event_count: int
    reconnect_count: int
    resync_count: int
    bytes_retained: int
    maximum_bytes_warning: int
    size_warning: bool


@dataclass(frozen=True)
class RawPartitionAudit:
    """Result of an explicit, read-only (unless quarantine=True) partition audit."""

    issue: str
    relative_path: str | None
    dataset_id: str | None
    expected_fingerprint: str | None
    observed_fingerprint: str | None
    quarantined_path: str | None = None


def is_auditable_empty_manifest(manifest: RawArchiveManifest) -> bool:
    """Return whether an empty manifest is positive, auditable evidence.

    Binance's force-order feed is event driven, so a connected interval with
    no liquidations is a legitimate observation rather than missing data. It
    has no Parquet payload to hash; its proof is the immutable manifest row,
    the canonical empty-event fingerprint and an explicit source-limited
    reason. No other empty stream is promoted to positive evidence.
    """

    return (
        manifest.stream is RawStream.FORCE_ORDER
        and manifest.row_count == 0
        and manifest.relative_path is None
        and manifest.fingerprint == raw_events_fingerprint(())
        and manifest.quality_status is DataQualityStatus.SOURCE_LIMITED
        and bool(
            manifest.historical_coverage_reason
            and manifest.historical_coverage_reason.strip()
        )
    )


@dataclass(frozen=True)
class RawEventIndexBuild:
    """Outcome of synchronizing the derived canonical-event index."""

    manifests_scanned: int
    events_scanned: int
    unique_events: int
    duplicate_events: int
    conflicts: int
    rebuilt: bool = False
    policy_version: str = RAW_EVENT_INDEX_POLICY_VERSION


@dataclass(frozen=True)
class RawEventIndexStats:
    """Fast canonical-event statistics without replaying Parquet parts."""

    symbol: str
    stream: RawStream
    count: int
    min_event_time: datetime | None
    max_event_time: datetime | None
    min_sequence: int | None
    max_sequence: int | None
    conflict_count: int
    policy_version: str = RAW_EVENT_INDEX_POLICY_VERSION


@dataclass(frozen=True)
class _EventIndexCandidate:
    identity: str
    content_fingerprint: str
    event: RawArchiveEvent
    ordinal: int


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _event_payload(event: RawArchiveEvent) -> dict[str, object]:
    return {
        "schema_version": event.schema_version,
        "source": event.source,
        "symbol": event.symbol,
        "market_type": event.market_type.value,
        "stream": event.stream.value,
        "event_time_ms": milliseconds(event.event_time),
        "received_time_ms": milliseconds(event.received_time),
        "stored_time_ms": milliseconds(event.stored_time),
        "available_at_ms": milliseconds(event.point_in_time_available_at),
        "sequence": event.sequence,
        "quality_status": event.quality_status.value,
        "payload_json": _canonical_json(dict(event.payload)),
    }


def raw_events_fingerprint(events: Iterable[RawArchiveEvent]) -> str:
    digest = hashlib.sha256()
    digest.update(b"[")
    first = True
    for event in events:
        if not first:
            digest.update(b",")
        digest.update(_canonical_json(_event_payload(event)).encode("utf-8"))
        first = False
    digest.update(b"]")
    return digest.hexdigest()


def _source_message(event: RawArchiveEvent) -> Mapping[str, object]:
    """Remove a transport wrapper while retaining the immutable source body."""

    payload: Mapping[str, object] = event.payload
    nested = payload.get("data")
    if isinstance(nested, Mapping):
        payload = nested
    return payload


def _semantic_event_payload(event: RawArchiveEvent) -> dict[str, object]:
    """Return source semantics, deliberately excluding local arrival clocks.

    A Binance aggregate trade obtained first over WebSocket and later through
    REST is the same market event even though its wrapper and ALFRED receipt
    timestamps differ.  Index conflicts therefore compare the unwrapped
    source message plus exchange event time/sequence, not local storage
    metadata.  Other streams retain their complete unwrapped source body.
    """

    source = dict(_source_message(event))
    if event.stream is RawStream.AGGREGATE_TRADE:
        # REST records omit the WebSocket-only envelope fields (e/E/s), so use
        # the exchange's stable aggregate-trade contract for equality.
        source = {
            key: source[key]
            for key in ("a", "p", "q", "f", "l", "T", "m")
            if key in source
        }
        for key in ("a", "f", "l", "T"):
            if key in source:
                source[key] = int(source[key])  # type: ignore[arg-type]
        for key in ("p", "q"):
            if key in source:
                try:
                    decimal = Decimal(str(source[key]))
                except (InvalidOperation, ValueError) as exc:
                    raise ValueError(
                        f"Aggregate-trade field {key!r} is not numeric."
                    ) from exc
                if not decimal.is_finite():
                    raise ValueError(
                        f"Aggregate-trade field {key!r} must be finite."
                    )
                # Legacy REST ingestion parsed Binance source decimals through
                # float before writing `.17g`.  The public linear-contract
                # source fields are normalized to eight decimal places, which
                # removes that serialization noise while retaining every
                # meaningful venue digit used by this archive contract.
                normalized = decimal.quantize(
                    Decimal("0.00000001"), rounding=ROUND_HALF_EVEN
                )
                text = format(normalized, "f").rstrip("0").rstrip(".")
                source[key] = "0" if text in {"", "-0"} else text
        if "m" in source:
            if not isinstance(source["m"], bool):
                raise ValueError("Aggregate-trade field 'm' must be boolean.")
    return {
        "event_time_ms": milliseconds(event.event_time),
        "sequence": event.sequence,
        "payload": source,
    }


def _event_content_fingerprint(event: RawArchiveEvent) -> str:
    return hashlib.sha256(
        _canonical_json(_semantic_event_payload(event)).encode("utf-8")
    ).hexdigest()


def _event_identity(event: RawArchiveEvent) -> str:
    if event.sequence is not None:
        if (
            event.stream is RawStream.AGGREGATE_TRADE
            and "T" not in _source_message(event)
        ):
            # A partial/synthetic aggregate payload does not establish that
            # the supplied sequence is the venue's globally unique ``a``.
            return f"sequence-time:{event.sequence}:{milliseconds(event.event_time)}"
        return f"sequence:{event.sequence}"
    # Streams without an exchange sequence (currently force-order) are
    # content-addressed.  Exact replay overlap is deduplicated, while distinct
    # same-timestamp events remain separate.
    return f"content:{_event_content_fingerprint(event)}"


class ParquetRawArchive:
    """Immutable Parquet parts with a small transactional SQLite manifest."""

    def __init__(
        self,
        root: str | Path,
        *,
        manifest_db: str | Path | None = None,
        compression: str = "zstd",
        maximum_bytes_warning: int = 5_000_000_000,
        clock=_utc_now_milliseconds,
    ) -> None:
        if maximum_bytes_warning <= 0:
            raise ValueError("maximum_bytes_warning must be positive.")
        if compression not in {"zstd", "snappy", "gzip"}:
            raise ValueError("Unsupported Parquet compression.")
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.manifest_db = Path(manifest_db or self.root / "manifest.sqlite3")
        self.manifest_db.parent.mkdir(parents=True, exist_ok=True)
        self.compression = compression
        self.maximum_bytes_warning = maximum_bytes_warning
        self._clock = clock
        self._create_schema()
        self.archive_start = self._ensure_archive_start()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.manifest_db, timeout=60.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=60000")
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

    def _create_schema(self) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS raw_archive_metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS raw_archive_manifests (
                    dataset_id TEXT NOT NULL,
                    dataset_version TEXT NOT NULL,
                    schema_version TEXT NOT NULL,
                    source TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    market_type TEXT NOT NULL CHECK (market_type = 'PERPETUAL'),
                    stream TEXT NOT NULL,
                    requested_start_ms INTEGER NOT NULL,
                    requested_end_ms INTEGER NOT NULL,
                    archive_start_ms INTEGER NOT NULL,
                    created_at_ms INTEGER NOT NULL,
                    row_count INTEGER NOT NULL,
                    fingerprint TEXT NOT NULL,
                    relative_path TEXT,
                    quality_status TEXT NOT NULL,
                    historical_coverage_reason TEXT,
                    gap_count INTEGER NOT NULL,
                    late_event_count INTEGER NOT NULL,
                    reconnect_count INTEGER NOT NULL,
                    resync_count INTEGER NOT NULL,
                    PRIMARY KEY (dataset_id, dataset_version)
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_raw_manifest_health
                ON raw_archive_manifests (symbol, stream, created_at_ms)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS raw_event_index (
                    symbol TEXT NOT NULL,
                    stream TEXT NOT NULL,
                    event_identity TEXT NOT NULL,
                    event_time_ms INTEGER NOT NULL,
                    sequence INTEGER,
                    content_fingerprint TEXT NOT NULL,
                    canonical_dataset_id TEXT NOT NULL,
                    canonical_dataset_version TEXT NOT NULL,
                    canonical_event_ordinal INTEGER NOT NULL,
                    canonical_manifest_created_at_ms INTEGER NOT NULL,
                    available_at_ms INTEGER NOT NULL,
                    received_time_ms INTEGER NOT NULL,
                    stored_time_ms INTEGER NOT NULL,
                    PRIMARY KEY (symbol, stream, event_identity)
                )
                """
            )
            event_index_columns = {
                str(row["name"])
                for row in connection.execute(
                    "PRAGMA table_info(raw_event_index)"
                ).fetchall()
            }
            if "canonical_manifest_created_at_ms" not in event_index_columns:
                # Forward-only migration for development databases created by
                # the first event-index preview.  The index is derived and can
                # subsequently be rebuilt from immutable Parquet evidence.
                connection.execute(
                    "ALTER TABLE raw_event_index ADD COLUMN "
                    "canonical_manifest_created_at_ms INTEGER NOT NULL DEFAULT 0"
                )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_raw_event_index_time
                ON raw_event_index (symbol, stream, event_time_ms)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_raw_event_index_sequence
                ON raw_event_index (symbol, stream, sequence)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS raw_event_index_manifests (
                    dataset_id TEXT NOT NULL,
                    dataset_version TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    indexed_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (dataset_id, dataset_version)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS raw_event_index_conflicts (
                    conflict_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    stream TEXT NOT NULL,
                    event_identity TEXT NOT NULL,
                    canonical_dataset_id TEXT NOT NULL,
                    canonical_dataset_version TEXT NOT NULL,
                    canonical_content_fingerprint TEXT NOT NULL,
                    conflicting_dataset_id TEXT NOT NULL,
                    conflicting_dataset_version TEXT NOT NULL,
                    conflicting_content_fingerprint TEXT NOT NULL,
                    detected_at_ms INTEGER NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS raw_event_index_policy_migrations (
                    migration_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    previous_policy_version TEXT NOT NULL,
                    current_policy_version TEXT NOT NULL,
                    migrated_at_ms INTEGER NOT NULL,
                    reason TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS raw_event_index_build_lock (
                    lock_name TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    acquired_at_ms INTEGER NOT NULL
                )
                """
            )
            self._apply_event_index_policy(connection)

    def _apply_event_index_policy(self, connection: sqlite3.Connection) -> bool:
        """Invalidate only derived rows when canonical semantics change."""

        row = connection.execute(
            "SELECT value FROM raw_archive_metadata WHERE key = ?",
            (RAW_EVENT_INDEX_POLICY_KEY,),
        ).fetchone()
        previous = None if row is None else str(row["value"])
        if previous == RAW_EVENT_INDEX_POLICY_VERSION:
            return False
        derived_count = sum(
            int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in (
                "raw_event_index",
                "raw_event_index_manifests",
                "raw_event_index_conflicts",
            )
        )
        # All three tables are reproducible from immutable raw manifests.  An
        # obsolete conflict must not contaminate current-policy health/stats.
        connection.execute("DELETE FROM raw_event_index")
        connection.execute("DELETE FROM raw_event_index_manifests")
        connection.execute("DELETE FROM raw_event_index_conflicts")
        connection.execute(
            """
            INSERT INTO raw_archive_metadata (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """,
            (RAW_EVENT_INDEX_POLICY_KEY, RAW_EVENT_INDEX_POLICY_VERSION),
        )
        if previous is not None or derived_count:
            connection.execute(
                """
                INSERT INTO raw_event_index_policy_migrations (
                    previous_policy_version, current_policy_version,
                    migrated_at_ms, reason
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    previous or "UNVERSIONED",
                    RAW_EVENT_INDEX_POLICY_VERSION,
                    milliseconds(utc_datetime(self._clock(), "clock")),
                    "CANONICAL_EVENT_SEMANTICS_CHANGED_REBUILD_REQUIRED",
                ),
            )
        return True

    def _ensure_event_index_policy(self) -> bool:
        with self._connection() as connection:
            return self._apply_event_index_policy(connection)

    @contextmanager
    def _event_index_build_guard(self) -> Iterator[str]:
        """Serialize rebuilders without retaining a SQLite write lock.

        The short ``BEGIN IMMEDIATE`` section only claims a durable logical
        lease.  Parquet replay happens after that transaction commits.  A
        stale lease is recoverable after fifteen minutes so a killed process
        cannot permanently block archive health.
        """

        owner_id = uuid.uuid4().hex
        deadline = time.monotonic() + RAW_EVENT_INDEX_BUILD_WAIT_SECONDS
        while True:
            acquired = False
            now_ms = milliseconds(utc_datetime(self._clock(), "clock"))
            stale_before = now_ms - RAW_EVENT_INDEX_BUILD_LOCK_TTL_SECONDS * 1_000
            with self._connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT * FROM raw_event_index_build_lock WHERE lock_name=?",
                    ("CANONICAL_EVENT_INDEX",),
                ).fetchone()
                if row is None or int(row["acquired_at_ms"]) <= stale_before:
                    connection.execute(
                        """
                        INSERT INTO raw_event_index_build_lock (
                            lock_name, owner_id, acquired_at_ms
                        ) VALUES (?, ?, ?)
                        ON CONFLICT(lock_name) DO UPDATE SET
                            owner_id=excluded.owner_id,
                            acquired_at_ms=excluded.acquired_at_ms
                        """,
                        ("CANONICAL_EVENT_INDEX", owner_id, now_ms),
                    )
                    acquired = True
            if acquired:
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for the raw event-index builder.")
            time.sleep(0.01)
        try:
            yield owner_id
        finally:
            with self._connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    """
                    DELETE FROM raw_event_index_build_lock
                    WHERE lock_name=? AND owner_id=?
                    """,
                    ("CANONICAL_EVENT_INDEX", owner_id),
                )

    def _ensure_archive_start(self) -> datetime:
        configured = os.environ.get(ALFRED_DERIVATIVES_ARCHIVE_START_KEY)
        now = utc_datetime(self._clock(), "clock")
        desired = (
            utc_datetime(datetime.fromisoformat(configured.replace("Z", "+00:00")), "archive_start")
            if configured
            else now
        )
        with self._connection() as connection:
            row = connection.execute(
                "SELECT value FROM raw_archive_metadata WHERE key = ?",
                (ALFRED_DERIVATIVES_ARCHIVE_START_KEY,),
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO raw_archive_metadata (key, value) VALUES (?, ?)",
                    (ALFRED_DERIVATIVES_ARCHIVE_START_KEY, desired.isoformat()),
                )
                return desired
            return utc_datetime(datetime.fromisoformat(str(row["value"])), "archive_start")

    def write(
        self,
        *,
        dataset_id: str,
        events: Iterable[RawArchiveEvent],
        requested_start: datetime,
        requested_end: datetime,
        dataset_version: str = RAW_ARCHIVE_DATASET_VERSION,
        quality_status: DataQualityStatus = DataQualityStatus.VALID,
        historical_coverage_reason: str | None = None,
        gap_count: int = 0,
        late_event_count: int = 0,
        reconnect_count: int = 0,
        resync_count: int = 0,
    ) -> RawArchiveManifest:
        values = tuple(events)
        start = utc_datetime(requested_start, "requested_start")
        end = utc_datetime(requested_end, "requested_end")
        if start >= end:
            raise ValueError("Raw archive write requires start < end.")
        if values:
            source = values[0].source
            symbol = values[0].symbol
            stream = values[0].stream
            if any(
                event.source != source
                or event.symbol != symbol
                or event.stream is not stream
                or event.schema_version != RAW_ARCHIVE_SCHEMA_VERSION
                for event in values
            ):
                raise ValueError("A raw dataset cannot mix source, symbol, stream, or schema.")
            ordered = tuple(sorted(values, key=lambda item: (
                item.event_time,
                -1 if item.sequence is None else item.sequence,
                item.received_time,
            )))
            if ordered != values:
                raise ValueError("Raw archive events must be supplied chronologically.")
        else:
            raise ValueError(
                "Use record_unavailable() for a zero-row source limitation; empty raw writes are ambiguous."
            )
        fingerprint = raw_events_fingerprint(values)
        existing = self.get(dataset_id, dataset_version)
        if existing is not None:
            if existing.fingerprint != fingerprint:
                raise DatasetConflictError(
                    "Immutable raw dataset identity already exists with different content."
                )
            return RawArchiveManifest(**{
                **existing.__dict__,
                "idempotent_replay": True,
            })

        created = utc_datetime(self._clock(), "clock")
        if dataset_version == PHASE4C_RAW_ARCHIVE_DATASET_VERSION:
            relative = (
                Path("raw") / stream.value.lower() / symbol
                / start.date().isoformat() / f"{dataset_id}-{dataset_version}.parquet"
            )
        else:
            # Preserve the Phase 4B layout and all existing manifest identities.
            relative = Path("raw") / symbol / stream.value.lower() / f"{dataset_id}-{dataset_version}.parquet"
        destination = self.root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            raise DatasetConflictError("Unregistered raw Parquet path already exists.")
        rows = [_event_payload(event) for event in values]
        self._write_parquet(destination, rows)
        manifest = RawArchiveManifest(
            dataset_id=dataset_id,
            dataset_version=dataset_version,
            schema_version=RAW_ARCHIVE_SCHEMA_VERSION,
            source=source,
            symbol=symbol,
            market_type=MarketType.PERPETUAL,
            stream=stream,
            requested_start=start,
            requested_end=end,
            archive_start=self.archive_start,
            created_at=created,
            row_count=len(values),
            fingerprint=fingerprint,
            relative_path=relative.as_posix(),
            quality_status=quality_status,
            historical_coverage_reason=historical_coverage_reason,
            gap_count=gap_count,
            late_event_count=late_event_count,
            reconnect_count=reconnect_count,
            resync_count=resync_count,
        )
        # A database failure after the atomic file rename intentionally leaves an
        # orphan for startup auditing/quarantine.  Research bytes are never
        # silently deleted.
        self._insert_manifest(manifest)
        return manifest

    def record_unavailable(
        self,
        *,
        dataset_id: str,
        symbol: str,
        stream: RawStream,
        requested_start: datetime,
        requested_end: datetime,
        reason: str,
        dataset_version: str = RAW_ARCHIVE_DATASET_VERSION,
        quality_status: DataQualityStatus = DataQualityStatus.UNAVAILABLE,
        gap_count: int = 0,
        reconnect_count: int = 0,
        resync_count: int = 0,
    ) -> RawArchiveManifest:
        if not reason.strip():
            raise ValueError("Unavailable coverage needs an explicit reason.")
        existing = self.get(dataset_id, dataset_version)
        empty_fingerprint = raw_events_fingerprint(())
        if existing is not None:
            if existing.fingerprint != empty_fingerprint or existing.historical_coverage_reason != reason:
                raise DatasetConflictError("Unavailable manifest identity conflicts with existing evidence.")
            return RawArchiveManifest(**{**existing.__dict__, "idempotent_replay": True})
        manifest = RawArchiveManifest(
            dataset_id=dataset_id,
            dataset_version=dataset_version,
            schema_version=RAW_ARCHIVE_SCHEMA_VERSION,
            source=BINANCE_USDTM_SOURCE,
            symbol=normalize_symbol(symbol),
            market_type=MarketType.PERPETUAL,
            stream=RawStream(stream),
            requested_start=requested_start,
            requested_end=requested_end,
            archive_start=self.archive_start,
            created_at=utc_datetime(self._clock(), "clock"),
            row_count=0,
            fingerprint=empty_fingerprint,
            relative_path=None,
            quality_status=quality_status,
            historical_coverage_reason=reason,
            gap_count=gap_count,
            reconnect_count=reconnect_count,
            resync_count=resync_count,
        )
        self._insert_manifest(manifest)
        return manifest

    def _write_parquet(self, destination: Path, rows: list[dict[str, object]]) -> None:
        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
        except ImportError as exc:  # pragma: no cover - dependency failure path
            raise RuntimeError("pyarrow is required for high-volume raw archives.") from exc
        table = pa.Table.from_pylist(rows)
        temporary = destination.with_suffix(destination.suffix + ".tmp")
        pq.write_table(table, temporary, compression=self.compression)
        temporary.replace(destination)

    def _insert_manifest(self, manifest: RawArchiveManifest) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO raw_archive_manifests (
                    dataset_id, dataset_version, schema_version, source, symbol,
                    market_type, stream, requested_start_ms, requested_end_ms,
                    archive_start_ms, created_at_ms, row_count, fingerprint,
                    relative_path, quality_status, historical_coverage_reason,
                    gap_count, late_event_count, reconnect_count, resync_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    manifest.dataset_id,
                    manifest.dataset_version,
                    manifest.schema_version,
                    manifest.source,
                    manifest.symbol,
                    manifest.market_type.value,
                    manifest.stream.value,
                    milliseconds(manifest.requested_start),
                    milliseconds(manifest.requested_end),
                    milliseconds(manifest.archive_start),
                    milliseconds(manifest.created_at),
                    manifest.row_count,
                    manifest.fingerprint,
                    manifest.relative_path,
                    manifest.quality_status.value,
                    manifest.historical_coverage_reason,
                    manifest.gap_count,
                    manifest.late_event_count,
                    manifest.reconnect_count,
                    manifest.resync_count,
                ),
            )

    def get(self, dataset_id: str, dataset_version: str = RAW_ARCHIVE_DATASET_VERSION) -> RawArchiveManifest | None:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT * FROM raw_archive_manifests
                   WHERE dataset_id = ? AND dataset_version = ?""",
                (dataset_id, dataset_version),
            ).fetchone()
        return None if row is None else self._manifest(row)

    def manifests(
        self, *, symbol: str | None = None, stream: RawStream | None = None
    ) -> tuple[RawArchiveManifest, ...]:
        clauses: list[str] = []
        parameters: list[object] = []
        if symbol is not None:
            clauses.append("symbol = ?")
            parameters.append(normalize_symbol(symbol))
        if stream is not None:
            clauses.append("stream = ?")
            parameters.append(RawStream(stream).value)
        where = "" if not clauses else " WHERE " + " AND ".join(clauses)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM raw_archive_manifests"
                + where
                + " ORDER BY created_at_ms, dataset_id",
                tuple(parameters),
            ).fetchall()
        return tuple(self._manifest(row) for row in rows)

    @staticmethod
    def _manifest(row: sqlite3.Row) -> RawArchiveManifest:
        return RawArchiveManifest(
            dataset_id=str(row["dataset_id"]),
            dataset_version=str(row["dataset_version"]),
            schema_version=str(row["schema_version"]),
            source=str(row["source"]),
            symbol=str(row["symbol"]),
            market_type=MarketType(str(row["market_type"])),
            stream=RawStream(str(row["stream"])),
            requested_start=from_milliseconds(int(row["requested_start_ms"])),
            requested_end=from_milliseconds(int(row["requested_end_ms"])),
            archive_start=from_milliseconds(int(row["archive_start_ms"])),
            created_at=from_milliseconds(int(row["created_at_ms"])),
            row_count=int(row["row_count"]),
            fingerprint=str(row["fingerprint"]),
            relative_path=None if row["relative_path"] is None else str(row["relative_path"]),
            quality_status=DataQualityStatus(str(row["quality_status"])),
            historical_coverage_reason=(
                None
                if row["historical_coverage_reason"] is None
                else str(row["historical_coverage_reason"])
            ),
            gap_count=int(row["gap_count"]),
            late_event_count=int(row["late_event_count"]),
            reconnect_count=int(row["reconnect_count"]),
            resync_count=int(row["resync_count"]),
        )

    def replay(self, manifest: RawArchiveManifest) -> tuple[RawArchiveEvent, ...]:
        if manifest.row_count == 0:
            return ()
        if not manifest.relative_path:
            raise DatasetConflictError("Raw manifest has no Parquet path.")
        path = self.root / manifest.relative_path
        if not path.is_file():
            raise DatasetConflictError("Raw Parquet part is missing.")
        try:
            import pyarrow.parquet as pq
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("pyarrow is required to replay raw archives.") from exc
        events: list[RawArchiveEvent] = []
        for row in (row for batch in pq.ParquetFile(path).iter_batches(batch_size=50000) for row in batch.to_pylist()):
            events.append(
                RawArchiveEvent(
                    source=str(row["source"]),
                    symbol=str(row["symbol"]),
                    market_type=MarketType(str(row["market_type"])),
                    stream=RawStream(str(row["stream"])),
                    event_time=from_milliseconds(int(row["event_time_ms"])),
                    received_time=from_milliseconds(int(row["received_time_ms"])),
                    stored_time=from_milliseconds(int(row["stored_time_ms"])),
                    point_in_time_available_at=from_milliseconds(int(row["available_at_ms"])),
                    sequence=None if row["sequence"] is None else int(row["sequence"]),
                    quality_status=DataQualityStatus(str(row["quality_status"])),
                    schema_version=str(row["schema_version"]),
                    payload=json.loads(str(row["payload_json"])),
                )
            )
        result = tuple(events)
        if len(result) != manifest.row_count or raw_events_fingerprint(result) != manifest.fingerprint:
            raise DatasetConflictError("Raw archive replay failed fingerprint verification.")
        return result

    @staticmethod
    def _index_conflict_id(
        *,
        symbol: str,
        stream: RawStream,
        identity: str,
        canonical_dataset_id: str,
        canonical_dataset_version: str,
        canonical_content: str,
        conflicting_dataset_id: str,
        conflicting_dataset_version: str,
        conflicting_content: str,
    ) -> str:
        value = "|".join((
            symbol,
            stream.value,
            identity,
            canonical_dataset_id,
            canonical_dataset_version,
            canonical_content,
            conflicting_dataset_id,
            conflicting_dataset_version,
            conflicting_content,
        ))
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def _persist_index_conflicts(
        self,
        conflicts: Iterable[tuple[
            str,
            RawStream,
            str,
            str,
            str,
            str,
            str,
            str,
            str,
        ]],
    ) -> int:
        values = tuple(conflicts)
        if not values:
            return 0
        detected = milliseconds(utc_datetime(self._clock(), "clock"))
        with self._connection() as connection:
            for (
                symbol,
                stream,
                identity,
                canonical_dataset_id,
                canonical_dataset_version,
                canonical_content,
                conflicting_dataset_id,
                conflicting_dataset_version,
                conflicting_content,
            ) in values:
                conflict_id = self._index_conflict_id(
                    symbol=symbol,
                    stream=stream,
                    identity=identity,
                    canonical_dataset_id=canonical_dataset_id,
                    canonical_dataset_version=canonical_dataset_version,
                    canonical_content=canonical_content,
                    conflicting_dataset_id=conflicting_dataset_id,
                    conflicting_dataset_version=conflicting_dataset_version,
                    conflicting_content=conflicting_content,
                )
                connection.execute(
                    """
                    INSERT OR IGNORE INTO raw_event_index_conflicts (
                        conflict_id, symbol, stream, event_identity,
                        canonical_dataset_id, canonical_dataset_version,
                        canonical_content_fingerprint, conflicting_dataset_id,
                        conflicting_dataset_version,
                        conflicting_content_fingerprint, detected_at_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        conflict_id,
                        symbol,
                        stream.value,
                        identity,
                        canonical_dataset_id,
                        canonical_dataset_version,
                        canonical_content,
                        conflicting_dataset_id,
                        conflicting_dataset_version,
                        conflicting_content,
                        detected,
                    ),
                )
        return len(values)

    def ensure_event_index(self, *, rebuild: bool = False) -> RawEventIndexBuild:
        """Synchronize the durable canonical-event index from valid manifests.

        Raw Parquet is immutable and remains the audit source.  This derived
        index makes overlaps explicit: identical exchange events count once,
        while a reused exchange identity with different source semantics is a
        hard conflict.  A manifest enters the index ledger only after all of
        its events have been checked and committed atomically.
        """

        self._ensure_event_index_policy()
        with self._event_index_build_guard() as build_owner:
            return self._build_event_index(
                rebuild=rebuild, build_owner=build_owner
            )

    def _build_event_index(
        self, *, rebuild: bool, build_owner: str | None
    ) -> RawEventIndexBuild:
        """Build while the durable logical guard is held by this process."""

        if rebuild:
            with self._connection() as connection:
                connection.execute("DELETE FROM raw_event_index")
                connection.execute("DELETE FROM raw_event_index_manifests")
                connection.execute("DELETE FROM raw_event_index_conflicts")

        manifests = tuple(sorted(
            self.manifests(),
            key=lambda value: (
                value.created_at,
                value.dataset_id,
                value.dataset_version,
            ),
        ))
        manifest_by_identity = {
            (value.dataset_id, value.dataset_version): value for value in manifests
        }
        with self._connection() as connection:
            indexed_rows = connection.execute(
                "SELECT * FROM raw_event_index_manifests"
            ).fetchall()
        for row in indexed_rows:
            identity = (str(row["dataset_id"]), str(row["dataset_version"]))
            manifest = manifest_by_identity.get(identity)
            if manifest is None:
                raise DatasetConflictError(
                    "Canonical event index references a raw manifest that no longer exists."
                )
            if (
                str(row["fingerprint"]) != manifest.fingerprint
                or int(row["row_count"]) != manifest.row_count
            ):
                raise DatasetConflictError(
                    "Canonical event index ledger conflicts with immutable raw evidence."
                )

        indexed = {
            (str(row["dataset_id"]), str(row["dataset_version"]))
            for row in indexed_rows
        }
        scanned_manifests = scanned_events = duplicate_events = 0
        for manifest in manifests:
            manifest_identity = (manifest.dataset_id, manifest.dataset_version)
            if manifest_identity in indexed:
                continue
            events = self.replay(manifest)
            scanned_manifests += 1
            scanned_events += len(events)
            candidates: dict[str, _EventIndexCandidate] = {}
            local_conflicts: list[tuple[
                str, RawStream, str, str, str, str, str, str, str
            ]] = []
            for ordinal, event in enumerate(events):
                identity = _event_identity(event)
                candidate = _EventIndexCandidate(
                    identity=identity,
                    content_fingerprint=_event_content_fingerprint(event),
                    event=event,
                    ordinal=ordinal,
                )
                previous = candidates.get(identity)
                if previous is None:
                    candidates[identity] = candidate
                elif previous.content_fingerprint == candidate.content_fingerprint:
                    duplicate_events += 1
                else:
                    local_conflicts.append((
                        event.symbol,
                        event.stream,
                        identity,
                        manifest.dataset_id,
                        manifest.dataset_version,
                        previous.content_fingerprint,
                        manifest.dataset_id,
                        manifest.dataset_version,
                        candidate.content_fingerprint,
                    ))
            if local_conflicts:
                self._persist_index_conflicts(local_conflicts)
                raise DatasetConflictError(
                    "One raw manifest reuses an exchange event identity with different content."
                )

            database_conflicts: list[tuple[
                str, RawStream, str, str, str, str, str, str, str
            ]] = []
            with self._connection() as connection:
                # Recheck under a reserved writer transaction.  Another
                # process may have indexed this manifest after our initial
                # ledger snapshot and while we replayed Parquet.
                connection.execute("BEGIN IMMEDIATE")
                if build_owner is not None:
                    refreshed = connection.execute(
                        """
                        UPDATE raw_event_index_build_lock SET acquired_at_ms=?
                        WHERE lock_name=? AND owner_id=?
                        """,
                        (
                            milliseconds(utc_datetime(self._clock(), "clock")),
                            "CANONICAL_EVENT_INDEX",
                            build_owner,
                        ),
                    )
                    if refreshed.rowcount != 1:
                        raise DatasetConflictError(
                            "Raw event-index builder lost its logical lease."
                        )
                ledger_row = connection.execute(
                    """
                    SELECT * FROM raw_event_index_manifests
                    WHERE dataset_id=? AND dataset_version=?
                    """,
                    manifest_identity,
                ).fetchone()
                if ledger_row is not None:
                    if (
                        str(ledger_row["fingerprint"]) != manifest.fingerprint
                        or int(ledger_row["row_count"]) != manifest.row_count
                    ):
                        raise DatasetConflictError(
                            "Canonical event index ledger conflicts with immutable raw evidence."
                        )
                    indexed.add(manifest_identity)
                    continue
                existing_rows: dict[str, sqlite3.Row] = {}
                for identity in candidates:
                    row = connection.execute(
                        """
                        SELECT * FROM raw_event_index
                        WHERE symbol = ? AND stream = ? AND event_identity = ?
                        """,
                        (manifest.symbol, manifest.stream.value, identity),
                    ).fetchone()
                    if row is not None:
                        existing_rows[identity] = row
                for identity, candidate in candidates.items():
                    row = existing_rows.get(identity)
                    if row is not None and str(row["content_fingerprint"]) != candidate.content_fingerprint:
                        database_conflicts.append((
                            manifest.symbol,
                            manifest.stream,
                            identity,
                            str(row["canonical_dataset_id"]),
                            str(row["canonical_dataset_version"]),
                            str(row["content_fingerprint"]),
                            manifest.dataset_id,
                            manifest.dataset_version,
                            candidate.content_fingerprint,
                        ))
                if database_conflicts:
                    # Do not partially index a conflicting manifest.  Conflict
                    # evidence is committed separately after this transaction.
                    pass
                else:
                    created_at_ms = milliseconds(manifest.created_at)
                    for identity, candidate in candidates.items():
                        row = existing_rows.get(identity)
                        if row is None:
                            connection.execute(
                                """
                                INSERT INTO raw_event_index (
                                    symbol, stream, event_identity, event_time_ms,
                                    sequence, content_fingerprint,
                                    canonical_dataset_id, canonical_dataset_version,
                                    canonical_event_ordinal,
                                    canonical_manifest_created_at_ms,
                                    available_at_ms, received_time_ms, stored_time_ms
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    manifest.symbol,
                                    manifest.stream.value,
                                    identity,
                                    milliseconds(candidate.event.event_time),
                                    candidate.event.sequence,
                                    candidate.content_fingerprint,
                                    manifest.dataset_id,
                                    manifest.dataset_version,
                                    candidate.ordinal,
                                    created_at_ms,
                                    milliseconds(candidate.event.point_in_time_available_at),
                                    milliseconds(candidate.event.received_time),
                                    milliseconds(candidate.event.stored_time),
                                ),
                            )
                            continue
                        duplicate_events += 1
                        existing_rank = (
                            int(row["canonical_manifest_created_at_ms"]),
                            str(row["canonical_dataset_id"]),
                            str(row["canonical_dataset_version"]),
                            int(row["canonical_event_ordinal"]),
                        )
                        incoming_rank = (
                            created_at_ms,
                            manifest.dataset_id,
                            manifest.dataset_version,
                            candidate.ordinal,
                        )
                        if incoming_rank < existing_rank:
                            connection.execute(
                                """
                                UPDATE raw_event_index SET
                                    event_time_ms = ?, sequence = ?,
                                    canonical_dataset_id = ?,
                                    canonical_dataset_version = ?,
                                    canonical_event_ordinal = ?,
                                    canonical_manifest_created_at_ms = ?,
                                    available_at_ms = ?, received_time_ms = ?,
                                    stored_time_ms = ?
                                WHERE symbol = ? AND stream = ? AND event_identity = ?
                                """,
                                (
                                    milliseconds(candidate.event.event_time),
                                    candidate.event.sequence,
                                    manifest.dataset_id,
                                    manifest.dataset_version,
                                    candidate.ordinal,
                                    created_at_ms,
                                    milliseconds(candidate.event.point_in_time_available_at),
                                    milliseconds(candidate.event.received_time),
                                    milliseconds(candidate.event.stored_time),
                                    manifest.symbol,
                                    manifest.stream.value,
                                    identity,
                                ),
                            )
                    connection.execute(
                        """
                        INSERT INTO raw_event_index_manifests (
                            dataset_id, dataset_version, fingerprint, row_count,
                            indexed_at_ms
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            manifest.dataset_id,
                            manifest.dataset_version,
                            manifest.fingerprint,
                            manifest.row_count,
                            milliseconds(utc_datetime(self._clock(), "clock")),
                        ),
                    )
            if database_conflicts:
                self._persist_index_conflicts(database_conflicts)
                raise DatasetConflictError(
                    "Raw manifests reuse an exchange event identity with different content."
                )
            indexed.add(manifest_identity)

        with self._connection() as connection:
            unique_events = int(connection.execute(
                "SELECT COUNT(*) FROM raw_event_index"
            ).fetchone()[0])
            conflict_count = int(connection.execute(
                "SELECT COUNT(*) FROM raw_event_index_conflicts"
            ).fetchone()[0])
        return RawEventIndexBuild(
            manifests_scanned=scanned_manifests,
            events_scanned=scanned_events,
            unique_events=unique_events,
            duplicate_events=duplicate_events,
            conflicts=conflict_count,
            rebuilt=rebuild,
        )

    @staticmethod
    def _event_index_range(
        start: datetime | None, end: datetime | None
    ) -> tuple[list[str], list[object]]:
        clauses: list[str] = []
        parameters: list[object] = []
        normalized_start = None if start is None else utc_datetime(start, "start")
        normalized_end = None if end is None else utc_datetime(end, "end")
        if normalized_start is not None and normalized_end is not None and normalized_start >= normalized_end:
            raise ValueError("Event index range must satisfy start < end.")
        if normalized_start is not None:
            clauses.append("event_time_ms >= ?")
            parameters.append(milliseconds(normalized_start))
        if normalized_end is not None:
            clauses.append("event_time_ms < ?")
            parameters.append(milliseconds(normalized_end))
        return clauses, parameters

    def unique_event_count(
        self,
        symbol: str,
        stream: RawStream,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> int:
        self.ensure_event_index()
        clauses, parameters = self._event_index_range(start, end)
        clauses[:0] = ["symbol = ?", "stream = ?"]
        parameters[:0] = [normalize_symbol(symbol), RawStream(stream).value]
        with self._connection() as connection:
            return int(connection.execute(
                "SELECT COUNT(*) FROM raw_event_index WHERE " + " AND ".join(clauses),
                tuple(parameters),
            ).fetchone()[0])

    def known_sequences(
        self,
        symbol: str,
        stream: RawStream,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> frozenset[int]:
        self.ensure_event_index()
        clauses, parameters = self._event_index_range(start, end)
        clauses[:0] = ["symbol = ?", "stream = ?", "sequence IS NOT NULL"]
        parameters[:0] = [normalize_symbol(symbol), RawStream(stream).value]
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT sequence FROM raw_event_index WHERE " + " AND ".join(clauses),
                tuple(parameters),
            ).fetchall()
        return frozenset(int(row["sequence"]) for row in rows)

    def canonical_events_for_manifest(
        self, manifest: RawArchiveManifest
    ) -> tuple[RawArchiveEvent, ...]:
        self.ensure_event_index()
        events = self.replay(manifest)
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT canonical_event_ordinal FROM raw_event_index
                WHERE canonical_dataset_id = ? AND canonical_dataset_version = ?
                ORDER BY canonical_event_ordinal
                """,
                (manifest.dataset_id, manifest.dataset_version),
            ).fetchall()
        ordinals = tuple(int(row["canonical_event_ordinal"]) for row in rows)
        if any(ordinal < 0 or ordinal >= len(events) for ordinal in ordinals):
            raise DatasetConflictError("Canonical event index contains an invalid ordinal.")
        return tuple(events[ordinal] for ordinal in ordinals)

    def event_index_stats(
        self, symbol: str, stream: RawStream
    ) -> RawEventIndexStats:
        self.ensure_event_index()
        normalized = normalize_symbol(symbol)
        raw_stream = RawStream(stream)
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS event_count,
                       MIN(event_time_ms) AS min_event_time_ms,
                       MAX(event_time_ms) AS max_event_time_ms,
                       MIN(sequence) AS min_sequence,
                       MAX(sequence) AS max_sequence
                FROM raw_event_index WHERE symbol = ? AND stream = ?
                """,
                (normalized, raw_stream.value),
            ).fetchone()
            conflicts = int(connection.execute(
                """
                SELECT COUNT(*) FROM raw_event_index_conflicts
                WHERE symbol = ? AND stream = ?
                """,
                (normalized, raw_stream.value),
            ).fetchone()[0])
        assert row is not None
        return RawEventIndexStats(
            symbol=normalized,
            stream=raw_stream,
            count=int(row["event_count"]),
            min_event_time=(
                None
                if row["min_event_time_ms"] is None
                else from_milliseconds(int(row["min_event_time_ms"]))
            ),
            max_event_time=(
                None
                if row["max_event_time_ms"] is None
                else from_milliseconds(int(row["max_event_time_ms"]))
            ),
            min_sequence=(
                None if row["min_sequence"] is None else int(row["min_sequence"])
            ),
            max_sequence=(
                None if row["max_sequence"] is None else int(row["max_sequence"])
            ),
            conflict_count=conflicts,
        )

    def health(
        self, *, symbol: str | None = None, stream: RawStream | None = None
    ) -> RawArchiveHealth:
        self.ensure_event_index()
        clauses: list[str] = []
        parameters: list[object] = []
        if symbol is not None:
            clauses.append("symbol = ?")
            parameters.append(normalize_symbol(symbol))
        if stream is not None:
            clauses.append("stream = ?")
            parameters.append(RawStream(stream).value)
        where = "" if not clauses else " WHERE " + " AND ".join(clauses)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM raw_archive_manifests" + where + " ORDER BY created_at_ms",
                tuple(parameters),
            ).fetchall()
        paths = [self.root / str(row["relative_path"]) for row in rows if row["relative_path"]]
        retained = sum(path.stat().st_size for path in paths if path.is_file())
        index_where = "" if not clauses else " WHERE " + " AND ".join(clauses)
        with self._connection() as connection:
            event_row = connection.execute(
                "SELECT COUNT(*) AS count, MAX(event_time_ms) AS last_event "
                "FROM raw_event_index" + index_where,
                tuple(parameters),
            ).fetchone()
        assert event_row is not None
        return RawArchiveHealth(
            archive_start=self.archive_start,
            last_manifest_time=(
                None if not rows else from_milliseconds(int(rows[-1]["created_at_ms"]))
            ),
            last_event_time=(
                None
                if event_row["last_event"] is None
                else from_milliseconds(int(event_row["last_event"]))
            ),
            dataset_count=len(rows),
            row_count=int(event_row["count"]),
            gap_count=sum(int(row["gap_count"]) for row in rows),
            late_event_count=sum(int(row["late_event_count"]) for row in rows),
            reconnect_count=sum(int(row["reconnect_count"]) for row in rows),
            resync_count=sum(int(row["resync_count"]) for row in rows),
            bytes_retained=retained,
            maximum_bytes_warning=self.maximum_bytes_warning,
            size_warning=retained >= self.maximum_bytes_warning,
        )

    def audit_partitions(
        self, *, quarantine: bool = False, include_valid: bool = False
    ) -> tuple[RawPartitionAudit, ...]:
        """Verify every manifest and detect temp/orphan files.

        This is deliberately explicit because a full fingerprint audit reads
        Parquet.  Normal health/UI queries use indexed summaries instead.
        Corrupt or ambiguous output is moved, never deleted, only when the
        caller opts into ``quarantine``.
        """

        manifests = self.manifests()
        registered = {
            Path(value.relative_path).as_posix(): value
            for value in manifests if value.relative_path
        }
        issues: list[RawPartitionAudit] = []
        # Event-driven liquidation listening can legitimately produce no
        # Parquet part. Preserve an explicit PASS for a well-formed empty
        # manifest so readiness can bind the connected zero-event interval to
        # durable evidence. An empty archive still yields no audit rows.
        if include_valid:
            issues.extend(
                RawPartitionAudit(
                    "PASS", None, manifest.dataset_id,
                    manifest.fingerprint, raw_events_fingerprint(()), None,
                )
                for manifest in manifests
                if is_auditable_empty_manifest(manifest)
            )
        # Quarantine is an append-only evidence area, not active archive input.
        # Excluding it prevents an already quarantined orphan from being moved
        # into another nested quarantine directory on every startup audit.
        def active_candidates(pattern: str):
            return tuple(
                path
                for path in self.root.rglob(pattern)
                if "quarantine" not in path.relative_to(self.root).parts
            )

        candidates = active_candidates("*.parquet") + active_candidates("*.parquet.tmp")
        for path in candidates:
            relative = path.relative_to(self.root).as_posix()
            manifest = registered.get(relative)
            if manifest is None:
                issue = "TEMP_PARTITION" if path.name.endswith(".tmp") else "ORPHAN_PARTITION"
                quarantined = self._quarantine(path) if quarantine else None
                issues.append(RawPartitionAudit(issue, relative, None, None, None, quarantined))
                continue
            try:
                import pyarrow.parquet as pq
                digest = hashlib.sha256()
                digest.update(b"[")
                first = True
                row_count = 0
                for batch in pq.ParquetFile(path).iter_batches(batch_size=50000):
                    for row in batch.to_pylist():
                        if not first:
                            digest.update(b",")
                        digest.update(_canonical_json(row).encode("utf-8"))
                        first = False
                        row_count += 1
                digest.update(b"]")
                observed = digest.hexdigest()
                if row_count != manifest.row_count or observed != manifest.fingerprint:
                    raise DatasetConflictError("Fingerprint mismatch.")
                if include_valid:
                    issues.append(RawPartitionAudit(
                        "PASS", relative, manifest.dataset_id,
                        manifest.fingerprint, observed, None,
                    ))
            except Exception:
                quarantined = self._quarantine(path) if quarantine else None
                issues.append(RawPartitionAudit(
                    "CORRUPT_OR_MODIFIED", relative, manifest.dataset_id,
                    manifest.fingerprint, None, quarantined,
                ))
        for relative, manifest in registered.items():
            if not (self.root / relative).is_file():
                issues.append(RawPartitionAudit(
                    "MISSING_PARTITION", relative, manifest.dataset_id,
                    manifest.fingerprint, None, None,
                ))
        return tuple(issues)

    def _quarantine(self, path: Path) -> str:
        stamp = _utc_now_milliseconds().strftime("%Y%m%dT%H%M%S%fZ")
        destination = self.root / "quarantine" / stamp / path.relative_to(self.root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(destination))
        return destination.relative_to(self.root).as_posix()


__all__ = [
    "ALFRED_DERIVATIVES_ARCHIVE_START_KEY",
    "RAW_ARCHIVE_DATASET_VERSION",
    "PHASE4C_RAW_ARCHIVE_DATASET_VERSION",
    "RAW_EVENT_INDEX_POLICY_KEY",
    "RAW_EVENT_INDEX_POLICY_VERSION",
    "RAW_ARCHIVE_SCHEMA_VERSION",
    "ParquetRawArchive",
    "RawArchiveEvent",
    "RawArchiveHealth",
    "RawArchiveManifest",
    "RawEventIndexBuild",
    "RawEventIndexStats",
    "RawPartitionAudit",
    "RawStream",
    "is_auditable_empty_manifest",
    "raw_events_fingerprint",
]
