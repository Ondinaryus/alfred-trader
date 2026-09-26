"""Portable trade-journal and integrity-report serialization.

Accounting convention: ``gross_pnl`` is calculated from actual execution
prices, so the diagnostic ``spread_cost`` and ``slippage_cost`` columns are not
subtracted again. ``net_pnl`` is gross PnL less fees and any modeled funding.
"""

from __future__ import annotations

import csv
import json
from dataclasses import asdict, fields
from datetime import datetime
from enum import Enum
from io import StringIO
from pathlib import Path
from typing import Any, Sequence

from .models import BacktestTrade, IntegrityReport


def _csv_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, tuple):
        return json.dumps(value, ensure_ascii=False)
    if value is None:
        return ""
    return value


def trades_to_csv(trades: Sequence[BacktestTrade]) -> str:
    """Return the complete simulated-trade journal as RFC-style CSV text."""

    field_names = [item.name for item in fields(BacktestTrade)]
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=field_names)
    writer.writeheader()
    for trade in trades:
        writer.writerow(
            {name: _csv_value(getattr(trade, name)) for name in field_names}
        )
    return output.getvalue()


def export_trades_csv(
    trades: Sequence[BacktestTrade], destination: str | Path
) -> Path:
    """Write a complete trade journal and return its resolved path."""

    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(trades_to_csv(trades), encoding="utf-8", newline="")
    return path.resolve()


def integrity_to_dict(report: IntegrityReport) -> dict[str, Any]:
    """Return a JSON-friendly integrity disclosure."""

    payload = asdict(report)
    payload["limitations"] = list(report.limitations)
    return payload


def integrity_to_text(report: IntegrityReport) -> str:
    """Render the integrity disclosure in a readable, stable text format."""

    limitations = "\n".join(f"- {item}" for item in report.limitations) or "- None disclosed."
    protection = "ON" if report.look_ahead_protection else "OFF"
    return (
        f"LOOK-AHEAD PROTECTION: {protection}\n\n"
        f"HISTORICAL DATA:\n{report.historical_data}\n\n"
        "TRADING COSTS:\n"
        f"Fees: {report.fees}\n"
        f"Spread: {report.spread}\n"
        f"Slippage: {report.slippage}\n"
        f"Latency: {report.latency}\n\n"
        f"FUNDING:\n{report.funding}\n\n"
        "MARKET / MARGIN:\n"
        f"Market type: {report.market_type}\n"
        f"Mark price: {report.mark_price}\n"
        f"Margin mode: {report.margin_mode}\n"
        f"Maintenance margin model: {report.maintenance_margin_model}\n\n"
        f"INTRABAR AMBIGUITY:\n{report.intrabar_ambiguity}\n\n"
        f"SURVIVORSHIP BIAS:\n{report.survivorship_bias}\n\n"
        f"POINT-IN-TIME NEWS:\n{report.point_in_time_news}\n\n"
        f"LIMITATIONS:\n{limitations}"
    )
