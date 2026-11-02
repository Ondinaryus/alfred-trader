"""Read-only Phase 9 performance and operational health JSON audit."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from .contracts import ShadowTrack
from .store import ShadowStore


def _breakdown(positions, key) -> dict[str, dict[str, float | int]]:
    result = defaultdict(lambda: {"closed": 0, "net_pnl": 0.0})
    for position in positions:
        row = result[key(position)]
        row["closed"] += 1
        row["net_pnl"] += position.state.realized_pnl
    return dict(sorted(result.items()))


def performance(store: ShadowStore) -> dict:
    """Describe each track without writing, migrating, or inventing missing costs."""
    positions = store.positions()
    ledger = store.equity()
    health = store.runtime_health()
    result = {}
    for track in ShadowTrack:
        rows = [p for p in positions if p.track is track]
        closed = [p for p in rows if not p.state.is_open]
        opened = [p for p in rows if p.state.is_open]
        wins = [p for p in closed if p.state.realized_pnl > 0]
        losses = [p for p in closed if p.state.realized_pnl < 0]
        net = sum(p.state.realized_pnl for p in closed)
        track_ledger = [item for item in ledger if item["track"] == track.value]
        latest = track_ledger[-1] if track_ledger else None
        complete_fees = all(p.entry_fee is not None and p.exit_fees is not None for p in rows)
        complete_slippage = all(p.estimated_slippage is not None for p in rows)
        fees = sum(p.entry_fee + p.exit_fees for p in rows) if complete_fees else None
        slippage = sum(p.estimated_slippage for p in rows) if complete_slippage else None
        risks = [(p.state.realized_pnl / (p.dollar_risk or p.state.initial_dollar_risk))
                 for p in closed if (p.dollar_risk or p.state.initial_dollar_risk) > 0]
        result[track.value] = {
            "closed_positions": len(closed), "open_positions": len(opened),
            "wins": len(wins), "losses": len(losses),
            "win_rate": len(wins) / len(closed) if closed else None,
            "gross_pnl": sum(p.state.realized_pnl + p.entry_fee + p.exit_fees for p in closed)
                if all(p.entry_fee is not None and p.exit_fees is not None for p in closed) and closed else None,
            "fees": fees if rows else None, "slippage": slippage if rows else None,
            "net_pnl": net if closed else None,
            "average_trade_pnl": net / len(closed) if closed else None,
            "average_r": sum(risks) / len(risks) if len(risks) == len(closed) and closed else None,
            "expectancy": net / len(closed) if closed else None,
            "profit_factor": sum(p.state.realized_pnl for p in wins) /
                abs(sum(p.state.realized_pnl for p in losses)) if losses else None,
            "max_drawdown": max(item["drawdown"] for item in track_ledger) if track_ledger else None,
            "current_equity": latest["equity"] if latest else None,
            "peak_equity": latest.get("peak_equity") if latest else None,
            "symbol_breakdown": _breakdown(closed, lambda p: p.state.symbol),
            "direction_breakdown": _breakdown(closed, lambda p: p.state.direction.value),
            "exit_reason_breakdown": _breakdown(closed, lambda p: p.close_reason or "UNKNOWN_LEGACY"),
            "health": health.get(track.value, {
                "entry_brain": {"status": "UNKNOWN"}, "exit_brain": {"status": "UNAVAILABLE"},
                "risk_engine": {"status": "UNKNOWN"}, "accounting": "UNAVAILABLE",
                "persistence": "UNKNOWN", "last_decision_at": None,
                "last_position_evaluation_at": None, "last_equity_snapshot_at": None,
            }),
        }
    return {"database": str(store.path), "tracks": result,
            "note": "Shadow research only. Gross PnL uses adverse executable fills; slippage is attribution, not subtracted twice."
                    " Missing legacy costs and insufficient trade samples are null/UNKNOWN."}


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Phase 9 shadow accounting audit.")
    parser.add_argument("--database", type=Path, default=Path("data/phase9_shadow.sqlite3"))
    args = parser.parse_args()
    print(json.dumps(performance(ShadowStore(args.database, read_only=True)), sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
