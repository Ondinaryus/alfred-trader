"""Presentation-only series from existing research values; no metric policies."""

from __future__ import annotations

from datetime import datetime

from .dashboard import ResearchView
from .position_contracts import OutcomeQuality


def chart_series(view: ResearchView, track: str) -> dict[str, list[dict]]:
    """Do not synthesize time-zero balances or bridge missing R evidence."""
    series: dict[str, list[dict]] = {name: [] for name in (
        "equity", "drawdown", "complete_pnl", "complete_r", "symbol", "regime"
    )}
    for row in sorted(view.equity_ledger, key=lambda item: item["as_of"]):
        if row["track"] == track:
            at = datetime.fromisoformat(row["as_of"])
            series["equity"].append({"time": at, "value": row.get("equity")})
            series["drawdown"].append({"time": at, "value": row.get("drawdown")})
    pnl = 0.0
    running_r: float | None = 0.0
    outcomes = sorted(view.outcomes, key=lambda row: (row.close_time, row.position_id))
    for row in outcomes:
        if row.track.value != track or row.quality is not OutcomeQuality.COMPLETE:
            continue
        pnl += row.net_pnl
        running_r = running_r + row.r_multiple if running_r is not None and row.r_multiple is not None else None
        series["complete_pnl"].append({"time": row.close_time, "value": pnl, "position_id": row.position_id})
        series["complete_r"].append({"time": row.close_time, "value": running_r, "position_id": row.position_id})
    if view.performance:
        aggregates = view.performance["tracks"][track]
        for name, field in (("symbol", "symbol_breakdown"), ("regime", "entry_regime_breakdown")):
            series[name] = [{"category": label, "value": metrics["net_pnl"]}
                            for label, metrics in aggregates[field].items()]
    return series
