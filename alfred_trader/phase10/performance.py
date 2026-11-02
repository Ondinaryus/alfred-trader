"""Read-only descriptive performance of COMPLETE V2 position outcomes."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sqlite3
import sys
from typing import Callable, Sequence

from alfred_trader.phase9.contracts import ShadowTrack
from alfred_trader.phase9.store import ShadowStore
from .position_contracts import OutcomeQuality, PositionOutcome
from .position_store import PositionOutcomeStore


def _total(rows: Sequence[PositionOutcome], field: str) -> float | None:
    """Unknown inputs stay unknown; never aggregate a cherry-picked subset."""
    values = [getattr(row, field) for row in rows]
    if not values or any(value is None for value in values):
        return None
    if any(not math.isfinite(value) for value in values):
        raise ValueError(f"Non-finite persisted metric: {field}")
    return math.fsum(values)


def _metrics(rows: Sequence[PositionOutcome]) -> dict:
    count = len(rows)
    net = _total(rows, "net_pnl")
    wins = sum(row.net_pnl > 0 for row in rows)
    losses = sum(row.net_pnl < 0 for row in rows)
    positive = math.fsum(row.net_pnl for row in rows if row.net_pnl > 0)
    negative = -math.fsum(row.net_pnl for row in rows if row.net_pnl < 0)
    total_r = _total(rows, "r_multiple")
    total_mfe = _total(rows, "mfe")
    total_mae = _total(rows, "mae")
    duration = _total(rows, "duration_seconds")
    def trade(row: PositionOutcome) -> dict:
        return {"position_id": row.position_id, "net_pnl": row.net_pnl}
    best = min(rows, key=lambda row: (-row.net_pnl, row.position_id)) if count else None
    worst = min(rows, key=lambda row: (row.net_pnl, row.position_id)) if count else None
    return {
        "closed_complete_trades": count,
        "wins": wins, "losses": losses, "breakeven": count - wins - losses,
        "win_rate": wins / count if count else None,
        "gross_pnl": _total(rows, "gross_pnl"),
        "fees": _total(rows, "total_fees"),
        "slippage_attribution": _total(rows, "estimated_slippage"),
        "net_pnl": net,
        "average_trade_pnl": net / count if net is not None else None,
        "average_r": total_r / count if total_r is not None else None,
        "expectancy_r": total_r / count if total_r is not None else None,
        "profit_factor": positive / negative if negative > 0 else None,
        "profit_factor_status": "DEFINED" if negative > 0 else ("NO_LOSSES" if count else "NO_TRADES"),
        "best_trade": trade(best) if best else None,
        "worst_trade": trade(worst) if worst else None,
        "average_duration_seconds": duration / count if duration is not None else None,
        "average_mfe": total_mfe / count if total_mfe is not None else None,
        "average_mae": total_mae / count if total_mae is not None else None,
        "mfe_capture": net / total_mfe if net is not None and total_mfe is not None and total_mfe > 0 else None,
    }


def _breakdown(rows: Sequence[PositionOutcome], key: Callable[[PositionOutcome], str]) -> dict:
    groups: dict[str, list[PositionOutcome]] = {}
    for row in rows:
        groups.setdefault(key(row), []).append(row)
    return {name: _metrics(group) for name, group in sorted(groups.items())}


class PerformanceEngine:
    """Explicit-path, read-only stores; never sync, migrate, train, or trade."""

    def __init__(self, database: str | Path, phase9_database: str | Path) -> None:
        self.outcomes = PositionOutcomeStore(database, read_only=True)
        self.phase9 = ShadowStore(phase9_database, read_only=True)

    def report(self) -> dict:
        """Return deterministic, track-isolated descriptive evidence."""
        # SQLite's negative LIMIT means all rows, not the store's default 100.
        outcomes = sorted(self.outcomes.position_outcomes(limit=-1),
                          key=lambda row: (row.close_time, row.position_id))
        ledger = self.phase9.equity()
        tracks = {}
        for track in ShadowTrack:
            track_rows = [row for row in outcomes if row.track is track]
            complete = [row for row in track_rows if row.quality is OutcomeQuality.COMPLETE]
            equity = [row for row in ledger if row["track"] == track.value]
            drawdowns = [row["drawdown"] for row in equity]
            if any(value is None or not math.isfinite(value) or value < 0 for value in drawdowns):
                raise ValueError("Invalid persisted equity-ledger drawdown")
            tracks[track.value] = {
                "quality_counts": {quality.value: sum(row.quality is quality for row in track_rows)
                                   for quality in OutcomeQuality},
                "headline": _metrics(complete),
                "direction_breakdown": _breakdown(complete, lambda row: row.direction),
                "symbol_breakdown": _breakdown(complete, lambda row: row.symbol),
                "entry_regime_breakdown": _breakdown(complete, lambda row: row.regime_at_entry or "UNAVAILABLE"),
                "exit_reason_status": (
                    "NO_TRADES" if not complete else
                    "AVAILABLE" if all(row.exit_reason for row in complete) else
                    "PARTIALLY_AVAILABLE" if any(row.exit_reason for row in complete) else "UNAVAILABLE"
                ),
                "exit_reason_breakdown": _breakdown(complete, lambda row: row.exit_reason or "UNAVAILABLE"),
                "drawdown": {
                    "source": "phase9.shadow_equity", "ledger_rows": len(equity),
                    "max_drawdown": max(drawdowns) if drawdowns else None,
                    "scope": "ALL_TRACK_EQUITY_NOT_COMPLETE_ONLY",
                },
            }
        baseline, challenger = (tracks[track.value]["headline"] for track in ShadowTrack)
        comparable = baseline["closed_complete_trades"] > 0 and challenger["closed_complete_trades"] > 0
        return {
            "schema_version": "phase10-v2-performance-v1",
            "tracks": tracks,
            "comparison": {
                "meaning": "DESCRIPTIVE_ONLY_NO_WINNER_OR_PROMOTION",
                "baseline_complete_trades": baseline["closed_complete_trades"],
                "challenger_complete_trades": challenger["closed_complete_trades"],
                "challenger_minus_baseline_net_pnl": challenger["net_pnl"] - baseline["net_pnl"] if comparable else None,
                "challenger_minus_baseline_expectancy_r": (
                    challenger["expectancy_r"] - baseline["expectancy_r"]
                    if comparable and challenger["expectancy_r"] is not None and baseline["expectancy_r"] is not None else None
                ),
            },
            "notes": [
                "Headline and breakdown metrics use COMPLETE outcomes only; quality counts include all outcomes.",
                "Slippage is attribution already in fills, not an additional deduction from persisted net PnL.",
                "Equity-ledger drawdown includes all track activity and is not inferred from closed trades.",
                "Empty or unknown metrics are null; profit factor without losses is null, not infinity.",
            ],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only COMPLETE V2 paper performance; no promotion decisions.")
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--phase9-database", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = PerformanceEngine(args.database, args.phase9_database).report()
        print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(json.dumps({"error": str(exc), "status": "UNAVAILABLE"}, sort_keys=True), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
