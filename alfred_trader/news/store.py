"""Append-only SQLite store for Phase 5 news and macro evidence."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .contracts import EventRecord, MacroRecord, SourceHealth


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(timezone.utc).isoformat()


class NewsMacroStore:
    """Separate evidence store; inserts are idempotent by immutable fingerprint."""

    def __init__(self, path: str | Path = "data/news_macro.sqlite3") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def _init(self) -> None:
        with self._connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS events (
              fingerprint TEXT PRIMARY KEY, event_id TEXT NOT NULL, payload_json TEXT NOT NULL,
              published_at TEXT NOT NULL, received_at TEXT NOT NULL, source TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS macro_records (
              fingerprint TEXT PRIMARY KEY, record_id TEXT NOT NULL, payload_json TEXT NOT NULL,
              effective_at TEXT, received_at TEXT NOT NULL, source TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS source_health (
              source TEXT PRIMARY KEY, payload_json TEXT NOT NULL, checked_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_received_idx ON events(received_at);
            CREATE INDEX IF NOT EXISTS macro_received_idx ON macro_records(received_at);
            """)

    @staticmethod
    def _payload(value) -> dict[str, object]:
        data = asdict(value)
        for key, item in list(data.items()):
            if isinstance(item, datetime):
                data[key] = _iso(item)
            elif hasattr(item, "value"):
                data[key] = item.value
            elif isinstance(item, tuple):
                data[key] = list(item)
        return data

    def save_event(self, record: EventRecord) -> bool:
        with self._connect() as db:
            cursor = db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?)", (
                record.fingerprint, record.event_id, json.dumps(self._payload(record), sort_keys=True),
                _iso(record.published_at), _iso(record.received_at), record.source,
            ))
            return cursor.rowcount == 1

    def save_macro(self, record: MacroRecord) -> bool:
        with self._connect() as db:
            cursor = db.execute("INSERT OR IGNORE INTO macro_records VALUES (?,?,?,?,?,?)", (
                record.fingerprint, record.record_id, json.dumps(self._payload(record), sort_keys=True),
                _iso(record.effective_at), _iso(record.received_at), record.source,
            ))
            return cursor.rowcount == 1

    def save_health(self, health: SourceHealth) -> None:
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO source_health VALUES (?,?,?)", (
                health.source, json.dumps(self._payload(health), sort_keys=True), _iso(health.checked_at),
            ))

    def events_as_of(self, as_of: datetime) -> tuple[EventRecord, ...]:
        from .serialization import event_from_payload
        with self._connect() as db:
            rows = db.execute("SELECT payload_json FROM events WHERE received_at <= ? ORDER BY published_at", (_iso(as_of),)).fetchall()
        return tuple(event_from_payload(json.loads(row[0])) for row in rows)

    def macro_as_of(self, as_of: datetime) -> tuple[MacroRecord, ...]:
        from .serialization import macro_from_payload
        with self._connect() as db:
            rows = db.execute("SELECT payload_json FROM macro_records WHERE received_at <= ? ORDER BY COALESCE(effective_at, received_at)", (_iso(as_of),)).fetchall()
        return tuple(macro_from_payload(json.loads(row[0])) for row in rows)

    def health(self) -> tuple[SourceHealth, ...]:
        from .serialization import health_from_payload
        with self._connect() as db:
            rows = db.execute("SELECT payload_json FROM source_health ORDER BY source").fetchall()
        return tuple(health_from_payload(json.loads(row[0])) for row in rows)
