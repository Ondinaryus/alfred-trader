"""Descriptive evidence metrics; these functions never make trading decisions."""
from __future__ import annotations
from dataclasses import dataclass
from collections import Counter
from typing import Iterable

from .contracts import OutcomeRecord

@dataclass(frozen=True)
class EvidenceMetrics:
    track: str
    decisions: int
    trades: int
    abstentions: int
    vetoes: int
    win_rate: float | None
    expected_r: float | None
    net_pnl: float
    max_drawdown: float
    turnover: float
    mfe: float | None
    mae: float | None
    profit_giveback: float | None
    by_symbol: dict[str, int]
    by_regime: dict[str, int]
    avoided_loss: int
    missed_opportunity: int
    note: str = "Descriptive evidence only; sample is not a significance or superiority claim."

def summarize_outcomes(outcomes: Iterable[OutcomeRecord]) -> tuple[EvidenceMetrics, ...]:
    result = []
    for track in ("BASELINE", "CHALLENGER"):
        rows = [row for row in outcomes if row.track.value == track]
        pnl = [row.net_pnl for row in rows if row.status.value == "CLOSED"]
        equity, peak, drawdown = 0.0, 0.0, 0.0
        for value in pnl:
            equity += value; peak = max(peak, equity); drawdown = min(drawdown, equity - peak)
        trades = [row for row in rows if row.action in {"LONG", "SHORT"}]
        wins = [row for row in trades if row.net_pnl > 0]
        result.append(EvidenceMetrics(
            track, len(rows), len(trades), sum(row.status.value == "COUNTERFACTUAL" for row in rows),
            sum("VETO" in row.exit_reason.upper() or "ABSTAIN" in row.action.upper() for row in rows),
            None if not trades else len(wins) / len(trades),
            None if not trades else sum(row.r_multiple for row in trades) / len(trades),
            sum(row.net_pnl for row in rows), drawdown, sum(abs(row.entry_price or 0.0) for row in trades),
            None if not rows else sum(row.mfe for row in rows) / len(rows),
            None if not rows else sum(row.mae for row in rows) / len(rows),
            None if not rows else sum(row.profit_giveback for row in rows) / len(rows),
            dict(Counter(row.symbol for row in rows)), dict(Counter(row.regime_at_entry for row in rows)),
            sum(row.status.value == "COUNTERFACTUAL" and row.net_pnl < 0 for row in rows),
            sum(row.status.value == "COUNTERFACTUAL" and row.net_pnl > 0 for row in rows),
        ))
    return tuple(result)
