"""Immutable, point-in-time evidence contracts for Phase 10."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Mapping

from alfred_trader.phase9.contracts import ShadowTrack


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


class OutcomeStatus(str, Enum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"
    COUNTERFACTUAL = "COUNTERFACTUAL"


@dataclass(frozen=True)
class OutcomeRecord:
    outcome_id: str
    trace_id: str
    track: ShadowTrack
    symbol: str
    decision_time: datetime
    observed_until: datetime
    status: OutcomeStatus
    action: str
    entry_price: float | None
    exit_price: float | None
    net_pnl: float
    r_multiple: float
    mfe: float
    mae: float
    profit_giveback: float
    bars_held: int
    exit_reason: str
    regime_at_entry: str
    regime_transitions: tuple[str, ...]
    regime_at_exit: str
    source_fingerprint: str
    costs_json: Mapping[str, float] = field(default_factory=dict)
    quality_notes: tuple[str, ...] = ()
    fingerprint: str = ""

    def __post_init__(self) -> None:
        decision = _utc(self.decision_time, "decision_time")
        observed = _utc(self.observed_until, "observed_until")
        if observed < decision:
            raise ValueError("Outcome cannot be observed before its decision.")
        if not self.outcome_id.strip() or not self.trace_id.strip() or not self.symbol.strip():
            raise ValueError("Outcome identity fields cannot be empty.")
        if self.mfe < 0 or self.mae > 0 or self.bars_held < 0:
            raise ValueError("Invalid MFE, MAE, or bars held.")
        object.__setattr__(self, "decision_time", decision)
        object.__setattr__(self, "observed_until", observed)
        object.__setattr__(self, "track", ShadowTrack(self.track))
        object.__setattr__(self, "status", OutcomeStatus(self.status))
        object.__setattr__(self, "regime_transitions", tuple(self.regime_transitions))
        object.__setattr__(self, "quality_notes", tuple(self.quality_notes))
        if not self.fingerprint:
            payload = {"id": self.outcome_id, "trace": self.trace_id,
                       "until": observed.isoformat(), "status": self.status.value,
                       "pnl": self.net_pnl, "r": self.r_multiple,
                       "mfe": self.mfe, "mae": self.mae, "source": self.source_fingerprint}
            object.__setattr__(self, "fingerprint", hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest())


@dataclass(frozen=True)
class EvidenceWindow:
    window_id: str
    start: datetime
    end: datetime
    model_versions: Mapping[str, str]
    constitution_version: str
    source_fingerprints: Mapping[str, str]
    baseline_definition: str
    challenger_definition: str
    metric_definitions: Mapping[str, str]
    status: str = "FROZEN"
    fingerprint: str = ""

    def __post_init__(self) -> None:
        start, end = _utc(self.start, "start"), _utc(self.end, "end")
        if end <= start:
            raise ValueError("Evidence window end must follow start.")
        if self.status != "FROZEN":
            raise ValueError("Evidence windows are immutable and must be FROZEN.")
        object.__setattr__(self, "start", start); object.__setattr__(self, "end", end)
        if not self.fingerprint:
            raw = json.dumps({"id": self.window_id, "start": start.isoformat(), "end": end.isoformat(),
                              "models": dict(self.model_versions), "sources": dict(self.source_fingerprints),
                              "metrics": dict(self.metric_definitions)}, sort_keys=True)
            object.__setattr__(self, "fingerprint", hashlib.sha256(raw.encode()).hexdigest())


@dataclass(frozen=True)
class RunnerHealth:
    runner_id: str
    state: str
    started_at: datetime
    last_heartbeat: datetime
    cycles: int
    decisions_seen: int
    outcomes_created: int
    error: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "started_at", _utc(self.started_at, "started_at"))
        object.__setattr__(self, "last_heartbeat", _utc(self.last_heartbeat, "last_heartbeat"))
        if self.cycles < 0 or self.decisions_seen < 0 or self.outcomes_created < 0:
            raise ValueError("Runner counters cannot be negative.")
