"""Post-trade counterfactual contracts with an explicit leakage boundary."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Mapping, Sequence


class DataUse(str, Enum):
    DECISION_TIME_DATA = "DECISION_TIME_DATA"
    RESEARCH_TIME_DATA = "RESEARCH_TIME_DATA"


class CounterfactualStatus(str, Enum):
    POST_TRADE_RESEARCH_ONLY = "POST_TRADE_RESEARCH_ONLY"


@dataclass(frozen=True)
class TimedDatum:
    name: str
    value: object
    observed_at: datetime
    data_use: DataUse

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("Timed data require a name.")
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware.")
        object.__setattr__(self, "observed_at", self.observed_at.astimezone(timezone.utc))


@dataclass(frozen=True)
class DecisionTimeFeatureSet:
    """Inference-only features; research-time/future values are rejected."""

    decision_at: datetime
    data: tuple[TimedDatum, ...]

    def __post_init__(self) -> None:
        if self.decision_at.tzinfo is None or self.decision_at.utcoffset() is None:
            raise ValueError("decision_at must be timezone-aware.")
        decision_at = self.decision_at.astimezone(timezone.utc)
        object.__setattr__(self, "decision_at", decision_at)
        for datum in self.data:
            if datum.data_use is not DataUse.DECISION_TIME_DATA:
                raise ValueError(
                    "RESEARCH_TIME_DATA cannot enter a decision-time feature contract."
                )
            if datum.observed_at > decision_at:
                raise ValueError("A future observation cannot enter decision-time features.")

    def values(self) -> dict[str, object]:
        return {item.name: item.value for item in self.data}


@dataclass(frozen=True)
class CounterfactualResult:
    result_id: str
    trade_id: str
    experiment_id: str | None
    created_at: datetime
    question: str
    assumptions: Mapping[str, object]
    outcome_metrics: Mapping[str, float | int | None]
    research_data: tuple[TimedDatum, ...] = ()
    status: CounterfactualStatus = CounterfactualStatus.POST_TRADE_RESEARCH_ONLY
    limitations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.result_id.strip() or not self.trade_id.strip() or not self.question.strip():
            raise ValueError("Counterfactual results require IDs and a research question.")
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware.")
        object.__setattr__(self, "created_at", self.created_at.astimezone(timezone.utc))
        if self.status is not CounterfactualStatus.POST_TRADE_RESEARCH_ONLY:
            raise ValueError("Counterfactual output must remain POST_TRADE_RESEARCH_ONLY.")
        if any(item.data_use is not DataUse.RESEARCH_TIME_DATA for item in self.research_data):
            raise ValueError("Counterfactual data must be explicitly research-time data.")


def build_decision_time_features(
    decision_at: datetime, data: Sequence[TimedDatum]
) -> DecisionTimeFeatureSet:
    return DecisionTimeFeatureSet(decision_at=decision_at, data=tuple(data))

