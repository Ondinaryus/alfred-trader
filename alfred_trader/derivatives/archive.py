"""Durable, one-shot Phase 4B archive jobs for public derivatives research.

The job is deliberately scheduler-friendly but contains no hidden daemon or
infinite loop.  Re-running an identical symbol/stream/period/range is
idempotent and returns the already fingerprinted immutable result.

SQLite row storage is used here only for low-frequency open-interest, taker
ratio, and positioning series.  High-volume aggregate-trade and depth archives
use their own collectors/formats rather than one giant JSON blob per snapshot.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, TypeAlias

from .binance_intelligence import BinanceDerivativesIntelligenceClient
from .events import DataQualityStatus, DerivativesEventMetadata
from .models import MarketType, utc_datetime
from .positioning import (
    DERIVATIVES_INTELLIGENCE_DATASET_VERSION,
    OpenInterestRecord,
    PositioningRatioFamily,
    PositioningRatioRecord,
    ResearchDataBatch,
    TakerBuySellRecord,
)
from .validation import DatasetConflictError, from_milliseconds, milliseconds


ARCHIVE_SCHEMA_VERSION = "derivatives-archive-v1"
ResearchRecord: TypeAlias = (
    OpenInterestRecord | TakerBuySellRecord | PositioningRatioRecord
)


def _utc_now_milliseconds() -> datetime:
    value = datetime.now(timezone.utc)
    return value.replace(microsecond=(value.microsecond // 1_000) * 1_000)


class ArchiveStream(str, Enum):
    OPEN_INTEREST_CURRENT = "OPEN_INTEREST_CURRENT"
    OPEN_INTEREST_HISTORY = "OPEN_INTEREST_HISTORY"
    TAKER_BUY_SELL = "TAKER_BUY_SELL"
    GLOBAL_ACCOUNT_RATIO = "GLOBAL_ACCOUNT_RATIO"
    TOP_TRADER_ACCOUNT_RATIO = "TOP_TRADER_ACCOUNT_RATIO"
    TOP_TRADER_POSITION_RATIO = "TOP_TRADER_POSITION_RATIO"


class ArchiveRunStatus(str, Enum):
    COMPLETE = "COMPLETE"
    SOURCE_LIMITED = "SOURCE_LIMITED"
    UNAVAILABLE = "UNAVAILABLE"


def _json_value(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def _canonical_record(record: ResearchRecord) -> dict[str, object]:
    return _json_value(asdict(record))  # type: ignore[return-value]


def archive_records_fingerprint(records: Iterable[ResearchRecord]) -> str:
    payload = [_canonical_record(record) for record in records]
    encoded = json.dumps(
        payload,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class ArchiveRun:
    run_id: str
    dataset_id: str
    dataset_version: str
    source: str
    symbol: str
    market_type: MarketType
    stream: ArchiveStream
    period: str | None
    requested_start: datetime
    requested_end: datetime
    effective_start: datetime | None
    effective_end: datetime | None
    started_at: datetime
    completed_at: datetime
    status: ArchiveRunStatus
    quality_status: DataQualityStatus
    row_count: int
    fingerprint: str
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.run_id.strip() or not self.dataset_id.strip():
            raise ValueError("Archive run/dataset identifiers cannot be empty.")
        if not self.dataset_version.strip() or not self.source.strip():
            raise ValueError("Archive dataset version/source cannot be empty.")
        if MarketType(self.market_type) is not MarketType.PERPETUAL:
            raise ValueError("Archive runs must declare PERPETUAL market type.")
        requested_start = utc_datetime(self.requested_start, "requested_start")
        requested_end = utc_datetime(self.requested_end, "requested_end")
        started = utc_datetime(self.started_at, "started_at")
        completed = utc_datetime(self.completed_at, "completed_at")
        if requested_start >= requested_end:
            raise ValueError("Archive requested_start must precede requested_end.")
        if started > completed:
            raise ValueError("Archive started_at cannot follow completed_at.")
        effective_start = (
            None
            if self.effective_start is None
            else utc_datetime(self.effective_start, "effective_start")
        )
        effective_end = (
            None
            if self.effective_end is None
            else utc_datetime(self.effective_end, "effective_end")
        )
        if (effective_start is None) != (effective_end is None):
            raise ValueError("Effective archive bounds must both be set or absent.")
        if effective_start is not None and effective_start >= effective_end:  # type: ignore[operator]
            raise ValueError("Archive effective_start must precede effective_end.")
        if self.row_count < 0:
            raise ValueError("Archive row_count cannot be negative.")
        if len(self.fingerprint) != 64:
            raise ValueError("Archive fingerprint must be SHA-256.")
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "market_type", MarketType(self.market_type))
        object.__setattr__(self, "stream", ArchiveStream(self.stream))
        object.__setattr__(self, "requested_start", requested_start)
        object.__setattr__(self, "requested_end", requested_end)
        object.__setattr__(self, "effective_start", effective_start)
        object.__setattr__(self, "effective_end", effective_end)
        object.__setattr__(self, "started_at", started)
        object.__setattr__(self, "completed_at", completed)
        object.__setattr__(self, "status", ArchiveRunStatus(self.status))
        object.__setattr__(self, "quality_status", DataQualityStatus(self.quality_status))


@dataclass(frozen=True)
class ArchiveResult:
    run: ArchiveRun
    records: tuple[ResearchRecord, ...]
    idempotent_replay: bool = False

    def __post_init__(self) -> None:
        if self.run.row_count != len(self.records):
            raise ValueError("Archive result row_count does not match records.")
        if archive_records_fingerprint(self.records) != self.run.fingerprint:
            raise ValueError("Archive result fingerprint does not match records.")


@dataclass(frozen=True)
class ArchiveHealth:
    archive_start_time: datetime | None
    last_run_time: datetime | None
    last_success_time: datetime | None
    latest_event_time: datetime | None
    run_count: int
    row_count: int
    source_limited_run_count: int
    unavailable_run_count: int
    duplicate_event_count: int
    gap_count: int
    last_quality_status: DataQualityStatus | None


class DerivativesArchiveStore:
    """Immutable low-frequency archive plus run-manifest metadata."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._create_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _create_schema(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS derivatives_archive_runs (
                    run_id TEXT PRIMARY KEY,
                    dataset_id TEXT NOT NULL,
                    dataset_version TEXT NOT NULL,
                    source TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    market_type TEXT NOT NULL CHECK (market_type = 'PERPETUAL'),
                    stream TEXT NOT NULL,
                    period TEXT,
                    requested_start_ms INTEGER NOT NULL,
                    requested_end_ms INTEGER NOT NULL,
                    effective_start_ms INTEGER,
                    effective_end_ms INTEGER,
                    started_at_ms INTEGER NOT NULL,
                    completed_at_ms INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    quality_status TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    fingerprint TEXT NOT NULL,
                    notes_json TEXT NOT NULL,
                    UNIQUE (dataset_id, dataset_version)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS derivatives_archive_events (
                    dataset_id TEXT NOT NULL,
                    dataset_version TEXT NOT NULL,
                    event_index INTEGER NOT NULL,
                    record_type TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    event_time_ms INTEGER NOT NULL,
                    available_at_ms INTEGER NOT NULL,
                    received_time_ms INTEGER NOT NULL,
                    stored_time_ms INTEGER NOT NULL,
                    sequence_key INTEGER NOT NULL,
                    quality_status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL,
                    PRIMARY KEY (dataset_id, dataset_version, event_index),
                    UNIQUE (
                        dataset_id, dataset_version, event_type,
                        event_time_ms, sequence_key
                    ),
                    FOREIGN KEY (dataset_id, dataset_version)
                        REFERENCES derivatives_archive_runs(dataset_id, dataset_version)
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_derivatives_archive_health
                ON derivatives_archive_runs (symbol, stream, period, completed_at_ms)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_derivatives_archive_event_time
                ON derivatives_archive_events (
                    event_type, event_time_ms, available_at_ms
                )
                """
            )

    def save(self, result: ArchiveResult) -> ArchiveResult:
        run = result.run
        if run.market_type is not MarketType.PERPETUAL:
            raise ValueError("Spot records cannot enter the derivatives archive.")
        if archive_records_fingerprint(result.records) != run.fingerprint:
            raise ValueError("Archive fingerprint does not match records.")
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT run_id FROM derivatives_archive_runs WHERE run_id = ?",
                (run.run_id,),
            ).fetchone()
            if existing is not None:
                loaded = self.load(run.run_id, connection=connection)
                if replace(loaded, idempotent_replay=False) != replace(
                    result, idempotent_replay=False
                ):
                    raise DatasetConflictError(
                        "Archive run ID already exists with different immutable evidence."
                    )
                return replace(loaded, idempotent_replay=True)
            connection.execute(
                """
                INSERT INTO derivatives_archive_runs (
                    run_id, dataset_id, dataset_version, source, symbol,
                    market_type, stream, period, requested_start_ms,
                    requested_end_ms, effective_start_ms, effective_end_ms,
                    started_at_ms, completed_at_ms, status, quality_status,
                    row_count, fingerprint, notes_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.run_id,
                    run.dataset_id,
                    run.dataset_version,
                    run.source,
                    run.symbol,
                    run.market_type.value,
                    run.stream.value,
                    run.period,
                    milliseconds(run.requested_start),
                    milliseconds(run.requested_end),
                    None if run.effective_start is None else milliseconds(run.effective_start),
                    None if run.effective_end is None else milliseconds(run.effective_end),
                    milliseconds(run.started_at),
                    milliseconds(run.completed_at),
                    run.status.value,
                    run.quality_status.value,
                    run.row_count,
                    run.fingerprint,
                    json.dumps(run.notes, ensure_ascii=True, separators=(",", ":")),
                ),
            )
            for index, record in enumerate(result.records):
                payload = _canonical_record(record)
                payload_json = json.dumps(
                    payload,
                    ensure_ascii=True,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                payload_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
                metadata = record.metadata
                connection.execute(
                    """
                    INSERT INTO derivatives_archive_events (
                        dataset_id, dataset_version, event_index, record_type,
                        event_type, event_time_ms, available_at_ms,
                        received_time_ms, stored_time_ms, sequence_key,
                        quality_status, payload_json, payload_fingerprint
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run.dataset_id,
                        run.dataset_version,
                        index,
                        type(record).__name__,
                        metadata.event_type,
                        milliseconds(metadata.event_time),
                        milliseconds(metadata.point_in_time_available_at),
                        milliseconds(metadata.received_time),
                        milliseconds(metadata.stored_time),
                        -1 if metadata.sequence is None else metadata.sequence,
                        metadata.quality_status.value,
                        payload_json,
                        payload_hash,
                    ),
                )
        return result

    def load(
        self, run_id: str, *, connection: sqlite3.Connection | None = None
    ) -> ArchiveResult:
        owns_connection = connection is None
        active = self._connect() if connection is None else connection
        try:
            row = active.execute(
                "SELECT * FROM derivatives_archive_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Archive run {run_id!r} was not found.")
            run = self._row_to_run(row)
            rows = active.execute(
                """
                SELECT record_type, payload_json, payload_fingerprint
                FROM derivatives_archive_events
                WHERE dataset_id = ? AND dataset_version = ?
                ORDER BY event_index ASC
                """,
                (run.dataset_id, run.dataset_version),
            ).fetchall()
            records: list[ResearchRecord] = []
            for event_row in rows:
                payload_json = str(event_row["payload_json"])
                payload_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
                if payload_hash != str(event_row["payload_fingerprint"]):
                    raise DatasetConflictError("Archived event payload fingerprint is corrupt.")
                records.append(
                    self._decode_record(
                        str(event_row["record_type"]), json.loads(payload_json)
                    )
                )
            return ArchiveResult(run, tuple(records))
        finally:
            if owns_connection:
                active.close()

    def find_dataset(
        self, dataset_id: str, dataset_version: str
    ) -> ArchiveResult | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT run_id FROM derivatives_archive_runs
                WHERE dataset_id = ? AND dataset_version = ?
                """,
                (dataset_id, dataset_version),
            ).fetchone()
            if row is None:
                return None
            return self.load(str(row["run_id"]), connection=connection)

    def latest(
        self,
        *,
        symbol: str,
        stream: ArchiveStream,
        period: str | None = None,
        dataset_version: str | None = None,
    ) -> ArchiveResult | None:
        """Return the newest immutable run matching an explicit source identity."""

        clauses = ["symbol = ?", "stream = ?"]
        parameters: list[object] = [symbol.strip().upper(), ArchiveStream(stream).value]
        if period is not None:
            clauses.append("period = ?")
            parameters.append(period)
        if dataset_version is not None:
            clauses.append("dataset_version = ?")
            parameters.append(dataset_version)
        query = (
            "SELECT run_id FROM derivatives_archive_runs WHERE "
            + " AND ".join(clauses)
            + " ORDER BY completed_at_ms DESC LIMIT 1"
        )
        with self._connect() as connection:
            row = connection.execute(query, tuple(parameters)).fetchone()
            return None if row is None else self.load(str(row["run_id"]), connection=connection)

    def runs(self) -> tuple[ArchiveRun, ...]:
        """List archive manifests without mutating or decoding their evidence."""

        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM derivatives_archive_runs ORDER BY completed_at_ms, run_id"
            ).fetchall()
        return tuple(self._row_to_run(row) for row in rows)

    def health(
        self,
        *,
        symbol: str | None = None,
        stream: ArchiveStream | None = None,
        period: str | None = None,
    ) -> ArchiveHealth:
        clauses: list[str] = []
        parameters: list[object] = []
        if symbol is not None:
            clauses.append("symbol = ?")
            parameters.append(symbol.strip().upper())
        if stream is not None:
            clauses.append("stream = ?")
            parameters.append(ArchiveStream(stream).value)
        if period is not None:
            clauses.append("period = ?")
            parameters.append(period)
        where = "" if not clauses else " WHERE " + " AND ".join(clauses)
        with self._connect() as connection:
            runs = connection.execute(
                "SELECT * FROM derivatives_archive_runs" + where + " ORDER BY completed_at_ms ASC",
                tuple(parameters),
            ).fetchall()
            if not runs:
                return ArchiveHealth(None, None, None, None, 0, 0, 0, 0, 0, 0, None)
            dataset_pairs = [
                (str(row["dataset_id"]), str(row["dataset_version"])) for row in runs
            ]
            event_times: list[int] = []
            for dataset_id, dataset_version in dataset_pairs:
                event_times.extend(
                    int(row["event_time_ms"])
                    for row in connection.execute(
                        """
                        SELECT event_time_ms FROM derivatives_archive_events
                        WHERE dataset_id = ? AND dataset_version = ?
                        ORDER BY event_time_ms ASC
                        """,
                        (dataset_id, dataset_version),
                    ).fetchall()
                )
        counts: dict[int, int] = {}
        for event_time in event_times:
            counts[event_time] = counts.get(event_time, 0) + 1
        unique_times = sorted(counts)
        duplicate_count = sum(count - 1 for count in counts.values() if count > 1)
        gap_count = 0
        if period is not None and period in {"5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"}:
            unit = period[-1]
            number = int(period[:-1])
            multiplier = {"m": 60_000, "h": 3_600_000, "d": 86_400_000}[unit]
            expected = number * multiplier
            gap_count = sum(
                max(0, (current - previous) // expected - 1)
                for previous, current in zip(unique_times, unique_times[1:])
                if current - previous > expected
            )
        successful = [
            row
            for row in runs
            if str(row["status"])
            in {ArchiveRunStatus.COMPLETE.value, ArchiveRunStatus.SOURCE_LIMITED.value}
            and int(row["row_count"]) > 0
        ]
        return ArchiveHealth(
            archive_start_time=from_milliseconds(min(int(row["started_at_ms"]) for row in runs)),
            last_run_time=from_milliseconds(int(runs[-1]["completed_at_ms"])),
            last_success_time=(
                None
                if not successful
                else from_milliseconds(int(successful[-1]["completed_at_ms"]))
            ),
            latest_event_time=(
                None if not unique_times else from_milliseconds(unique_times[-1])
            ),
            run_count=len(runs),
            row_count=sum(int(row["row_count"]) for row in runs),
            source_limited_run_count=sum(
                str(row["quality_status"]) == DataQualityStatus.SOURCE_LIMITED.value
                for row in runs
            ),
            unavailable_run_count=sum(
                str(row["quality_status"]) == DataQualityStatus.UNAVAILABLE.value
                for row in runs
            ),
            duplicate_event_count=duplicate_count,
            gap_count=gap_count,
            last_quality_status=DataQualityStatus(str(runs[-1]["quality_status"])),
        )

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> ArchiveRun:
        return ArchiveRun(
            run_id=str(row["run_id"]),
            dataset_id=str(row["dataset_id"]),
            dataset_version=str(row["dataset_version"]),
            source=str(row["source"]),
            symbol=str(row["symbol"]),
            market_type=MarketType(str(row["market_type"])),
            stream=ArchiveStream(str(row["stream"])),
            period=None if row["period"] is None else str(row["period"]),
            requested_start=from_milliseconds(int(row["requested_start_ms"])),
            requested_end=from_milliseconds(int(row["requested_end_ms"])),
            effective_start=(
                None
                if row["effective_start_ms"] is None
                else from_milliseconds(int(row["effective_start_ms"]))
            ),
            effective_end=(
                None
                if row["effective_end_ms"] is None
                else from_milliseconds(int(row["effective_end_ms"]))
            ),
            started_at=from_milliseconds(int(row["started_at_ms"])),
            completed_at=from_milliseconds(int(row["completed_at_ms"])),
            status=ArchiveRunStatus(str(row["status"])),
            quality_status=DataQualityStatus(str(row["quality_status"])),
            row_count=int(row["row_count"]),
            fingerprint=str(row["fingerprint"]),
            notes=tuple(json.loads(str(row["notes_json"]))),
        )

    @staticmethod
    def _decode_record(record_type: str, raw: dict[str, object]) -> ResearchRecord:
        payload = dict(raw)
        metadata_raw = dict(payload.pop("metadata"))  # type: ignore[arg-type]
        for field in (
            "event_time",
            "received_time",
            "stored_time",
            "point_in_time_available_at",
        ):
            metadata_raw[field] = datetime.fromisoformat(str(metadata_raw[field]))
        metadata_raw["market_type"] = MarketType(str(metadata_raw["market_type"]))
        metadata_raw["quality_status"] = DataQualityStatus(
            str(metadata_raw["quality_status"])
        )
        payload["metadata"] = DerivativesEventMetadata(**metadata_raw)  # type: ignore[arg-type]
        constructors: dict[str, Any] = {
            "OpenInterestRecord": OpenInterestRecord,
            "TakerBuySellRecord": TakerBuySellRecord,
            "PositioningRatioRecord": PositioningRatioRecord,
        }
        if record_type not in constructors:
            raise DatasetConflictError(f"Unknown archive record type {record_type!r}.")
        if record_type == "PositioningRatioRecord":
            payload["family"] = PositioningRatioFamily(str(payload["family"]))
        return constructors[record_type](**payload)


class DerivativesArchiveJob:
    """One bounded idempotent collection run, safe to invoke from a scheduler."""

    def __init__(
        self,
        store: DerivativesArchiveStore,
        *,
        client: BinanceDerivativesIntelligenceClient | None = None,
        clock: Any = _utc_now_milliseconds,
    ) -> None:
        self.store = store
        self.client = client or BinanceDerivativesIntelligenceClient(clock=clock)
        self._clock = clock

    def run(
        self,
        *,
        symbol: str,
        stream: ArchiveStream,
        period: str | None,
        start: datetime,
        end: datetime,
    ) -> ArchiveResult:
        normalized_symbol = symbol.strip().upper()
        selected_stream = ArchiveStream(stream)
        requested_start = utc_datetime(start, "start")
        requested_end = utc_datetime(end, "end")
        if requested_start >= requested_end:
            raise ValueError("Archive run requires start < end.")
        if selected_stream is not ArchiveStream.OPEN_INTEREST_CURRENT and period is None:
            raise ValueError("Historical archive streams require a period.")
        identity = "|".join(
            (
                self.client.source,
                normalized_symbol,
                selected_stream.value,
                period or "SNAPSHOT",
                str(milliseconds(requested_start)),
                str(milliseconds(requested_end)),
                self.client.dataset_version,
            )
        )
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        dataset_id = f"phase4b-{digest[:24]}"
        run_id = f"archive-{digest[:24]}"
        existing = self.store.find_dataset(dataset_id, self.client.dataset_version)
        if existing is not None:
            return replace(existing, idempotent_replay=True)
        started = self._now()
        batch = self._fetch(
            normalized_symbol,
            selected_stream,
            period,
            requested_start,
            requested_end,
        )
        records = tuple(self._attach_dataset(record, dataset_id) for record in batch.records)
        completed = self._now()
        quality = batch.quality_status
        status = {
            DataQualityStatus.SOURCE_LIMITED: ArchiveRunStatus.SOURCE_LIMITED,
            DataQualityStatus.UNAVAILABLE: ArchiveRunStatus.UNAVAILABLE,
        }.get(quality, ArchiveRunStatus.COMPLETE)
        fingerprint = archive_records_fingerprint(records)
        run = ArchiveRun(
            run_id=run_id,
            dataset_id=dataset_id,
            dataset_version=self.client.dataset_version,
            source=self.client.source,
            symbol=normalized_symbol,
            market_type=MarketType.PERPETUAL,
            stream=selected_stream,
            period=period,
            requested_start=requested_start,
            requested_end=requested_end,
            effective_start=batch.effective_start,
            effective_end=batch.effective_end,
            started_at=started,
            completed_at=completed,
            status=status,
            quality_status=quality,
            row_count=len(records),
            fingerprint=fingerprint,
            notes=batch.notes,
        )
        return self.store.save(ArchiveResult(run, records))

    def _fetch(
        self,
        symbol: str,
        stream: ArchiveStream,
        period: str | None,
        start: datetime,
        end: datetime,
    ) -> ResearchDataBatch[ResearchRecord]:
        if stream is ArchiveStream.OPEN_INTEREST_CURRENT:
            record = self.client.fetch_current_open_interest(symbol)
            return ResearchDataBatch(
                (record,), start, end, start, end, DataQualityStatus.VALID, None
            )
        assert period is not None
        if stream is ArchiveStream.OPEN_INTEREST_HISTORY:
            return self.client.fetch_open_interest_history(symbol, period, start, end)
        if stream is ArchiveStream.TAKER_BUY_SELL:
            return self.client.fetch_taker_buy_sell_history(symbol, period, start, end)
        family = {
            ArchiveStream.GLOBAL_ACCOUNT_RATIO: PositioningRatioFamily.GLOBAL_ACCOUNTS,
            ArchiveStream.TOP_TRADER_ACCOUNT_RATIO: PositioningRatioFamily.TOP_TRADER_ACCOUNTS,
            ArchiveStream.TOP_TRADER_POSITION_RATIO: PositioningRatioFamily.TOP_TRADER_POSITIONS,
        }[stream]
        return self.client.fetch_positioning_history(
            symbol, period, start, end, family=family
        )

    def _attach_dataset(
        self, record: ResearchRecord, dataset_id: str
    ) -> ResearchRecord:
        metadata = replace(
            record.metadata,
            dataset_id=dataset_id,
            dataset_version=self.client.dataset_version,
        )
        return replace(record, metadata=metadata)

    def _now(self) -> datetime:
        value = utc_datetime(self._clock(), "clock")
        return value.replace(microsecond=(value.microsecond // 1_000) * 1_000)


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return utc_datetime(parsed, "CLI timestamp")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Archive one bounded public Binance derivatives research range."
    )
    parser.add_argument("--symbol", required=True, choices=("BTCUSDT", "ETHUSDT", "SOLUSDT"))
    parser.add_argument("--stream", required=True, choices=tuple(item.value for item in ArchiveStream))
    parser.add_argument("--period", default="5m")
    parser.add_argument("--start", help="UTC ISO timestamp; default is 24 hours before end")
    parser.add_argument("--end", help="UTC ISO timestamp; default is current UTC time")
    parser.add_argument(
        "--db",
        default=os.environ.get(
            "ALFRED_DERIVATIVES_INTELLIGENCE_DB",
            "data/alfred_derivatives_intelligence.sqlite3",
        ),
    )
    args = parser.parse_args(argv)
    end = _parse_utc(args.end) if args.end else datetime.now(timezone.utc)
    end = end.replace(microsecond=(end.microsecond // 1_000) * 1_000)
    start = _parse_utc(args.start) if args.start else end - timedelta(hours=24)
    stream = ArchiveStream(args.stream)
    period = None if stream is ArchiveStream.OPEN_INTEREST_CURRENT else args.period
    store = DerivativesArchiveStore(args.db)
    result = DerivativesArchiveJob(store).run(
        symbol=args.symbol,
        stream=stream,
        period=period,
        start=start,
        end=end,
    )
    print(
        json.dumps(
            {
                "run_id": result.run.run_id,
                "dataset_id": result.run.dataset_id,
                "dataset_version": result.run.dataset_version,
                "status": result.run.status.value,
                "quality_status": result.run.quality_status.value,
                "row_count": result.run.row_count,
                "fingerprint": result.run.fingerprint,
                "idempotent_replay": result.idempotent_replay,
                "notes": result.run.notes,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised as a manual CLI
    raise SystemExit(main())


__all__ = [
    "ARCHIVE_SCHEMA_VERSION",
    "ArchiveHealth",
    "ArchiveResult",
    "ArchiveRun",
    "ArchiveRunStatus",
    "ArchiveStream",
    "DerivativesArchiveJob",
    "DerivativesArchiveStore",
    "archive_records_fingerprint",
    "main",
]
