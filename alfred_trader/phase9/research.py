"""Descriptive baseline/challenger comparison metrics for shadow evidence."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Iterable, Mapping

from .contracts import ShadowTrack


@dataclass(frozen=True)
class TrackMetrics:
    track: ShadowTrack
    decisions: int
    trades: int
    abstentions: int
    contextual_vetoes: int
    risk_vetoes: int
    win_rate: float | None
    expected_r: float | None
    pnl_after_costs: float
    max_drawdown: float | None
    mfe: float | None
    mae: float | None
    profit_giveback: float | None
    turnover: float
    regime_counts: Mapping[str, int]
    disagreement_rate: float | None
    note: str = "Descriptive shadow sample; no statistical significance claim."


def compare_traces(traces: Iterable[Mapping[str, object]]) -> tuple[TrackMetrics, ...]:
    rows = tuple(traces)
    result: list[TrackMetrics] = []
    for track in ShadowTrack:
        values = [row for row in rows if row.get("track") == track.value]
        finals = [str(row.get("final_shadow_action", "WAIT")) for row in values]
        regimes = Counter(str(row.get("regime", "UNKNOWN")) for row in values)
        result.append(TrackMetrics(
            track=track, decisions=len(values),
            trades=sum(action in {"LONG", "SHORT"} for action in finals),
            abstentions=sum(action == "ABSTAIN" for action in (str(row.get("contextual_decision", "")) for row in values)),
            contextual_vetoes=sum(str(row.get("contextual_decision")) == "CONTEXT_VETO" for row in values),
            risk_vetoes=sum(not bool((row.get("risk_decision") or {}).get("approved", True)) for row in values),
            win_rate=None, expected_r=None, pnl_after_costs=0.0,
            max_drawdown=None, mfe=None, mae=None, profit_giveback=None,
            turnover=0.0, regime_counts=dict(regimes), disagreement_rate=None,
        ))
    return tuple(result)
