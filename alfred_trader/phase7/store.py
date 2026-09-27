"""Separate append-only SQLite store for Phase 7 evidence."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .contracts import PoolRecord, SourceHealth, TokenCandidate, TokenRiskRecord


def _iso(value):
    return None if value is None else value.astimezone(timezone.utc).isoformat()


class Phase7Store:
    def __init__(self, path: str | Path = "data/phase7_token_risk.sqlite3") -> None:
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
            CREATE TABLE IF NOT EXISTS candidates (fingerprint TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, payload_json TEXT NOT NULL, received_at TEXT NOT NULL, source TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS pools (fingerprint TEXT PRIMARY KEY, pool_id TEXT NOT NULL, payload_json TEXT NOT NULL, observed_at TEXT NOT NULL, received_at TEXT NOT NULL, source TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS risks (fingerprint TEXT PRIMARY KEY, risk_id TEXT NOT NULL, payload_json TEXT NOT NULL, observed_at TEXT NOT NULL, received_at TEXT NOT NULL, source TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS source_health (source TEXT PRIMARY KEY, payload_json TEXT NOT NULL, checked_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS candidates_received_idx ON candidates(received_at);
            CREATE INDEX IF NOT EXISTS pools_received_idx ON pools(received_at);
            CREATE INDEX IF NOT EXISTS risks_received_idx ON risks(received_at);
            """)

    @staticmethod
    def _payload(value):
        data = asdict(value)
        for key, item in list(data.items()):
            if isinstance(item, datetime):
                data[key] = _iso(item)
            elif hasattr(item, "value"):
                data[key] = item.value
            elif isinstance(item, tuple):
                data[key] = list(item)
        return data

    def _save(self, table: str, columns: tuple[str, ...], values: tuple[object, ...]) -> bool:
        placeholders = ",".join("?" for _ in columns)
        with self._connect() as db:
            return db.execute(f"INSERT OR IGNORE INTO {table} ({','.join(columns)}) VALUES ({placeholders})", values).rowcount == 1

    def save_candidate(self, value: TokenCandidate) -> bool:
        return self._save("candidates", ("fingerprint", "candidate_id", "payload_json", "received_at", "source"), (value.fingerprint, value.candidate_id, json.dumps(self._payload(value), sort_keys=True), _iso(value.received_at), value.source))

    def save_pool(self, value: PoolRecord) -> bool:
        return self._save("pools", ("fingerprint", "pool_id", "payload_json", "observed_at", "received_at", "source"), (value.fingerprint, value.pool_id, json.dumps(self._payload(value), sort_keys=True), _iso(value.observed_at), _iso(value.received_at), value.source))

    def save_risk(self, value: TokenRiskRecord) -> bool:
        return self._save("risks", ("fingerprint", "risk_id", "payload_json", "observed_at", "received_at", "source"), (value.fingerprint, value.risk_id, json.dumps(self._payload(value), sort_keys=True), _iso(value.observed_at), _iso(value.received_at), value.source))

    def save_health(self, value: SourceHealth) -> None:
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO source_health VALUES (?,?,?)", (value.source, json.dumps(self._payload(value), sort_keys=True), _iso(value.checked_at)))

    def _read(self, table: str, as_of: datetime, converter):
        with self._connect() as db:
            rows = db.execute(f"SELECT payload_json FROM {table} WHERE received_at <= ? ORDER BY received_at", (_iso(as_of),))
            return tuple(converter(json.loads(row[0])) for row in rows)

    def candidates_as_of(self, as_of: datetime):
        from .serialization import candidate_from_payload
        return self._read("candidates", as_of, candidate_from_payload)

    def pools_as_of(self, as_of: datetime):
        from .serialization import pool_from_payload
        return self._read("pools", as_of, pool_from_payload)

    def risks_as_of(self, as_of: datetime):
        from .serialization import risk_from_payload
        return self._read("risks", as_of, risk_from_payload)

    def health(self):
        from .serialization import health_from_payload
        with self._connect() as db:
            return tuple(health_from_payload(json.loads(row[0])) for row in db.execute("SELECT payload_json FROM source_health ORDER BY source"))
