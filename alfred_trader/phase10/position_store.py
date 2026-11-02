"""Separate append-only V2 PositionOutcome storage.

This store is completely independent from the V1 EvidenceStore and uses
a separate database file. It must not open or modify the V1 evidence database.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Mapping, Sequence

from .position_contracts import OutcomeQuality, PositionOutcome, ShadowTrack


def _jsonable(value: object) -> object:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    return value


def _decode_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def _decode_outcome(row: Mapping[str, object]) -> PositionOutcome:
    """Decode a database row into a PositionOutcome."""
    data = dict(row)
    # Convert enums
    data["track"] = ShadowTrack(data["track"])
    data["quality"] = OutcomeQuality(data["quality"])
    # Convert tuples
    data["regime_transitions"] = tuple(data.get("regime_transitions", ()))
    data["quality_notes"] = tuple(data.get("quality_notes", ()))
    data["evaluation_ids"] = tuple(data.get("evaluation_ids", ()))
    data["data_fingerprints"] = dict(data.get("data_fingerprints", {}))
    # Parse datetimes
    for key in ("decision_time", "entry_time", "close_time"):
        if key in data and isinstance(data[key], str):
            data[key] = _decode_datetime(data[key])
    return PositionOutcome(**data)


class PositionOutcomeStore:
    """SQLite store for immutable V2 PositionOutcome records.

    Uses a completely separate database from the V1 evidence store.
    """

    def __init__(self, path: str | Path, *, read_only: bool = False) -> None:
        self.path = Path(path)
        self.read_only = read_only
        if read_only:
            if not self.path.is_file():
                raise FileNotFoundError(self.path)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS position_outcomes (
              position_outcome_id TEXT PRIMARY KEY,
              position_id TEXT NOT NULL UNIQUE,
              track TEXT NOT NULL,
              symbol TEXT NOT NULL,
              close_time TEXT NOT NULL,
              quality TEXT NOT NULL,
              fingerprint TEXT NOT NULL,
              payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS pos_outcomes_track_time
              ON position_outcomes(track, close_time);
            CREATE INDEX IF NOT EXISTS pos_outcomes_symbol_time
              ON position_outcomes(symbol, close_time);
            CREATE INDEX IF NOT EXISTS pos_outcomes_quality
              ON position_outcomes(quality);
            """)

    def _connect(self, *, write: bool = False) -> sqlite3.Connection:
        if write and self.read_only:
            raise PermissionError("PositionOutcomeStore is read-only.")
        if self.read_only:
            db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
            db.execute("PRAGMA query_only=ON")
            return db
        return sqlite3.connect(self.path, timeout=30)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connect(write=True) as db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def save_position_outcome(self, outcome: PositionOutcome, *,
                               db: sqlite3.Connection | None = None) -> bool:
        """Save a PositionOutcome. Immutable insert only.

        Returns:
            True if inserted, False if identical duplicate (idempotent).

        Raises:
            ValueError: If position_id exists with different fingerprint.
        """
        if db is None:
            with self.transaction() as connection:
                return self.save_position_outcome(outcome, db=connection)

        payload = json.dumps(_jsonable(asdict(outcome)), sort_keys=True)
        existing = db.execute(
            "SELECT fingerprint, payload_json FROM position_outcomes WHERE position_id=?",
            (outcome.position_id,)
        ).fetchone()
        if existing is not None:
            # Additive optional field: omitted legacy key means unknown, not a
            # different record. Compare without rewriting historical JSON.
            existing_payload = json.loads(existing[1])
            existing_payload.setdefault("exit_reason", None)
            if existing[0] != outcome.fingerprint or json.dumps(existing_payload, sort_keys=True) != payload:
                raise ValueError(
                    "PositionOutcome is immutable and conflicts with existing evidence."
                )
            return False

        db.execute(
            """INSERT INTO position_outcomes
               (position_outcome_id, position_id, track, symbol, close_time,
                quality, fingerprint, payload_json)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                outcome.position_outcome_id,
                outcome.position_id,
                outcome.track.value,
                outcome.symbol,
                outcome.close_time.isoformat(),
                outcome.quality.value,
                outcome.fingerprint,
                payload,
            )
        )
        return True

    def position_outcome_for_position(self, position_id: str) -> PositionOutcome | None:
        """Retrieve a PositionOutcome by its Phase 9 position_id."""
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT payload_json FROM position_outcomes WHERE position_id=?",
                (position_id,)
            ).fetchone()
            if row is None:
                return None
            return _decode_outcome(json.loads(row["payload_json"]))

    def position_outcomes(self, *,
                           track: ShadowTrack | None = None,
                           quality: OutcomeQuality | None = None,
                           limit: int = 100) -> tuple[PositionOutcome, ...]:
        """Query PositionOutcomes with optional filters."""
        query = "SELECT payload_json FROM position_outcomes"
        params: list[object] = []
        conditions = []
        if track is not None:
            conditions.append("track=?"); params.append(track.value)
        if quality is not None:
            conditions.append("quality=?"); params.append(quality.value)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY close_time DESC LIMIT ?"
        params.append(limit)

        with self._connect() as db:
            rows = db.execute(query, params).fetchall()
        return tuple(_decode_outcome(json.loads(row[0])) for row in rows)

    def count(self) -> int:
        with self._connect() as db:
            return int(db.execute("SELECT COUNT(*) FROM position_outcomes").fetchone()[0])

    def tables_exist(self) -> bool:
        """Check if V2 tables exist (useful for read-only mode validation)."""
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='position_outcomes'"
            ).fetchone()
            return row is not None

    def quick_check(self) -> str:
        with self._connect() as db:
            return db.execute("PRAGMA quick_check").fetchone()[0]
