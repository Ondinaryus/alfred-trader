"""Deterministic, explanatory Phase 4B derivatives intelligence.

The scores in this module are transparent descriptive normalizations.  They
are not hidden alpha weights, model predictions, or order instructions.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from types import MappingProxyType
from typing import Mapping

from .snapshot import DerivativesSnapshot


DERIVATIVES_INTELLIGENCE_VERSION = "derivatives-intelligence-v1"


class DirectionalState(str, Enum):
    UP = "UP"
    DOWN = "DOWN"
    FLAT = "FLAT"
    UNAVAILABLE = "UNAVAILABLE"


class CrowdingState(str, Enum):
    LONG_CROWDED = "LONG_CROWDED"
    SHORT_CROWDED = "SHORT_CROWDED"
    BALANCED = "BALANCED"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class IntelligenceConfig:
    version: str = DERIVATIVES_INTELLIGENCE_VERSION
    flat_change_threshold: float = 1e-12
    long_crowded_ratio: float = 1.25
    short_crowded_ratio: float = 0.80
    strong_oi_change: float = 0.02
    strong_flow_ratio: float = 0.20
    strong_book_imbalance: float = 0.30
    liquidation_scale_notional: float = 1_000_000.0

    def __post_init__(self) -> None:
        if self.version != DERIVATIVES_INTELLIGENCE_VERSION:
            raise ValueError("Unsupported derivatives intelligence version.")
        if self.flat_change_threshold < 0:
            raise ValueError("flat_change_threshold cannot be negative.")
        if self.long_crowded_ratio <= 1 or not 0 < self.short_crowded_ratio < 1:
            raise ValueError("Crowding thresholds must straddle a balanced ratio of 1.")
        for name in (
            "strong_oi_change",
            "strong_flow_ratio",
            "strong_book_imbalance",
            "liquidation_scale_notional",
        ):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive.")


@dataclass(frozen=True)
class DerivativesIntelligenceReport:
    symbol: str
    timestamp: datetime
    version: str
    price_oi_cvd_state: str
    crowding_state: CrowdingState
    component_scores: Mapping[str, float | None]
    explanations: tuple[str, ...]
    coverage_score: float
    research_only: bool = True

    def __post_init__(self) -> None:
        allowed = {"oi_score", "flow_score", "crowding_score", "liquidation_score", "book_score"}
        if set(self.component_scores) != allowed:
            raise ValueError("Every explicit intelligence component score is required.")
        for value in self.component_scores.values():
            if value is not None and (not math.isfinite(value) or not -1 <= value <= 1):
                raise ValueError("Component scores must be None or within [-1, 1].")
        if not self.research_only:
            raise ValueError("Phase 4B intelligence must remain research-only.")
        object.__setattr__(
            self, "component_scores", MappingProxyType(dict(self.component_scores))
        )


def _numeric(snapshot: DerivativesSnapshot, name: str) -> float | None:
    if not snapshot.is_fresh(name):
        return None
    value = snapshot.value(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _clamp(value: float) -> float:
    return max(-1.0, min(1.0, value))


def direction_state(value: float | None, *, flat_threshold: float = 1e-12) -> DirectionalState:
    if value is None:
        return DirectionalState.UNAVAILABLE
    if value > flat_threshold:
        return DirectionalState.UP
    if value < -flat_threshold:
        return DirectionalState.DOWN
    return DirectionalState.FLAT


def price_oi_cvd_state(
    price_change: float | None,
    oi_change: float | None,
    cvd_change: float | None,
    *,
    flat_threshold: float = 1e-12,
) -> str:
    """Encode a descriptive matrix without attaching a trading conclusion."""

    price = direction_state(price_change, flat_threshold=flat_threshold).value
    oi = direction_state(oi_change, flat_threshold=flat_threshold).value
    cvd = direction_state(cvd_change, flat_threshold=flat_threshold).value
    return f"PRICE_{price}_OI_{oi}_CVD_{cvd}"


def crowding_state(
    ratio: float | None, *, long_threshold: float = 1.25, short_threshold: float = 0.80
) -> CrowdingState:
    if ratio is None:
        return CrowdingState.UNAVAILABLE
    if ratio >= long_threshold:
        return CrowdingState.LONG_CROWDED
    if ratio <= short_threshold:
        return CrowdingState.SHORT_CROWDED
    return CrowdingState.BALANCED


class DerivativesIntelligence:
    """Explain a snapshot; this object exposes no execution method."""

    def __init__(self, config: IntelligenceConfig | None = None) -> None:
        self.config = config or IntelligenceConfig()

    def evaluate(
        self,
        snapshot: DerivativesSnapshot,
        *,
        price_change: float | None = None,
    ) -> DerivativesIntelligenceReport:
        oi_change = _numeric(snapshot, "oi_change")
        taker_delta = _numeric(snapshot, "taker_delta")
        taker_ratio = _numeric(snapshot, "taker_ratio")
        cvd_change = _numeric(snapshot, "cvd_change")
        global_ratio = _numeric(snapshot, "global_ls_ratio")
        top_ratio = _numeric(snapshot, "top_position_ls_ratio")
        long_liq = _numeric(snapshot, "long_liquidations")
        short_liq = _numeric(snapshot, "short_liquidations")
        book_imbalance = _numeric(snapshot, "book_imbalance")

        oi_score = None if oi_change is None else _clamp(
            oi_change / self.config.strong_oi_change
        )
        flow_inputs: list[float] = []
        if taker_ratio is not None and taker_ratio >= 0:
            flow_inputs.append(_clamp((taker_ratio - 1.0) / self.config.strong_flow_ratio))
        if taker_delta is not None:
            flow_inputs.append(_clamp(taker_delta / self.config.strong_flow_ratio))
        if cvd_change is not None:
            flow_inputs.append(_clamp(cvd_change / self.config.strong_flow_ratio))
        flow_score = None if not flow_inputs else sum(flow_inputs) / len(flow_inputs)

        ratio = top_ratio if top_ratio is not None else global_ratio
        crowding = crowding_state(
            ratio,
            long_threshold=self.config.long_crowded_ratio,
            short_threshold=self.config.short_crowded_ratio,
        )
        crowding_score = (
            None
            if ratio is None or ratio <= 0
            else _clamp(math.log(ratio) / math.log(self.config.long_crowded_ratio))
        )
        liquidation_score = (
            None
            if long_liq is None or short_liq is None
            else _clamp(
                (short_liq - long_liq) / self.config.liquidation_scale_notional
            )
        )
        book_score = (
            None
            if book_imbalance is None
            else _clamp(book_imbalance / self.config.strong_book_imbalance)
        )

        explanations = (
            self._oi_explanation(oi_score),
            self._flow_explanation(flow_score),
            self._crowding_explanation(crowding),
            self._liquidation_explanation(long_liq, short_liq),
            self._book_explanation(book_score),
            f"Data coverage is {snapshot.coverage_score:.1f}/100; missing and stale inputs are not treated as zero.",
        )
        return DerivativesIntelligenceReport(
            symbol=snapshot.symbol,
            timestamp=snapshot.timestamp,
            version=self.config.version,
            price_oi_cvd_state=price_oi_cvd_state(
                price_change,
                oi_change,
                cvd_change,
                flat_threshold=self.config.flat_change_threshold,
            ),
            crowding_state=crowding,
            component_scores={
                "oi_score": oi_score,
                "flow_score": flow_score,
                "crowding_score": crowding_score,
                "liquidation_score": liquidation_score,
                "book_score": book_score,
            },
            explanations=explanations,
            coverage_score=snapshot.coverage_score,
        )

    @staticmethod
    def _oi_explanation(score: float | None) -> str:
        if score is None:
            return "Open interest: unavailable or stale."
        if score >= 0.67:
            return "Open interest: rising strongly in the declared observation window."
        if score <= -0.67:
            return "Open interest: falling strongly in the declared observation window."
        return "Open interest: change is moderate or small."

    @staticmethod
    def _flow_explanation(score: float | None) -> str:
        if score is None:
            return "Aggressive flow/CVD: unavailable or stale."
        if score >= 0.35:
            return "Aggressive flow: buyers are dominant in the available observations."
        if score <= -0.35:
            return "Aggressive flow: sellers are dominant in the available observations."
        return "Aggressive flow: broadly balanced."

    @staticmethod
    def _crowding_explanation(state: CrowdingState) -> str:
        if state is CrowdingState.UNAVAILABLE:
            return "Crowding: positioning ratio unavailable or stale."
        if state is CrowdingState.LONG_CROWDED:
            return "Crowding: elevated long positioning; this does not automatically imply SHORT."
        if state is CrowdingState.SHORT_CROWDED:
            return "Crowding: elevated short positioning; this does not automatically imply LONG."
        return "Crowding: positioning ratio is within the configured balanced band."

    @staticmethod
    def _liquidation_explanation(long_value: float | None, short_value: float | None) -> str:
        if long_value is None or short_value is None:
            return "Observed liquidations: unavailable; no historical liquidation map is inferred."
        return (
            "Observed liquidations: "
            f"long {long_value:,.2f} USDT, short {short_value:,.2f} USDT in the declared window."
        )

    @staticmethod
    def _book_explanation(score: float | None) -> str:
        if score is None:
            return "Order book: unavailable, stale, or invalid."
        if score >= 0.35:
            return "Order book: bid-heavy in the configured depth bands."
        if score <= -0.35:
            return "Order book: ask-heavy in the configured depth bands."
        return "Order book: depth is broadly balanced in the configured bands."


__all__ = [
    "DERIVATIVES_INTELLIGENCE_VERSION",
    "CrowdingState",
    "DerivativesIntelligence",
    "DerivativesIntelligenceReport",
    "DirectionalState",
    "IntelligenceConfig",
    "crowding_state",
    "direction_state",
    "price_oi_cvd_state",
]
