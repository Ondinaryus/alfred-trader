"""XGBoost Entry Brain adapter and explicit LONG/SHORT/WAIT policy."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Callable, Mapping, Protocol, Sequence

import numpy as np
from xgboost import XGBClassifier

from ..decision import _signal_lifetime
from ..domain import Action, MarketSnapshot, TradeIdea
from .calibration import SigmoidCalibrator
from .datasets import MLRow
from .evaluation import (
    ClassificationMetrics,
    classification_metrics,
    feature_distribution_summary,
)
from .features import (
    ENTRY_FEATURE_NAMES,
    ENTRY_FEATURE_VERSION,
    entry_features_from_snapshot,
    ordered_feature_vector,
)


@dataclass(frozen=True)
class EntryModelConfig:
    n_estimators: int = 120
    max_depth: int = 3
    learning_rate: float = 0.05
    subsample: float = 0.80
    colsample_bytree: float = 0.80
    random_state: int = 42
    n_jobs: int = 2

    def as_xgboost_params(self) -> dict[str, object]:
        return {
            **asdict(self),
            "objective": "binary:logistic",
            "eval_metric": "logloss",
            "tree_method": "hist",
            "verbosity": 0,
        }


@dataclass(frozen=True)
class EntryPolicyConfig:
    minimum_success_probability: float = 0.44
    minimum_probability_gap: float = 0.05
    maximum_uncertainty: float = 0.95
    maximum_ood_fraction: float = 0.35


@dataclass(frozen=True)
class EntryPrediction:
    raw_long_probability: float
    raw_short_probability: float
    calibrated_long_probability: float
    calibrated_short_probability: float
    uncertainty: float
    ood_fraction: float
    model_version: str
    feature_version: str
    primary_features: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class EntryBrainDecision:
    action: Action
    confidence: float
    reasons: tuple[str, ...]
    prediction: EntryPrediction


class EntryModelAdapter(Protocol):
    model_id: str
    feature_version: str

    def predict_snapshot(self, snapshot: MarketSnapshot) -> EntryPrediction: ...


@dataclass
class _ConstantBinaryModel:
    probability: float
    feature_count: int

    @property
    def feature_importances_(self) -> np.ndarray:
        return np.zeros(self.feature_count, dtype=float)

    def predict_proba(self, values: np.ndarray) -> np.ndarray:
        probability = min(1.0, max(0.0, self.probability))
        return np.column_stack(
            (
                np.full(len(values), 1.0 - probability),
                np.full(len(values), probability),
            )
        )


def _matrix(rows: Sequence[MLRow], feature_names: tuple[str, ...]) -> np.ndarray:
    return np.asarray(
        [ordered_feature_vector(row.features, feature_names) for row in rows],
        dtype=float,
    )


def _fit_binary_model(
    values: np.ndarray,
    labels: np.ndarray,
    config: EntryModelConfig,
) -> XGBClassifier | _ConstantBinaryModel:
    unique = np.unique(labels)
    if len(unique) < 2:
        return _ConstantBinaryModel(float(labels.mean()), values.shape[1])
    model = XGBClassifier(**config.as_xgboost_params())
    model.fit(values, labels)
    return model


@dataclass
class XGBoostEntryModel:
    """Two binary classifiers with calibration kept outside execution policy."""

    model_id: str
    label_version: str
    config: EntryModelConfig = field(default_factory=EntryModelConfig)
    feature_version: str = ENTRY_FEATURE_VERSION
    feature_names: tuple[str, ...] = ENTRY_FEATURE_NAMES
    long_model: XGBClassifier | _ConstantBinaryModel | None = field(default=None, repr=False)
    short_model: XGBClassifier | _ConstantBinaryModel | None = field(default=None, repr=False)
    long_calibrator: SigmoidCalibrator = field(default_factory=SigmoidCalibrator)
    short_calibrator: SigmoidCalibrator = field(default_factory=SigmoidCalibrator)
    training_distribution: Mapping[str, Mapping[str, float]] = field(default_factory=dict)

    def fit(
        self,
        training_rows: Sequence[MLRow],
        calibration_rows: Sequence[MLRow],
    ) -> "XGBoostEntryModel":
        if not training_rows or not calibration_rows:
            raise ValueError("Entry training and calibration rows are both required.")
        self._validate_rows(training_rows)
        self._validate_rows(calibration_rows)
        train_x = _matrix(training_rows, self.feature_names)
        long_y = np.asarray(
            [int(row.labels["long_tp_before_sl"]) for row in training_rows]
        )
        short_y = np.asarray(
            [int(row.labels["short_tp_before_sl"]) for row in training_rows]
        )
        self.long_model = _fit_binary_model(train_x, long_y, self.config)
        self.short_model = _fit_binary_model(train_x, short_y, self.config)
        calibration_x = _matrix(calibration_rows, self.feature_names)
        raw_long = self.long_model.predict_proba(calibration_x)[:, 1]
        raw_short = self.short_model.predict_proba(calibration_x)[:, 1]
        timestamps = [row.timestamp for row in calibration_rows]
        self.long_calibrator.fit(
            raw_long.tolist(),
            [row.labels["long_tp_before_sl"] for row in calibration_rows],
            timestamps,
        )
        self.short_calibrator.fit(
            raw_short.tolist(),
            [row.labels["short_tp_before_sl"] for row in calibration_rows],
            timestamps,
        )
        self.training_distribution = feature_distribution_summary(
            [row.features for row in training_rows], self.feature_names
        )
        return self

    def _validate_rows(self, rows: Sequence[MLRow]) -> None:
        if any(row.row_kind != "ENTRY" for row in rows):
            raise ValueError("Entry models can train only on ENTRY rows.")
        if any(row.feature_version != self.feature_version for row in rows):
            raise ValueError("Entry feature version mismatch.")
        if any(row.label_version != self.label_version for row in rows):
            raise ValueError("Entry label version mismatch.")
        if any(later.timestamp < earlier.timestamp for earlier, later in zip(rows, rows[1:])):
            raise ValueError("Entry model rows must remain chronological.")

    @property
    def fitted(self) -> bool:
        return (
            self.long_model is not None
            and self.short_model is not None
            and self.long_calibrator.fitted
            and self.short_calibrator.fitted
        )

    def _importance(self) -> tuple[tuple[str, float], ...]:
        assert self.long_model is not None and self.short_model is not None
        values = (
            np.asarray(self.long_model.feature_importances_, dtype=float)
            + np.asarray(self.short_model.feature_importances_, dtype=float)
        ) / 2.0
        ranked = sorted(zip(self.feature_names, values.tolist()), key=lambda item: item[1], reverse=True)
        return tuple((name, float(value)) for name, value in ranked[:5])

    def _ood_fraction(self, features: Mapping[str, float]) -> float:
        outside = 0
        for name in self.feature_names:
            bounds = self.training_distribution[name]
            value = float(features[name])
            if value < bounds["min"] or value > bounds["max"]:
                outside += 1
        return outside / len(self.feature_names)

    def predict_features(self, features: Mapping[str, float]) -> EntryPrediction:
        if not self.fitted:
            raise RuntimeError("Entry model has not been trained and calibrated.")
        assert self.long_model is not None and self.short_model is not None
        vector = np.asarray([ordered_feature_vector(features, self.feature_names)], dtype=float)
        raw_long = float(self.long_model.predict_proba(vector)[0, 1])
        raw_short = float(self.short_model.predict_proba(vector)[0, 1])
        calibrated_long = float(self.long_calibrator.predict([raw_long])[0])
        calibrated_short = float(self.short_calibrator.predict([raw_short])[0])
        uncertainty = 1.0 - min(
            1.0, 2.0 * abs(calibrated_long - calibrated_short)
        )
        return EntryPrediction(
            raw_long_probability=raw_long,
            raw_short_probability=raw_short,
            calibrated_long_probability=calibrated_long,
            calibrated_short_probability=calibrated_short,
            uncertainty=uncertainty,
            ood_fraction=self._ood_fraction(features),
            model_version=self.model_id,
            feature_version=self.feature_version,
            primary_features=self._importance(),
        )

    def predict_snapshot(self, snapshot: MarketSnapshot) -> EntryPrediction:
        return self.predict_features(entry_features_from_snapshot(snapshot))

    def evaluate(self, rows: Sequence[MLRow]) -> dict[str, ClassificationMetrics]:
        self._validate_rows(rows)
        predictions = [self.predict_features(row.features) for row in rows]
        return {
            "long": classification_metrics(
                [row.labels["long_tp_before_sl"] for row in rows],
                [item.calibrated_long_probability for item in predictions],
            ),
            "short": classification_metrics(
                [row.labels["short_tp_before_sl"] for row in rows],
                [item.calibrated_short_probability for item in predictions],
            ),
        }

    def current_direction_probability(self, snapshot: MarketSnapshot) -> float:
        prediction = self.predict_snapshot(snapshot)
        return max(
            prediction.calibrated_long_probability,
            prediction.calibrated_short_probability,
        )


class EntryPolicy:
    def __init__(self, config: EntryPolicyConfig = EntryPolicyConfig()) -> None:
        self.config = config

    def decide(self, prediction: EntryPrediction) -> EntryBrainDecision:
        long_probability = prediction.calibrated_long_probability
        short_probability = prediction.calibrated_short_probability
        reasons = [
            f"Calibrated LONG success probability: {long_probability:.1%}.",
            f"Calibrated SHORT success probability: {short_probability:.1%}.",
        ]
        action = Action.WAIT
        if prediction.ood_fraction > self.config.maximum_ood_fraction:
            reasons.append("WAIT: too many features are outside the training range.")
        elif prediction.uncertainty > self.config.maximum_uncertainty:
            reasons.append("WAIT: directional model uncertainty is excessive.")
        elif max(long_probability, short_probability) < self.config.minimum_success_probability:
            reasons.append("WAIT: neither direction clears the minimum calibrated edge.")
        elif abs(long_probability - short_probability) < self.config.minimum_probability_gap:
            reasons.append("WAIT: LONG and SHORT probabilities disagree by too little.")
        elif long_probability > short_probability:
            action = Action.LONG
            reasons.append("LONG has the stronger calibrated, policy-approved edge.")
        else:
            action = Action.SHORT
            reasons.append("SHORT has the stronger calibrated, policy-approved edge.")
        confidence = (
            max(long_probability, short_probability)
            if action != Action.WAIT
            else max(0.5, 1.0 - abs(long_probability - short_probability))
        )
        return EntryBrainDecision(action, confidence, tuple(reasons), prediction)


class MLEntryDecisionMaker:
    """Policy layer that turns model evidence into a TradeIdea, never execution."""

    def __init__(
        self,
        model: EntryModelAdapter,
        *,
        policy: EntryPolicy | None = None,
        audit_logger: Callable[[dict[str, object]], None] | None = None,
    ) -> None:
        self.model = model
        self.policy = policy or EntryPolicy()
        self.audit_logger = audit_logger

    def __call__(self, snapshot: MarketSnapshot) -> TradeIdea:
        feature_values = entry_features_from_snapshot(snapshot)
        prediction = self.model.predict_snapshot(snapshot)
        decision = self.policy.decide(prediction)
        if self.audit_logger is not None:
            self.audit_logger(
                {
                    "timestamp": snapshot.timestamp.isoformat(),
                    "symbol": snapshot.symbol,
                    "brain": "ENTRY",
                    "action": decision.action.value,
                    "model_version": prediction.model_version,
                    "feature_version": prediction.feature_version,
                    "long_probability": prediction.calibrated_long_probability,
                    "short_probability": prediction.calibrated_short_probability,
                    "uncertainty": prediction.uncertainty,
                    "ood_fraction": prediction.ood_fraction,
                    "feature_values": feature_values,
                    "reasons": decision.reasons,
                }
            )
        expiry = snapshot.timestamp + _signal_lifetime(snapshot.timeframe)
        reasons = list(decision.reasons)
        if prediction.primary_features:
            reasons.append(
                "Most influential model features (association, not causation): "
                + ", ".join(name for name, _ in prediction.primary_features[:3])
                + "."
            )
        if decision.action == Action.WAIT:
            return TradeIdea(
                symbol=snapshot.symbol,
                action=Action.WAIT,
                confidence=decision.confidence,
                entry=None,
                stop=None,
                targets=(),
                requested_leverage=1,
                reasons=tuple(reasons),
                signal_expiry=expiry,
            )

        atr_distance = (snapshot.atr or 0.0) / snapshot.price
        stop_distance = max(0.006, snapshot.volatility * 1.2, atr_distance * 1.5)
        entry = snapshot.price
        if decision.action == Action.LONG:
            stop = entry * (1.0 - stop_distance)
            risk_unit = entry - stop
            targets = (
                entry + risk_unit * 1.5,
                entry + risk_unit * 2.0,
                entry + risk_unit * 3.0,
            )
        else:
            stop = entry * (1.0 + stop_distance)
            risk_unit = stop - entry
            targets = (
                entry - risk_unit * 1.5,
                entry - risk_unit * 2.0,
                entry - risk_unit * 3.0,
            )
        if decision.confidence >= 0.80 and snapshot.volatility < 0.025:
            leverage = 7
        elif decision.confidence >= 0.68 and snapshot.volatility < 0.04:
            leverage = 5
        else:
            leverage = 3
        return TradeIdea(
            symbol=snapshot.symbol,
            action=decision.action,
            confidence=decision.confidence,
            entry=entry,
            stop=stop,
            targets=targets,
            requested_leverage=leverage,
            reasons=tuple(reasons),
            signal_expiry=expiry,
        )
