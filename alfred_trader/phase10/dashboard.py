"""Read-only dashboard data adapter, independent of Streamlit callbacks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import sqlite3

from alfred_trader.phase9.contracts import ShadowPosition
from alfred_trader.phase9.store import ShadowStore
from .performance import PerformanceEngine
from .position_contracts import PositionOutcome, _utc
from .position_store import PositionOutcomeStore


@dataclass(frozen=True)
class ResearchView:
    outcomes: tuple[PositionOutcome, ...]
    open_positions: tuple[ShadowPosition, ...]
    performance: dict | None
    health: dict
    source_status: dict[str, str]
    errors: tuple[str, ...]
    last_update: datetime | None
    opening_traces: dict[str, dict | None]
    equity_ledger: tuple[dict, ...] = ()


def load_research_view(database: str | Path, phase9_database: str | Path) -> ResearchView:
    """Explicit paths; missing data never creates a store or substitutes demo data."""
    outcomes: tuple[PositionOutcome, ...] = ()
    opened: tuple[ShadowPosition, ...] = ()
    performance = None
    health: dict = {}
    statuses = {"V2 evidence": "UNAVAILABLE", "Phase 9 shadow": "UNAVAILABLE"}
    errors: list[str] = []
    times: list[datetime] = []
    traces: dict[str, dict | None] = {}
    ledger: tuple[dict, ...] = ()
    if str(database) and Path(database).is_file():
        try:
            store = PositionOutcomeStore(database, read_only=True)
            outcomes = tuple(sorted(store.position_outcomes(limit=-1), key=lambda row: (row.close_time, row.position_id), reverse=True))
            statuses["V2 evidence"] = "AVAILABLE" if outcomes else "EMPTY"
            times.extend(row.close_time for row in outcomes)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
            errors.append(f"V2 evidence unavailable: {exc}")
    if str(phase9_database) and Path(phase9_database).is_file():
        try:
            source = ShadowStore(phase9_database, read_only=True)
            positions = source.positions()
            opened = tuple(sorted((row for row in positions if row.state.is_open), key=lambda row: (row.track.value, row.position_id)))
            health = source.runtime_health()
            statuses["Phase 9 shadow"] = "AVAILABLE"
            times.extend(row.state.last_evaluation_time for row in positions)
            for outcome in outcomes:
                if outcome.opening_trace_id:
                    traces[outcome.opening_trace_id] = source.get_trace(outcome.opening_trace_id)
            ledger = source.equity()
            times.extend(_utc(datetime.fromisoformat(row["as_of"]), "ledger as_of") for row in ledger)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
            errors.append(f"Phase 9 shadow unavailable: {exc}")
            statuses["Phase 9 shadow"] = "UNAVAILABLE"
            opened = ()
    if statuses["V2 evidence"] != "UNAVAILABLE" and statuses["Phase 9 shadow"] == "AVAILABLE":
        try:
            performance = PerformanceEngine(database, phase9_database).report()
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
            errors.append(f"Performance unavailable: {exc}")
    return ResearchView(outcomes, opened, performance, health, statuses, tuple(errors),
                        max(times) if times else None, traces, ledger)


def display_value(value: object, *, percent: bool = False) -> str:
    """Display unknown as unknown, distinct from a proven numeric zero."""
    if value is None:
        return "Unavailable"
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (int, float)):
        return f"{value:.2%}" if percent else f"{value:,.2f}"
    return str(value)


def trade_rows(outcomes: tuple[PositionOutcome, ...]) -> list[dict[str, str]]:
    return [{key: display_value(value) for key, value in {
        "Track": row.track.value, "Symbol": row.symbol, "Direction": row.direction,
        "Entry time": row.entry_time, "Exit time": row.close_time,
        "Entry price": row.entry_price, "Final exit price": row.final_exit_price,
        "Net PnL": row.net_pnl, "R": row.r_multiple, "MFE": row.mfe, "MAE": row.mae,
        "Exit reason": row.exit_reason, "Duration (seconds)": row.duration_seconds,
        "Quality": row.quality.value,
    }.items()} for row in outcomes]
