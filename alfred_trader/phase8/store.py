"""Separate append-only storage for unified snapshots and regime transitions."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path

from .contracts import RegimeTransition, UnifiedIntelligenceSnapshot


def _jsonable(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if hasattr(value, "value"):
        return value.value
    if is_dataclass(value):
        return {key: _jsonable(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    return value


class Phase8Store:
    def __init__(self, path: str | Path = "data/phase8_unified_intelligence.sqlite3") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def _init(self):
        with self._connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS unified_snapshots (
              fingerprint TEXT PRIMARY KEY, as_of TEXT NOT NULL,
              payload_json TEXT NOT NULL, schema_version TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS regime_transitions (
              fingerprint TEXT PRIMARY KEY, as_of TEXT NOT NULL,
              payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS unified_snapshots_as_of_idx ON unified_snapshots(as_of);
            CREATE INDEX IF NOT EXISTS regime_transitions_as_of_idx ON regime_transitions(as_of);
            """)

    def save_snapshot(self, snapshot: UnifiedIntelligenceSnapshot) -> bool:
        with self._connect() as db:
            inserted = db.execute(
                "INSERT OR IGNORE INTO unified_snapshots VALUES (?,?,?,?)",
                (snapshot.fingerprint, snapshot.as_of.isoformat(),
                 json.dumps(_jsonable(snapshot), sort_keys=True), snapshot.schema_version),
            ).rowcount == 1
            for transition in snapshot.regime.transition_history:
                db.execute(
                    "INSERT OR IGNORE INTO regime_transitions VALUES (?,?,?)",
                    (transition.fingerprint, transition.as_of.isoformat(), json.dumps(_jsonable(transition), sort_keys=True)),
                )
            return inserted

    def snapshot_count(self) -> int:
        with self._connect() as db:
            return int(db.execute("SELECT COUNT(*) FROM unified_snapshots").fetchone()[0])

    def transitions(self) -> tuple[RegimeTransition, ...]:
        values: list[RegimeTransition] = []
        with self._connect() as db:
            rows = db.execute("SELECT payload_json FROM regime_transitions ORDER BY as_of").fetchall()
        for row in rows:
            payload = json.loads(row[0])
            values.append(RegimeTransition(
                transition_id=payload["transition_id"], as_of=datetime.fromisoformat(payload["as_of"]),
                previous_regime=payload["previous_regime"], new_regime=payload["new_regime"],
                reasons=tuple(payload["reasons"]), fingerprint=payload["fingerprint"],
            ))
        return tuple(values)
