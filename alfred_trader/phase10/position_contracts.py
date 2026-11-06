"""Immutable, point-in-time V2 PositionOutcome contracts.

This module defines the final trade outcome schema separate from the V1
evidence contracts. It does not modify or depend on V1 contracts.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Mapping


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _fingerprint(value: object) -> str:
    """Canonical SHA-256 fingerprint matching repository conventions."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


class OutcomeQuality(str, Enum):
    """Quality classification for a completed PositionOutcome."""

    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    INVALID = "INVALID"


# Re-export Phase 9 track enum for V2 contracts to avoid circular dependency
from alfred_trader.phase9.contracts import ShadowTrack


@dataclass(frozen=True)
class PositionOutcome:
    """Immutable final outcome for one fully closed Phase 9 shadow position.

    A PositionOutcome MUST NOT exist while the position is open. It is created
    exactly once when Phase 9 confirms the position is closed.
    """

    # Identity
    position_outcome_id: str
    position_id: str
    opening_trace_id: str | None

    # Classification
    track: ShadowTrack
    symbol: str
    direction: str  # "LONG" or "SHORT" - matches Action enum values

    # Times
    decision_time: datetime
    entry_time: datetime
    close_time: datetime

    # Prices
    entry_price: float
    final_exit_price: float | None
    exit_vwap: float | None

    # Quantity
    initial_quantity: float
    closed_quantity: float

    # PnL / Cost
    gross_pnl: float | None
    entry_fee: float | None
    exit_fees: float | None
    total_fees: float | None
    estimated_slippage: float | None
    net_pnl: float
    dollar_risk: float | None
    r_multiple: float | None

    # Excursion
    mfe: float | None
    mae: float | None
    max_favorable_r: float | None
    max_adverse_r: float | None

    # Duration
    bars_held: int
    duration_seconds: int

    # Market context
    regime_at_entry: str | None
    regime_at_exit: str | None
    regime_transitions: tuple[str, ...]

    # Models
    entry_model_version: str | None
    exit_model_version: str | None
    risk_engine_version: str | None

    # Evidence linkage
    source_fingerprint: str | None
    data_fingerprints: Mapping[str, str]
    evaluation_ids: tuple[str, ...]

    # Quality
    quality: OutcomeQuality
    quality_notes: tuple[str, ...]

    # Integrity
    fingerprint: str = ""
    schema_version: str = "phase10-position-outcome-v1"
    exit_reason: str | None = None

    def __post_init__(self) -> None:
        # Timezone normalization
        object.__setattr__(self, "decision_time", _utc(self.decision_time, "decision_time"))
        object.__setattr__(self, "entry_time", _utc(self.entry_time, "entry_time"))
        object.__setattr__(self, "close_time", _utc(self.close_time, "close_time"))

        # Track enum coercion
        object.__setattr__(self, "track", ShadowTrack(self.track))

        # Quality enum coercion
        object.__setattr__(self, "quality", OutcomeQuality(self.quality))

        # Tuple normalization
        object.__setattr__(self, "regime_transitions", tuple(self.regime_transitions))
        object.__setattr__(self, "quality_notes", tuple(self.quality_notes))
        object.__setattr__(self, "data_fingerprints", dict(self.data_fingerprints))
        object.__setattr__(self, "evaluation_ids", tuple(self.evaluation_ids))

        # Direction validation
        if self.direction not in ("LONG", "SHORT"):
            raise ValueError("direction must be LONG or SHORT")
        if self.exit_reason is not None and not isinstance(self.exit_reason, str):
            raise ValueError("exit_reason must be a string or None")

        # Validation rules for FINAL outcomes
        if not self.position_outcome_id.strip():
            raise ValueError("position_outcome_id cannot be empty.")
        if not self.position_id.strip():
            raise ValueError("position_id cannot be empty.")
        if not self.symbol.strip():
            raise ValueError("symbol cannot be empty.")
        if self.close_time < self.entry_time:
            raise ValueError("close_time cannot precede entry_time.")
        if self.entry_price <= 0:
            raise ValueError("entry_price must be positive.")
        if self.initial_quantity <= 0:
            raise ValueError("initial_quantity must be positive.")
        if self.closed_quantity <= 0:
            raise ValueError("closed_quantity must be positive.")
        if self.closed_quantity > self.initial_quantity + 1e-12:
            raise ValueError("closed_quantity cannot exceed initial_quantity.")
        if self.bars_held < 0:
            raise ValueError("bars_held cannot be negative.")
        if self.duration_seconds < 0:
            raise ValueError("duration_seconds cannot be negative.")
        if self.final_exit_price is not None and self.final_exit_price <= 0:
            raise ValueError("final_exit_price must be positive when supplied.")
        if self.exit_vwap is not None and self.exit_vwap <= 0:
            raise ValueError("exit_vwap must be positive when supplied.")
        if self.gross_pnl is not None and not math.isfinite(self.gross_pnl):
            raise ValueError("gross_pnl must be finite when supplied.")
        if self.entry_fee is not None and (not math.isfinite(self.entry_fee) or self.entry_fee < 0):
            raise ValueError("entry_fee must be finite and non-negative when supplied.")
        if self.exit_fees is not None and (not math.isfinite(self.exit_fees) or self.exit_fees < 0):
            raise ValueError("exit_fees must be finite and non-negative when supplied.")
        if self.total_fees is not None and (not math.isfinite(self.total_fees) or self.total_fees < 0):
            raise ValueError("total_fees must be finite and non-negative when supplied.")
        if self.estimated_slippage is not None and (not math.isfinite(self.estimated_slippage) or self.estimated_slippage < 0):
            raise ValueError("estimated_slippage must be finite and non-negative when supplied.")
        if self.dollar_risk is not None and (not math.isfinite(self.dollar_risk) or self.dollar_risk <= 0):
            raise ValueError("dollar_risk must be finite and positive when supplied.")
        if self.r_multiple is not None and not math.isfinite(self.r_multiple):
            raise ValueError("r_multiple must be finite when supplied.")
        if self.mfe is not None and (not math.isfinite(self.mfe) or self.mfe < 0):
            raise ValueError("mfe must be finite and non-negative when supplied.")
        if self.mae is not None and (not math.isfinite(self.mae) or self.mae > 0):
            raise ValueError("mae must be finite and non-positive when supplied.")
        if self.max_favorable_r is not None and not math.isfinite(self.max_favorable_r):
            raise ValueError("max_favorable_r must be finite when supplied.")
        if self.max_adverse_r is not None and not math.isfinite(self.max_adverse_r):
            raise ValueError("max_adverse_r must be finite when supplied.")

        # Fingerprint computation
        if not self.fingerprint:
            payload = {
                "position_outcome_id": self.position_outcome_id,
                "position_id": self.position_id,
                "opening_trace_id": self.opening_trace_id,
                "track": self.track.value,
                "symbol": self.symbol,
                "direction": self.direction,
                "decision_time": self.decision_time.isoformat(),
                "entry_time": self.entry_time.isoformat(),
                "close_time": self.close_time.isoformat(),
                "entry_price": self.entry_price,
                "final_exit_price": self.final_exit_price,
                "exit_vwap": self.exit_vwap,
                "initial_quantity": self.initial_quantity,
                "closed_quantity": self.closed_quantity,
                "gross_pnl": self.gross_pnl,
                "entry_fee": self.entry_fee,
                "exit_fees": self.exit_fees,
                "total_fees": self.total_fees,
                "estimated_slippage": self.estimated_slippage,
                "net_pnl": self.net_pnl,
                "dollar_risk": self.dollar_risk,
                "r_multiple": self.r_multiple,
                "mfe": self.mfe,
                "mae": self.mae,
                "max_favorable_r": self.max_favorable_r,
                "max_adverse_r": self.max_adverse_r,
                "bars_held": self.bars_held,
                "duration_seconds": self.duration_seconds,
                "regime_at_entry": self.regime_at_entry,
                "regime_at_exit": self.regime_at_exit,
                "regime_transitions": self.regime_transitions,
                "entry_model_version": self.entry_model_version,
                "exit_model_version": self.exit_model_version,
                "risk_engine_version": self.risk_engine_version,
                "source_fingerprint": self.source_fingerprint,
                "data_fingerprints": self.data_fingerprints,
                "evaluation_ids": self.evaluation_ids,
                "quality": self.quality.value,
                "quality_notes": self.quality_notes,
                "schema_version": self.schema_version,
            }
            # Preserve legacy fingerprints when no new reason evidence exists.
            if self.exit_reason is not None:
                payload["exit_reason"] = self.exit_reason
            object.__setattr__(self, "fingerprint", _fingerprint(payload))
