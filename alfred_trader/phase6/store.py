"""Separate append-only SQLite evidence store for Phase 6."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .contracts import NarrativeRecord, OnChainRecord, Phase6Health


def _iso(value):
    return None if value is None else value.astimezone(timezone.utc).isoformat()


class Phase6Store:
    def __init__(self, path: str | Path = "data/phase6_intelligence.sqlite3") -> None:
        self.path = Path(path); self.path.parent.mkdir(parents=True, exist_ok=True); self._init()

    def _connect(self):
        db = sqlite3.connect(self.path); db.row_factory = sqlite3.Row; return db

    def _init(self):
        with self._connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS on_chain (fingerprint TEXT PRIMARY KEY, record_id TEXT NOT NULL, payload_json TEXT NOT NULL, observed_at TEXT NOT NULL, received_at TEXT NOT NULL, source TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS narratives (fingerprint TEXT PRIMARY KEY, record_id TEXT NOT NULL, payload_json TEXT NOT NULL, observed_at TEXT NOT NULL, received_at TEXT NOT NULL, source TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS source_health (source TEXT PRIMARY KEY, payload_json TEXT NOT NULL, checked_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS on_chain_received_idx ON on_chain(received_at);
            CREATE INDEX IF NOT EXISTS narratives_received_idx ON narratives(received_at);
            """)

    @staticmethod
    def _payload(value):
        data = asdict(value)
        for key, item in list(data.items()):
            if isinstance(item, datetime): data[key] = _iso(item)
            elif hasattr(item, "value"): data[key] = item.value
            elif isinstance(item, tuple): data[key] = list(item)
        return data

    def save_on_chain(self, record: OnChainRecord) -> bool:
        with self._connect() as db:
            return db.execute("INSERT OR IGNORE INTO on_chain VALUES (?,?,?,?,?,?)", (record.fingerprint, record.record_id, json.dumps(self._payload(record), sort_keys=True), _iso(record.observed_at), _iso(record.received_at), record.source)).rowcount == 1

    def save_narrative(self, record: NarrativeRecord) -> bool:
        with self._connect() as db:
            return db.execute("INSERT OR IGNORE INTO narratives VALUES (?,?,?,?,?,?)", (record.fingerprint, record.record_id, json.dumps(self._payload(record), sort_keys=True), _iso(record.observed_at), _iso(record.received_at), record.source)).rowcount == 1

    def save_health(self, health: Phase6Health) -> None:
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO source_health VALUES (?,?,?)", (health.source, json.dumps(self._payload(health), sort_keys=True), _iso(health.checked_at)))

    def on_chain_as_of(self, as_of: datetime):
        from .serialization import on_chain_from_payload
        with self._connect() as db:
            return tuple(on_chain_from_payload(json.loads(row[0])) for row in db.execute("SELECT payload_json FROM on_chain WHERE received_at <= ? ORDER BY observed_at", (_iso(as_of),)))

    def narratives_as_of(self, as_of: datetime):
        from .serialization import narrative_from_payload
        with self._connect() as db:
            return tuple(narrative_from_payload(json.loads(row[0])) for row in db.execute("SELECT payload_json FROM narratives WHERE received_at <= ? ORDER BY observed_at", (_iso(as_of),)))

    def health(self):
        from .serialization import health_from_payload
        with self._connect() as db:
            return tuple(health_from_payload(json.loads(row[0])) for row in db.execute("SELECT payload_json FROM source_health ORDER BY source"))
