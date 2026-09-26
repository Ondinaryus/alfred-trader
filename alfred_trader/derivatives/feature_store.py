"""Versioned point-in-time feature storage with deterministic lineage."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Iterable, Mapping

from .snapshot import (
    DERIVATIVES_FEATURE_NAMES,
    DERIVATIVES_FEATURE_VERSION,
    DerivativesSnapshot,
)


FEATURE_ROW_SCHEMA_VERSION = "derivatives-feature-row-v1"


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class DerivativesFeatureRow:
    symbol: str
    timestamp: datetime
    available_at: datetime
    features: Mapping[str, float | str | bool | None]
    availability_mask: Mapping[str, bool]
    stale_mask: Mapping[str, bool]
    source_dataset_ids: tuple[str, ...]
    coverage_score: float
    feature_version: str = DERIVATIVES_FEATURE_VERSION
    schema_version: str = FEATURE_ROW_SCHEMA_VERSION
    fingerprint: str = ""

    def __post_init__(self) -> None:
        symbol = str(self.symbol).strip().upper()
        if not symbol:
            raise ValueError("symbol cannot be empty.")
        timestamp = _utc(self.timestamp, "timestamp")
        available_at = _utc(self.available_at, "available_at")
        if available_at > timestamp:
            raise ValueError("A feature row cannot be available after its decision timestamp.")
        expected = set(DERIVATIVES_FEATURE_NAMES)
        if set(self.features) != expected:
            raise ValueError("Feature row must contain every derivatives feature.")
        if set(self.availability_mask) != expected or set(self.stale_mask) != expected:
            raise ValueError("Feature availability/stale masks must match the feature contract.")
        for name in expected:
            value = self.features[name]
            if not self.availability_mask[name] and value is not None:
                raise ValueError("Unavailable features must remain None, not numeric zero.")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("Feature values must be finite.")
        if not math.isfinite(self.coverage_score) or not 0 <= self.coverage_score <= 100:
            raise ValueError("coverage_score must be within [0, 100].")
        if self.feature_version != DERIVATIVES_FEATURE_VERSION:
            raise ValueError("Unsupported feature version.")
        if self.schema_version != FEATURE_ROW_SCHEMA_VERSION:
            raise ValueError("Unsupported feature-row schema version.")
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "timestamp", timestamp)
        object.__setattr__(self, "available_at", available_at)
        object.__setattr__(self, "features", MappingProxyType(dict(self.features)))
        object.__setattr__(
            self, "availability_mask", MappingProxyType(dict(self.availability_mask))
        )
        object.__setattr__(self, "stale_mask", MappingProxyType(dict(self.stale_mask)))
        object.__setattr__(
            self,
            "source_dataset_ids",
            tuple(sorted(set(str(value).strip() for value in self.source_dataset_ids if str(value).strip()))),
        )
        expected_fingerprint = feature_row_fingerprint(self, include_stored_fingerprint=False)
        if self.fingerprint and self.fingerprint != expected_fingerprint:
            raise ValueError("Feature-row fingerprint does not match its content.")
        object.__setattr__(self, "fingerprint", expected_fingerprint)

    @classmethod
    def from_snapshot(cls, snapshot: DerivativesSnapshot) -> "DerivativesFeatureRow":
        availability = snapshot.availability
        known_available_times = tuple(
            item.point_in_time_available_at
            for item in availability.values()
            if item.point_in_time_available_at is not None
        )
        available_at = max(known_available_times, default=snapshot.timestamp)
        return cls(
            symbol=snapshot.symbol,
            timestamp=snapshot.timestamp,
            available_at=available_at,
            features=dict(snapshot.values),
            availability_mask={name: item.available for name, item in availability.items()},
            stale_mask={name: item.stale for name, item in availability.items()},
            source_dataset_ids=snapshot.source_dataset_ids,
            coverage_score=snapshot.coverage_score,
            feature_version=snapshot.feature_version,
        )


def _row_payload(
    row: DerivativesFeatureRow, *, include_stored_fingerprint: bool
) -> dict[str, object]:
    payload: dict[str, object] = {
        "symbol": row.symbol,
        "timestamp": row.timestamp.isoformat(),
        "available_at": row.available_at.isoformat(),
        "features": dict(row.features),
        "availability_mask": dict(row.availability_mask),
        "stale_mask": dict(row.stale_mask),
        "source_dataset_ids": list(row.source_dataset_ids),
        "coverage_score": row.coverage_score,
        "feature_version": row.feature_version,
        "schema_version": row.schema_version,
        "fingerprint": row.fingerprint,
    }
    if not include_stored_fingerprint:
        payload.pop("fingerprint", None)
    return payload


def feature_row_fingerprint(
    row: DerivativesFeatureRow, *, include_stored_fingerprint: bool = False
) -> str:
    return hashlib.sha256(
        _canonical_json(
            _row_payload(row, include_stored_fingerprint=include_stored_fingerprint)
        ).encode("utf-8")
    ).hexdigest()


def feature_dataset_fingerprint(rows: Iterable[DerivativesFeatureRow]) -> str:
    ordered = sorted(
        rows,
        key=lambda value: (
            value.symbol,
            value.timestamp,
            value.feature_version,
            value.fingerprint,
        ),
    )
    return hashlib.sha256(
        _canonical_json([value.fingerprint for value in ordered]).encode("utf-8")
    ).hexdigest()


class SQLiteDerivativesFeatureStore:
    """Append-oriented derived feature store.

    Derived feature rows are compact and query-oriented, so SQLite is used
    here.  High-volume raw trade/depth events belong in the separate raw
    archive layer.  Reusing an identity with different content is rejected.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS derivatives_features (
                    symbol TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    available_at TEXT NOT NULL,
                    feature_version TEXT NOT NULL,
                    schema_version TEXT NOT NULL,
                    coverage_score REAL NOT NULL,
                    features_json TEXT NOT NULL,
                    availability_json TEXT NOT NULL,
                    stale_json TEXT NOT NULL,
                    lineage_json TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    PRIMARY KEY (symbol, timestamp, feature_version)
                )
                """
            )

    def save(self, row: DerivativesFeatureRow) -> bool:
        identity = (row.symbol, row.timestamp.isoformat(), row.feature_version)
        payload = (
            row.available_at.isoformat(),
            row.schema_version,
            row.coverage_score,
            _canonical_json(dict(row.features)),
            _canonical_json(dict(row.availability_mask)),
            _canonical_json(dict(row.stale_mask)),
            _canonical_json(list(row.source_dataset_ids)),
            row.fingerprint,
        )
        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT available_at, schema_version, coverage_score, features_json,
                       availability_json, stale_json, lineage_json, fingerprint
                  FROM derivatives_features
                 WHERE symbol=? AND timestamp=? AND feature_version=?
                """,
                identity,
            ).fetchone()
            if existing is not None:
                if tuple(existing) != payload:
                    raise ValueError(
                        "Feature-row identity already exists with different immutable content."
                    )
                return False
            connection.execute(
                """
                INSERT INTO derivatives_features (
                    symbol, timestamp, feature_version, available_at,
                    schema_version, coverage_score, features_json,
                    availability_json, stale_json, lineage_json, fingerprint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                identity + payload,
            )
        return True

    def rows(
        self,
        *,
        symbol: str | None = None,
        feature_version: str = DERIVATIVES_FEATURE_VERSION,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> tuple[DerivativesFeatureRow, ...]:
        clauses = ["feature_version=?"]
        params: list[object] = [feature_version]
        if symbol is not None:
            clauses.append("symbol=?")
            params.append(str(symbol).strip().upper())
        if start is not None:
            clauses.append("timestamp>=?")
            params.append(_utc(start, "start").isoformat())
        if end is not None:
            clauses.append("timestamp<?")
            params.append(_utc(end, "end").isoformat())
        sql = (
            "SELECT * FROM derivatives_features WHERE "
            + " AND ".join(clauses)
            + " ORDER BY timestamp, symbol"
        )
        with self._connect() as connection:
            return tuple(self._decode(value) for value in connection.execute(sql, params))

    def as_of(
        self,
        symbol: str,
        timestamp: datetime,
        *,
        feature_version: str = DERIVATIVES_FEATURE_VERSION,
    ) -> DerivativesFeatureRow | None:
        cutoff = _utc(timestamp, "timestamp").isoformat()
        with self._connect() as connection:
            value = connection.execute(
                """
                SELECT * FROM derivatives_features
                 WHERE symbol=? AND feature_version=?
                   AND timestamp<=? AND available_at<=?
                 ORDER BY timestamp DESC LIMIT 1
                """,
                (str(symbol).strip().upper(), feature_version, cutoff, cutoff),
            ).fetchone()
        return None if value is None else self._decode(value)

    def fingerprint(
        self,
        *,
        symbol: str | None = None,
        feature_version: str = DERIVATIVES_FEATURE_VERSION,
    ) -> str:
        return feature_dataset_fingerprint(
            self.rows(symbol=symbol, feature_version=feature_version)
        )

    @staticmethod
    def _decode(value: sqlite3.Row) -> DerivativesFeatureRow:
        row = DerivativesFeatureRow(
            symbol=value["symbol"],
            timestamp=datetime.fromisoformat(value["timestamp"]),
            available_at=datetime.fromisoformat(value["available_at"]),
            features=json.loads(value["features_json"]),
            availability_mask=json.loads(value["availability_json"]),
            stale_mask=json.loads(value["stale_json"]),
            source_dataset_ids=tuple(json.loads(value["lineage_json"])),
            coverage_score=float(value["coverage_score"]),
            feature_version=value["feature_version"],
            schema_version=value["schema_version"],
            fingerprint=value["fingerprint"],
        )
        return row


def replay_feature_rows(
    rows: Iterable[DerivativesFeatureRow],
) -> tuple[DerivativesFeatureRow, ...]:
    """Return deterministic chronological replay and reject identity conflicts."""

    unique: dict[tuple[str, datetime, str], DerivativesFeatureRow] = {}
    for row in rows:
        key = (row.symbol, row.timestamp, row.feature_version)
        previous = unique.get(key)
        if previous is not None and previous.fingerprint != row.fingerprint:
            raise ValueError("Conflicting feature rows share a replay identity.")
        unique[key] = row
    return tuple(
        sorted(
            unique.values(),
            key=lambda value: (value.timestamp, value.symbol, value.feature_version),
        )
    )


__all__ = [
    "FEATURE_ROW_SCHEMA_VERSION",
    "DerivativesFeatureRow",
    "SQLiteDerivativesFeatureStore",
    "feature_dataset_fingerprint",
    "feature_row_fingerprint",
    "replay_feature_rows",
]
