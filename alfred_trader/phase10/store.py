"""Separate append-only evidence storage; Phase 9 traces are never rewritten."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .contracts import EvidenceWindow, OutcomeRecord, RunnerHealth


def _jsonable(value):
    if isinstance(value, datetime): return value.astimezone(timezone.utc).isoformat()
    if hasattr(value, "value"): return value.value
    if isinstance(value, dict): return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)): return [_jsonable(v) for v in value]
    return value


class EvidenceStore:
    def __init__(self, path: str | Path = "data/phase10_shadow_evidence.sqlite3") -> None:
        self.path = Path(path); self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS outcomes (outcome_id TEXT PRIMARY KEY, trace_id TEXT UNIQUE NOT NULL,
              track TEXT NOT NULL, decision_time TEXT NOT NULL, payload_json TEXT NOT NULL, fingerprint TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS evidence_windows (window_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL, fingerprint TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS runner_health (runner_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS outcomes_track_time ON outcomes(track, decision_time);
            """)

    def save_outcome(self, value: OutcomeRecord) -> bool:
        payload = json.dumps(_jsonable(asdict(value)), sort_keys=True)
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT fingerprint,payload_json FROM outcomes WHERE outcome_id=?", (value.outcome_id,)).fetchone()
            if row:
                if row[0] != value.fingerprint or row[1] != payload:
                    raise ValueError("Historical outcome is immutable and conflicts with existing evidence.")
                return False
            if db.execute("SELECT 1 FROM outcomes WHERE trace_id=?", (value.trace_id,)).fetchone():
                return False
            db.execute("INSERT INTO outcomes VALUES (?,?,?,?,?,?)", (value.outcome_id, value.trace_id, value.track.value, value.decision_time.isoformat(), payload, value.fingerprint))
        return True

    def outcomes(self, *, track=None) -> tuple[OutcomeRecord, ...]:
        query, params = "SELECT payload_json FROM outcomes", []
        if track is not None: query += " WHERE track=?"; params.append(getattr(track, "value", track))
        query += " ORDER BY decision_time, outcome_id"
        with sqlite3.connect(self.path) as db: rows = db.execute(query, params).fetchall()
        result = []
        for (raw,) in rows:
            data = json.loads(raw); data["track"] = data["track"]; data["status"] = data["status"]
            data["decision_time"] = datetime.fromisoformat(data["decision_time"]); data["observed_until"] = datetime.fromisoformat(data["observed_until"])
            result.append(OutcomeRecord(**data))
        return tuple(result)

    def outcome_count(self) -> int:
        with sqlite3.connect(self.path) as db: return int(db.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0])

    def save_window(self, value: EvidenceWindow) -> bool:
        payload = json.dumps(_jsonable(asdict(value)), sort_keys=True)
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT fingerprint,payload_json FROM evidence_windows WHERE window_id=?", (value.window_id,)).fetchone()
            if row:
                if row[0] != value.fingerprint or row[1] != payload: raise ValueError("Evidence window is frozen and immutable.")
                return False
            db.execute("INSERT INTO evidence_windows VALUES (?,?,?)", (value.window_id, payload, value.fingerprint))
        return True

    def windows(self) -> tuple[EvidenceWindow, ...]:
        with sqlite3.connect(self.path) as db: rows = db.execute("SELECT payload_json FROM evidence_windows ORDER BY window_id").fetchall()
        result = []
        for (raw,) in rows:
            data = json.loads(raw); data["start"] = datetime.fromisoformat(data["start"]); data["end"] = datetime.fromisoformat(data["end"])
            result.append(EvidenceWindow(**data))
        return tuple(result)

    def save_health(self, health: RunnerHealth) -> None:
        with sqlite3.connect(self.path) as db: db.execute("INSERT OR REPLACE INTO runner_health VALUES (?,?)", (health.runner_id, json.dumps(_jsonable(asdict(health)), sort_keys=True)))

    def health(self, runner_id: str = "phase10-shadow") -> RunnerHealth | None:
        with sqlite3.connect(self.path) as db: row = db.execute("SELECT payload_json FROM runner_health WHERE runner_id=?", (runner_id,)).fetchone()
        if not row: return None
        data = json.loads(row[0]); data["started_at"] = datetime.fromisoformat(data["started_at"]); data["last_heartbeat"] = datetime.fromisoformat(data["last_heartbeat"])
        return RunnerHealth(**data)
