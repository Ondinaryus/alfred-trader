"""Descriptive, leakage-safe evaluation helpers for later regime research."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from statistics import fmean
from typing import Iterable


@dataclass(frozen=True)
class RegimeOutcome:
    regime: str
    observed_at: object
    return_r: float | None
    drawdown_r: float | None = None
    mfe_r: float | None = None
    mae_r: float | None = None
    model: str = "unknown"


@dataclass(frozen=True)
class RegimePerformance:
    regime: str
    model: str
    count: int
    win_rate: float | None
    expected_r: float | None
    average_drawdown_r: float | None
    average_mfe_r: float | None
    average_mae_r: float | None
    note: str = "Descriptive grouping only; no model tuning or promotion."


def evaluate_by_regime(rows: Iterable[RegimeOutcome]) -> tuple[RegimePerformance, ...]:
    groups: dict[tuple[str, str], list[RegimeOutcome]] = {}
    for row in rows:
        if row.return_r is None or not isfinite(row.return_r):
            continue
        groups.setdefault((row.regime, row.model), []).append(row)
    result: list[RegimePerformance] = []
    for (regime, model), values in sorted(groups.items()):
        mean = lambda field: (fmean(cleaned) if (cleaned := [getattr(item, field) for item in values if getattr(item, field) is not None]) else None)
        result.append(RegimePerformance(
            regime=regime, model=model, count=len(values),
            win_rate=sum(item.return_r > 0 for item in values) / len(values),
            expected_r=fmean(item.return_r for item in values),
            average_drawdown_r=mean("drawdown_r"), average_mfe_r=mean("mfe_r"), average_mae_r=mean("mae_r"),
        ))
    return tuple(result)
