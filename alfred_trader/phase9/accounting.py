"""Deterministic per-track, mark-to-market shadow accounting (no exchange balances)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Iterable

from .contracts import ShadowPosition, ShadowTrack


def cycle_fingerprint(contexts: Iterable[tuple[str, str]], *, starting_capital: float,
                      costs: object, exit_version: str, kill_switch_active: bool = False) -> str:
    payload = (tuple(contexts), starting_capital, vars(costs), exit_version, kill_switch_active)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def equity_snapshot(track: ShadowTrack, as_of: datetime, positions: Iterable[ShadowPosition],
                    *, starting_capital: float, previous_peak: float, fingerprint: str) -> dict[str, object]:
    rows = tuple(position for position in positions if position.track is track)
    realized = sum(position.state.realized_pnl for position in rows)
    open_rows = tuple(position for position in rows if position.state.is_open)
    unrealized = sum(position.state.unrealized_pnl for position in open_rows)
    cash = starting_capital + realized
    equity = cash + unrealized
    gross = sum(position.state.remaining_position_size * position.state.current_price for position in open_rows)
    net = sum(position.state.remaining_position_size * position.state.current_price *
              (1 if position.state.direction.value == "LONG" else -1) for position in open_rows)
    margin = sum(position.state.remaining_position_size * position.state.current_price /
                 position.state.approved_leverage for position in open_rows)
    peak = max(starting_capital, previous_peak, equity)
    fees_known = all(position.entry_fee is not None and position.exit_fees is not None for position in rows)
    slippage_known = all(position.estimated_slippage is not None for position in rows)
    return {
        "track": track.value, "as_of": as_of.isoformat(), "equity": equity,
        "realized_pnl": realized, "drawdown": (peak - equity) / peak,
        "starting_capital": starting_capital, "cash_balance": cash,
        "unrealized_pnl": unrealized, "gross_exposure": gross,
        "net_exposure": net, "margin_used": margin,
        "available_balance": cash - margin,
        "total_fees": sum((position.entry_fee or 0) + (position.exit_fees or 0) for position in rows) if fees_known else None,
        "total_estimated_slippage": sum(position.estimated_slippage or 0 for position in rows) if slippage_known else None,
        "peak_equity": peak, "open_position_count": len(open_rows), "fingerprint": fingerprint,
    }
