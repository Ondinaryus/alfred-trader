"""Separate append-only shadow decision and position persistence."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Mapping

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
            columns = {row[1] for row in db.execute("PRAGMA table_info(shadow_equity)")}
            for name, kind in {
                "starting_capital": "REAL", "cash_balance": "REAL", "unrealized_pnl": "REAL",
                "gross_exposure": "REAL", "net_exposure": "REAL", "margin_used": "REAL",
                "available_balance": "REAL", "total_fees": "REAL", "total_estimated_slippage": "REAL",
                "peak_equity": "REAL", "open_position_count": "INTEGER", "fingerprint": "TEXT",
            }.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE shadow_equity ADD COLUMN {name} {kind}")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS position_evaluations (
              evaluation_id TEXT PRIMARY KEY, position_id TEXT NOT NULL, track TEXT NOT NULL,
              evaluated_at TEXT NOT NULL, trace_id TEXT NOT NULL, payload_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS phase9_runtime_health (
              track TEXT PRIMARY KEY, as_of TEXT NOT NULL, payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS positions_track_symbol_idx ON shadow_positions(track,symbol);
            CREATE INDEX IF NOT EXISTS evaluations_position_time_idx ON position_evaluations(position_id,evaluated_at);
            """)

    def _connect(self, *, write: bool = False) -> sqlite3.Connection:
        if write and self.read_only:
            raise PermissionError("Shadow store is read-only.")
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

    def save_trace(self, trace: DecisionTrace, *, db: sqlite3.Connection | None = None) -> bool:
        if db is None:
            with self.transaction() as connection:
                return self.save_trace(trace, db=connection)
        payload = json.dumps(_jsonable(asdict(trace)), sort_keys=True)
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
        with self._connect() as db:
            return tuple(json.loads(row[0]) for row in db.execute(query, params).fetchall())

    def trace_count(self) -> int:
        with self._connect() as db:
            return int(db.execute("SELECT COUNT(*) FROM decision_traces").fetchone()[0])

    def save_position(self, position: ShadowPosition, *, db: sqlite3.Connection | None = None) -> bool:
        if db is None:
            with self.transaction() as connection:
                return self.save_position(position, db=connection)
        payload = json.dumps(_jsonable(asdict(position)), sort_keys=True)
        state_payload = json.dumps(_jsonable(asdict(position.state)), sort_keys=True)
        existing = db.execute("SELECT updated_at,track FROM shadow_positions WHERE position_id=?",
                              (position.position_id,)).fetchone()
        if existing and (existing[1] != position.track.value or existing[0] > position.state.last_evaluation_time.isoformat()):
            raise ValueError("Cannot change a position's track or overwrite newer position state.")
        db.execute("""INSERT INTO shadow_positions
                (position_id,track,symbol,state_json,payload_json,updated_at)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(position_id) DO UPDATE SET track=excluded.track,
                symbol=excluded.symbol,state_json=excluded.state_json,
                payload_json=excluded.payload_json,updated_at=excluded.updated_at""",
                (position.position_id, position.track.value, position.state.symbol,
                  state_payload, payload, position.state.last_evaluation_time.isoformat()))
        return True

    def positions(self, *, track: ShadowTrack | None = None,
                  db: sqlite3.Connection | None = None) -> tuple[ShadowPosition, ...]:
        query = "SELECT payload_json FROM shadow_positions"
        params: list[object] = []
        if track is not None:
            query += " WHERE track=?"; params.append(track.value)
        if db is None:
            with self._connect() as connection:
                return self.positions(track=track, db=connection)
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
                opening_trace_id=data.get("opening_trace_id"),
                position_notional=data.get("position_notional"), dollar_risk=data.get("dollar_risk"),
                entry_fee=data.get("entry_fee"), exit_fees=data.get("exit_fees"),
                estimated_slippage=data.get("estimated_slippage"), estimated_spread=data.get("estimated_spread"),
                close_time=datetime.fromisoformat(data["close_time"]) if data.get("close_time") else None,
                close_reason=data.get("close_reason"), last_exit_evaluation=data.get("last_exit_evaluation"),
                pending_exit=data.get("pending_exit"),
                last_market_observed_at=(datetime.fromisoformat(data["last_market_observed_at"])
                                         if data.get("last_market_observed_at") else None),
            ))
        return tuple(result)

    def latest_equity(self, track: ShadowTrack, *, db: sqlite3.Connection | None = None) -> dict | None:
        if db is None:
            with self._connect() as connection:
                return self.latest_equity(track, db=connection)
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM shadow_equity WHERE track=? ORDER BY as_of DESC LIMIT 1", (track.value,)).fetchone()
        return dict(row) if row else None

    def save_ledger(self, payload: Mapping[str, object], *, db: sqlite3.Connection) -> None:
        columns = tuple(payload)
        db.execute(f"INSERT INTO shadow_equity ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                   tuple(payload.values()))

    def save_evaluation(self, payload: Mapping[str, object], *, db: sqlite3.Connection) -> None:
        raw = json.dumps(_jsonable(dict(payload)), sort_keys=True)
        db.execute("INSERT INTO position_evaluations VALUES (?,?,?,?,?,?)",
                   (payload["evaluation_id"], payload["position_id"], payload["track"],
                    payload["evaluated_at"], payload["trace_id"], raw))

    def save_health(self, track: ShadowTrack, as_of: datetime, payload: Mapping[str, object],
                    *, db: sqlite3.Connection) -> None:
        db.execute("""INSERT INTO phase9_runtime_health VALUES (?,?,?)
                     ON CONFLICT(track) DO UPDATE SET as_of=excluded.as_of,payload_json=excluded.payload_json""",
                   (track.value, as_of.isoformat(), json.dumps(_jsonable(dict(payload)), sort_keys=True)))

    def runtime_health(self) -> dict[str, dict]:
        with self._connect() as db:
            try:
                return {track: json.loads(payload) for track, payload in
                        db.execute("SELECT track,payload_json FROM phase9_runtime_health")}
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc):
                    return {}
                raise

    def save_equity(self, *, track: ShadowTrack, as_of: datetime, equity: float,
                     realized_pnl: float, drawdown: float) -> bool:
        with self._connect(write=True) as db:
            return db.execute("""INSERT OR IGNORE INTO shadow_equity
                (track, as_of, equity, realized_pnl, drawdown) VALUES (?,?,?,?,?)""",
                               (track.value, as_of.isoformat(), equity, realized_pnl, drawdown)).rowcount == 1

    def equity(self, *, track: ShadowTrack | None = None) -> tuple[dict, ...]:
        query = "SELECT * FROM shadow_equity"
        params: tuple[object, ...] = ()
        if track is not None:
            query += " WHERE track=?"; params = (track.value,)
        query += " ORDER BY as_of"
        with self._connect() as db:
            names = [item[0] for item in db.execute(query, params).description]
            return tuple(dict(zip(names, row)) for row in db.execute(query, params))

    def evaluations_for_position(self, position_id: str) -> tuple[dict, ...]:
        """Retrieve all evaluations for a position, ordered by evaluated_at."""
        query = """SELECT payload_json FROM position_evaluations
                   WHERE position_id=? ORDER BY evaluated_at"""
        with self._connect() as db:
            rows = db.execute(query, (position_id,)).fetchall()
        return tuple(json.loads(row[0]) for row in rows)

    def get_trace(self, trace_id: str) -> dict | None:
        """Retrieve a single decision trace by trace_id."""
        with self._connect() as db:
            row = db.execute(
                "SELECT payload_json FROM decision_traces WHERE trace_id=?",
                (trace_id,)
            ).fetchone()
            return json.loads(row[0]) if row else None
