"""Separate append-only shadow decision and position persistence."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from alfred_trader.domain import Action
from alfred_trader.position import PositionAction, PositionState

from .contracts import DecisionTrace, ShadowPosition, ShadowTrack


def _jsonable(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if hasattr(value, "value"):
        return value.value
    if hasattr(value, "isoformat") and not isinstance(value, (str, bytes)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    return value


class ShadowStore:
    """SQLite store with immutable traces and idempotent state writes."""

    def __init__(self, path: str | Path = "data/phase9_shadow.sqlite3") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS decision_traces (
              trace_id TEXT PRIMARY KEY, timestamp TEXT NOT NULL, symbol TEXT NOT NULL,
              track TEXT NOT NULL, fingerprint TEXT NOT NULL, payload_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS shadow_positions (
              position_id TEXT PRIMARY KEY, track TEXT NOT NULL, symbol TEXT NOT NULL,
              state_json TEXT NOT NULL, payload_json TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS shadow_equity (
              track TEXT NOT NULL, as_of TEXT NOT NULL, equity REAL NOT NULL,
              realized_pnl REAL NOT NULL, drawdown REAL NOT NULL,
              PRIMARY KEY(track, as_of)
            );
            CREATE INDEX IF NOT EXISTS traces_time_idx ON decision_traces(timestamp);
            """)

    def save_trace(self, trace: DecisionTrace) -> bool:
        payload = json.dumps(_jsonable(asdict(trace)), sort_keys=True)
        with sqlite3.connect(self.path) as db:
            existing = db.execute(
                "SELECT fingerprint,payload_json FROM decision_traces WHERE trace_id=?",
                (trace.trace_id,),
            ).fetchone()
            if existing is not None:
                if existing[0] != trace.fingerprint or existing[1] != payload:
                    raise ValueError("DecisionTrace identity already has different immutable content.")
                return False
            db.execute("INSERT INTO decision_traces VALUES (?,?,?,?,?,?)", (
                trace.trace_id, trace.timestamp.isoformat(), trace.symbol,
                trace.track.value, trace.fingerprint, payload,
            ))
        return True

    def traces(self, *, limit: int = 100, track: ShadowTrack | None = None) -> tuple[dict, ...]:
        query = "SELECT payload_json FROM decision_traces"
        params: list[object] = []
        if track is not None:
            query += " WHERE track=?"
            params.append(track.value)
        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        with sqlite3.connect(self.path) as db:
            return tuple(json.loads(row[0]) for row in db.execute(query, params).fetchall())

    def trace_count(self) -> int:
        with sqlite3.connect(self.path) as db:
            return int(db.execute("SELECT COUNT(*) FROM decision_traces").fetchone()[0])

    def save_position(self, position: ShadowPosition) -> bool:
        payload = json.dumps(_jsonable(asdict(position)), sort_keys=True)
        state_payload = json.dumps(_jsonable(asdict(position.state)), sort_keys=True)
        with sqlite3.connect(self.path) as db:
            db.execute("""INSERT INTO shadow_positions
                (position_id,track,symbol,state_json,payload_json,updated_at)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(position_id) DO UPDATE SET track=excluded.track,
                symbol=excluded.symbol,state_json=excluded.state_json,
                payload_json=excluded.payload_json,updated_at=excluded.updated_at""",
                (position.position_id, position.track.value, position.state.symbol,
                 state_payload, payload, position.state.last_evaluation_time.isoformat()))
        return True

    def positions(self, *, track: ShadowTrack | None = None) -> tuple[ShadowPosition, ...]:
        query = "SELECT payload_json FROM shadow_positions"
        params: list[object] = []
        if track is not None:
            query += " WHERE track=?"; params.append(track.value)
        with sqlite3.connect(self.path) as db:
            rows = db.execute(query, params).fetchall()
        result = []
        for row in rows:
            data = json.loads(row[0]); state_data = data["state"]
            state_data["direction"] = Action(state_data["direction"])
            state_data["last_position_action"] = PositionAction(state_data["last_position_action"])
            state_data["entry_time"] = datetime.fromisoformat(state_data["entry_time"])
            state_data["last_evaluation_time"] = datetime.fromisoformat(state_data["last_evaluation_time"])
            result.append(ShadowPosition(
                position_id=data["position_id"], track=ShadowTrack(data["track"]),
                state=PositionState(**state_data),
                entry_context_fingerprint=data["entry_context_fingerprint"],
                regime_at_entry=data["regime_at_entry"],
                regime_transitions=tuple(data.get("regime_transitions", ())),
            ))
        return tuple(result)

    def save_equity(self, *, track: ShadowTrack, as_of: datetime, equity: float,
                    realized_pnl: float, drawdown: float) -> bool:
        with sqlite3.connect(self.path) as db:
            return db.execute("INSERT OR IGNORE INTO shadow_equity VALUES (?,?,?,?,?)",
                              (track.value, as_of.isoformat(), equity, realized_pnl, drawdown)).rowcount == 1

    def equity(self, *, track: ShadowTrack | None = None) -> tuple[dict, ...]:
        query = "SELECT track,as_of,equity,realized_pnl,drawdown FROM shadow_equity"
        params: tuple[object, ...] = ()
        if track is not None:
            query += " WHERE track=?"; params = (track.value,)
        query += " ORDER BY as_of"
        with sqlite3.connect(self.path) as db:
            return tuple({"track": r[0], "as_of": r[1], "equity": r[2], "realized_pnl": r[3], "drawdown": r[4]} for r in db.execute(query, params))
