"""Immutable, versioned SQLite cache for derivatives research datasets."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Iterable

from .models import (
    BasisRecord,
    DatasetKind,
    DatasetMetadata,
    FundingRateRecord,
    IndexPriceCandle,
    MarketType,
    MarkPriceCandle,
    MarkPriceRecord,
    PerpetualCandle,
    PublishedFundingEstimate,
    VersionedDataset,
    records_fingerprint,
)
from .validation import DatasetConflictError, DerivativesValidationError, milliseconds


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


class SQLiteDerivativesStore:
    """Persist complete immutable dataset versions separately from spot data.

    The store never uses ``UPDATE`` or ``INSERT OR REPLACE``.  Re-saving an
    identical object is idempotent; attempting to reuse an ID/version for
    different metadata or content fails explicitly.
    """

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
                CREATE TABLE IF NOT EXISTS derivative_datasets (
                    dataset_id TEXT NOT NULL,
                    dataset_version TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    source TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    market_type TEXT NOT NULL CHECK (market_type = 'PERPETUAL'),
                    timeframe TEXT,
                    start_time_ms INTEGER NOT NULL,
                    end_time_ms INTEGER NOT NULL,
                    retrieved_at_ms INTEGER NOT NULL,
                    row_count INTEGER NOT NULL,
                    fingerprint TEXT NOT NULL,
                    PRIMARY KEY (dataset_id, dataset_version)
                ) WITHOUT ROWID
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS derivative_dataset_rows (
                    dataset_id TEXT NOT NULL,
                    dataset_version TEXT NOT NULL,
                    row_index INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (dataset_id, dataset_version, row_index),
                    FOREIGN KEY (dataset_id, dataset_version)
                        REFERENCES derivative_datasets(dataset_id, dataset_version)
                ) WITHOUT ROWID
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_derivative_dataset_lookup
                ON derivative_datasets (
                    kind, source, symbol, timeframe, start_time_ms, end_time_ms,
                    dataset_version
                )
                """
            )

    def save_dataset(self, dataset: VersionedDataset[Any]) -> DatasetMetadata:
        metadata = dataset.metadata
        if metadata.market_type is not MarketType.PERPETUAL:
            raise DerivativesValidationError("Spot data cannot enter the derivatives store.")
        if records_fingerprint(dataset.records) != metadata.fingerprint:
            raise DerivativesValidationError("Dataset fingerprint does not match payload.")
        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT * FROM derivative_datasets
                WHERE dataset_id = ? AND dataset_version = ?
                """,
                (metadata.dataset_id, metadata.dataset_version),
            ).fetchone()
            if existing is not None:
                stored = self._row_to_metadata(existing)
                if stored != metadata:
                    raise DatasetConflictError(
                        "Dataset ID/version already exists with different immutable metadata."
                    )
                loaded = self._load_with_connection(
                    metadata.dataset_id, metadata.dataset_version, connection
                )
                if loaded.records != dataset.records:
                    raise DatasetConflictError(
                        "Dataset ID/version already exists with different immutable rows."
                    )
                return stored
            connection.execute(
                """
                INSERT INTO derivative_datasets (
                    dataset_id, dataset_version, kind, source, symbol, market_type,
                    timeframe, start_time_ms, end_time_ms, retrieved_at_ms,
                    row_count, fingerprint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    metadata.dataset_id,
                    metadata.dataset_version,
                    metadata.kind.value,
                    metadata.source,
                    metadata.symbol,
                    metadata.market_type.value,
                    metadata.timeframe,
                    milliseconds(metadata.start_time),
                    milliseconds(metadata.end_time),
                    milliseconds(metadata.retrieved_at),
                    metadata.row_count,
                    metadata.fingerprint,
                ),
            )
            connection.executemany(
                """
                INSERT INTO derivative_dataset_rows (
                    dataset_id, dataset_version, row_index, payload_json
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    (
                        metadata.dataset_id,
                        metadata.dataset_version,
                        index,
                        json.dumps(
                            _json_value(asdict(record)),
                            ensure_ascii=True,
                            sort_keys=True,
                            separators=(",", ":"),
                            allow_nan=False,
                        ),
                    )
                    for index, record in enumerate(dataset.records)
                ),
            )
        return metadata

    put = save_dataset

    def load_dataset(self, dataset_id: str, dataset_version: str) -> VersionedDataset[Any]:
        with self._connect() as connection:
            return self._load_with_connection(dataset_id, dataset_version, connection)

    get = load_dataset

    def _load_with_connection(
        self,
        dataset_id: str,
        dataset_version: str,
        connection: sqlite3.Connection,
    ) -> VersionedDataset[Any]:
        metadata_row = connection.execute(
            """
            SELECT * FROM derivative_datasets
            WHERE dataset_id = ? AND dataset_version = ?
            """,
            (dataset_id, dataset_version),
        ).fetchone()
        if metadata_row is None:
            raise KeyError(f"Derivatives dataset {dataset_id!r}/{dataset_version!r} was not found.")
        metadata = self._row_to_metadata(metadata_row)
        rows = connection.execute(
            """
            SELECT payload_json FROM derivative_dataset_rows
            WHERE dataset_id = ? AND dataset_version = ?
            ORDER BY row_index ASC
            """,
            (dataset_id, dataset_version),
        ).fetchall()
        try:
            records = tuple(
                self._decode_record(metadata.kind, json.loads(row["payload_json"]))
                for row in rows
            )
            return VersionedDataset(metadata, records)
        except (TypeError, ValueError, KeyError, json.JSONDecodeError) as exc:
            raise DerivativesValidationError(
                f"Cached derivatives dataset {dataset_id!r} is corrupt."
            ) from exc

    def find_exact(
        self,
        *,
        kind: DatasetKind,
        source: str,
        symbol: str,
        timeframe: str | None,
        start_time: datetime,
        end_time: datetime,
        dataset_version: str,
    ) -> VersionedDataset[Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT dataset_id, dataset_version FROM derivative_datasets
                WHERE kind = ? AND source = ? AND symbol = ?
                  AND market_type = 'PERPETUAL'
                  AND timeframe IS ?
                  AND start_time_ms = ? AND end_time_ms = ?
                  AND dataset_version = ?
                ORDER BY retrieved_at_ms DESC
                LIMIT 1
                """,
                (
                    kind.value,
                    source,
                    symbol.strip().upper(),
                    timeframe,
                    milliseconds(start_time),
                    milliseconds(end_time),
                    dataset_version,
                ),
            ).fetchone()
            if row is None:
                return None
            return self._load_with_connection(
                str(row["dataset_id"]), str(row["dataset_version"]), connection
            )

    def list_metadata(self, *, kind: DatasetKind | None = None) -> tuple[DatasetMetadata, ...]:
        query = "SELECT * FROM derivative_datasets"
        parameters: tuple[object, ...] = ()
        if kind is not None:
            query += " WHERE kind = ?"
            parameters = (kind.value,)
        query += " ORDER BY retrieved_at_ms ASC, dataset_id ASC"
        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return tuple(self._row_to_metadata(row) for row in rows)

    @staticmethod
    def _row_to_metadata(row: sqlite3.Row) -> DatasetMetadata:
        from .validation import from_milliseconds

        return DatasetMetadata(
            dataset_id=str(row["dataset_id"]),
            dataset_version=str(row["dataset_version"]),
            kind=DatasetKind(str(row["kind"])),
            source=str(row["source"]),
            symbol=str(row["symbol"]),
            market_type=MarketType(str(row["market_type"])),
            timeframe=str(row["timeframe"]) if row["timeframe"] is not None else None,
            start_time=from_milliseconds(int(row["start_time_ms"])),
            end_time=from_milliseconds(int(row["end_time_ms"])),
            retrieved_at=from_milliseconds(int(row["retrieved_at_ms"])),
            row_count=int(row["row_count"]),
            fingerprint=str(row["fingerprint"]),
        )

    @staticmethod
    def _decode_record(kind: DatasetKind, raw: dict[str, object]) -> object:
        payload = dict(raw)
        if "market_type" in payload:
            payload["market_type"] = MarketType(str(payload["market_type"]))
        time_fields = {
            DatasetKind.PERPETUAL_CANDLES: ("open_time", "close_time"),
            DatasetKind.MARK_PRICE_CANDLES: ("open_time", "close_time"),
            DatasetKind.INDEX_PRICE_CANDLES: ("open_time", "close_time"),
            DatasetKind.MARK_PRICE_RECORDS: ("timestamp",),
            DatasetKind.FUNDING_RATES: ("funding_time", "retrieved_at"),
            DatasetKind.PUBLISHED_FUNDING_ESTIMATES: (
                "published_at",
                "funding_time",
                "retrieved_at",
            ),
            DatasetKind.BASIS: ("timestamp",),
        }[kind]
        for field in time_fields:
            payload[field] = datetime.fromisoformat(str(payload[field]))
        constructors = {
            DatasetKind.PERPETUAL_CANDLES: PerpetualCandle,
            DatasetKind.MARK_PRICE_CANDLES: MarkPriceCandle,
            DatasetKind.INDEX_PRICE_CANDLES: IndexPriceCandle,
            DatasetKind.MARK_PRICE_RECORDS: MarkPriceRecord,
            DatasetKind.FUNDING_RATES: FundingRateRecord,
            DatasetKind.PUBLISHED_FUNDING_ESTIMATES: PublishedFundingEstimate,
            DatasetKind.BASIS: BasisRecord,
        }
        return constructors[kind](**payload)  # type: ignore[arg-type]


DerivativesDatasetStore = SQLiteDerivativesStore


__all__ = ["DerivativesDatasetStore", "SQLiteDerivativesStore"]
