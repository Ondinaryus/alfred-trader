"""Immutable, point-in-time Phase 9 decision contracts."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping

from alfred_trader.domain import MarketSnapshot, RiskDecision, TradeIdea
from alfred_trader.phase8.contracts import UnifiedIntelligenceSnapshot
from alfred_trader.position import PositionAction, PositionDecision, PositionState

SCHEMA_VERSION = "phase9-shadow-decision-v1"
EVIDENCE_FORMAT_VERSION = "phase9-position-evaluation-evidence-v1"
ENTRY_MODEL_VERSION = "entry-brain-existing-v1"
EXIT_MODEL_VERSION = "UNAVAILABLE"
CONSTITUTION_VERSION = "protected-constitution-v1"


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _fingerprint(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


class ShadowTrack(str, Enum):
    BASELINE = "BASELINE"
    CHALLENGER = "CHALLENGER"


class ContextualAction(str, Enum):
    ALLOW = "ALLOW"
    ABSTAIN = "ABSTAIN"
    RISK_REDUCE = "RISK_REDUCE"
    CONTEXT_VETO = "CONTEXT_VETO"


@dataclass(frozen=True)
class DecisionContext:
    symbol: str
    as_of: datetime
    market_snapshot: MarketSnapshot
    intelligence: UnifiedIntelligenceSnapshot
    source_fingerprints: Mapping[str, str]
    model_versions: Mapping[str, str] = field(default_factory=lambda: {
        "entry": ENTRY_MODEL_VERSION, "exit": EXIT_MODEL_VERSION,
    })
    constitution_version: str = CONSTITUTION_VERSION

    def __post_init__(self) -> None:
        point = _utc(self.as_of, "as_of")
        if self.market_snapshot.symbol != self.symbol:
            raise ValueError("DecisionContext symbol must match market snapshot.")
        if self.intelligence.as_of != point:
            raise ValueError("DecisionContext intelligence must use the same as_of.")
        if self.market_snapshot.timestamp > point:
            raise ValueError("Market snapshot cannot be from the future.")
        object.__setattr__(self, "as_of", point)
        object.__setattr__(self, "source_fingerprints", dict(self.source_fingerprints))
        object.__setattr__(self, "model_versions", dict(self.model_versions))

    @property
    def availability(self) -> Mapping[str, str]:
        return {key: value.value for key, value in self.intelligence.health.items()}

    @property
    def stale_or_unknown(self) -> bool:
        return bool(self.intelligence.unknowns) or any(
            value in {"STALE", "UNAVAILABLE", "UNKNOWN"}
            for value in self.availability.values()
        )

    @property
    def fingerprint(self) -> str:
        return _fingerprint({
            "symbol": self.symbol, "as_of": self.as_of.isoformat(),
            "intelligence": self.intelligence.fingerprint,
            "sources": self.source_fingerprints, "models": self.model_versions,
            "constitution": self.constitution_version,
        })


@dataclass(frozen=True)
class EntryOrchestration:
    context: DecisionContext
    track: ShadowTrack
    raw_model_decision: TradeIdea
    contextual_decision: ContextualAction
    contextual_reasons: tuple[str, ...]
    risk_decision: RiskDecision
    final_shadow_decision: str
    final_reasons: tuple[str, ...]


@dataclass(frozen=True)
class ExitOrchestration:
    context: DecisionContext
    position: PositionState
    raw_exit_decision: PositionDecision
    risk_decision_approved: bool
    risk_reasons: tuple[str, ...]
    final_shadow_action: PositionAction
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class DecisionTrace:
    trace_id: str
    timestamp: datetime
    symbol: str
    track: ShadowTrack
    context_fingerprint: str
    raw_model_decision: Mapping[str, Any]
    contextual_decision: str
    contextual_evidence: tuple[str, ...]
    regime: str
    conflicts: tuple[str, ...]
    unavailable_inputs: tuple[str, ...]
    risk_decision: Mapping[str, Any]
    final_shadow_action: str
    reasons: tuple[str, ...]
    model_versions: Mapping[str, str]
    data_fingerprints: Mapping[str, str]
    position_id: str | None = None
    schema_version: str = SCHEMA_VERSION
    fingerprint: str = ""

    def __post_init__(self) -> None:
        point = _utc(self.timestamp, "timestamp")
        if not self.trace_id.strip() or not self.symbol.strip():
            raise ValueError("DecisionTrace identity cannot be empty.")
        object.__setattr__(self, "timestamp", point)
        object.__setattr__(self, "track", ShadowTrack(self.track))
        object.__setattr__(self, "contextual_evidence", tuple(self.contextual_evidence))
        object.__setattr__(self, "conflicts", tuple(self.conflicts))
        object.__setattr__(self, "unavailable_inputs", tuple(self.unavailable_inputs))
        object.__setattr__(self, "reasons", tuple(self.reasons))
        if not self.fingerprint:
            object.__setattr__(self, "fingerprint", _fingerprint({
                "trace_id": self.trace_id, "timestamp": point.isoformat(),
                "symbol": self.symbol, "track": self.track.value,
                "context": self.context_fingerprint,
                "raw": self.raw_model_decision, "contextual": self.contextual_decision,
                "risk": self.risk_decision, "final": self.final_shadow_action,
            }))


@dataclass(frozen=True)
class ShadowPosition:
    position_id: str
    track: ShadowTrack
    state: PositionState
    entry_context_fingerprint: str
    regime_at_entry: str
    regime_transitions: tuple[str, ...] = ()
    opening_trace_id: str | None = None
    position_notional: float | None = None
    dollar_risk: float | None = None
    entry_fee: float | None = None
    exit_fees: float | None = None
    estimated_slippage: float | None = None
    estimated_spread: float | None = None
    close_time: datetime | None = None
    close_reason: str | None = None
    last_exit_evaluation: Mapping[str, Any] | None = None
    pending_exit: Mapping[str, Any] | None = None
    last_market_observed_at: datetime | None = None
