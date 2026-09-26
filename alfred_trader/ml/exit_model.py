"""Supervised remaining-opportunity model plus a deterministic action policy."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Mapping, Protocol, Sequence

import numpy as np
from xgboost import XGBClassifier, XGBRegressor

from ..domain import MarketData, MarketSnapshot
from ..position import (
    PositionAction,
    PositionDecision,
    PositionState,
    atr_trailing_stop,
)
from .calibration import SigmoidCalibrator
from .datasets import MLRow
from .entry_model import _ConstantBinaryModel, _fit_binary_model
from .evaluation import (
    ClassificationMetrics,
    RegressionMetrics,
    classification_metrics,
    feature_distribution_summary,
    regression_metrics,
)
from .features import (
    EXIT_FEATURE_NAMES,
    EXIT_FEATURE_VERSION,
    exit_features_from_state,
    ordered_feature_vector,
)


@dataclass(frozen=True)
class ExitModelConfig:
    n_estimators: int = 120
    max_depth: int = 3
    learning_rate: float = 0.05
    subsample: float = 0.80
    colsample_bytree: float = 0.80
    random_state: int = 42
    n_jobs: int = 2

    def classifier_config(self):
        from .entry_model import EntryModelConfig

        return EntryModelConfig(**asdict(self))

    def regression_params(self) -> dict[str, object]:
        return {
            **asdict(self),
            "objective": "reg:squarederror",
            "eval_metric": "mae",
            "tree_method": "hist",
            "verbosity": 0,
        }


@dataclass(frozen=True)
class ExitPolicyConfig:
    full_exit_return: float = -0.001
    full_exit_retracement_probability: float = 0.60
    full_exit_max_continuation_probability: float = 0.45
    partial_retracement_probability: float = 0.55
    partial_fraction: float = 0.40
    reduce_fraction: float = 0.25
    move_stop_min_r: float = 1.0
    move_stop_retracement_probability: float = 0.50
    trail_min_r: float = 1.5
    trail_min_continuation_probability: float = 0.55
    atr_trailing_multiplier: float = 2.0
    maximum_uncertainty: float = 0.95
    maximum_ood_fraction: float = 0.35


@dataclass(frozen=True)
class ExitPrediction:
    raw_continuation_probability: float
    raw_retracement_probability: float
    continuation_probability: float
    retracement_probability: float
    expected_remaining_return: float
    uncertainty: float
    ood_fraction: float
    model_version: str
    feature_version: str
    primary_features: tuple[tuple[str, float], ...]


class ExitModelAdapter(Protocol):
    model_id: str
    feature_version: str

    def predict_features(self, features: Mapping[str, float]) -> ExitPrediction: ...


@dataclass
class XGBoostExitModel:
    model_id: str
    label_version: str
    config: ExitModelConfig = field(default_factory=ExitModelConfig)
    feature_version: str = EXIT_FEATURE_VERSION
    feature_names: tuple[str, ...] = EXIT_FEATURE_NAMES
    continuation_model: XGBClassifier | _ConstantBinaryModel | None = field(default=None, repr=False)
    retracement_model: XGBClassifier | _ConstantBinaryModel | None = field(default=None, repr=False)
    return_model: XGBRegressor | None = field(default=None, repr=False)
    continuation_calibrator: SigmoidCalibrator = field(default_factory=SigmoidCalibrator)
    retracement_calibrator: SigmoidCalibrator = field(default_factory=SigmoidCalibrator)
    training_distribution: Mapping[str, Mapping[str, float]] = field(default_factory=dict)

    def fit(
        self,
        training_rows: Sequence[MLRow],
        calibration_rows: Sequence[MLRow],
    ) -> "XGBoostExitModel":
        if not training_rows or not calibration_rows:
            raise ValueError("Exit training and calibration rows are both required.")
        self._validate_rows(training_rows)
        self._validate_rows(calibration_rows)
        train_x = np.asarray(
            [ordered_feature_vector(row.features, self.feature_names) for row in training_rows]
        )
        continuation_y = np.asarray(
            [int(row.labels["favorable_continuation"]) for row in training_rows]
        )
        retracement_y = np.asarray(
            [int(row.labels["material_retracement"]) for row in training_rows]
        )
        return_y = np.asarray(
            [row.labels["future_return_from_current_price"] for row in training_rows]
        )
        classifier_config = self.config.classifier_config()
        self.continuation_model = _fit_binary_model(
            train_x, continuation_y, classifier_config
        )
        self.retracement_model = _fit_binary_model(
            train_x, retracement_y, classifier_config
        )
        self.return_model = XGBRegressor(**self.config.regression_params())
        self.return_model.fit(train_x, return_y)

        calibration_x = np.asarray(
            [ordered_feature_vector(row.features, self.feature_names) for row in calibration_rows]
        )
        raw_continuation = self.continuation_model.predict_proba(calibration_x)[:, 1]
        raw_retracement = self.retracement_model.predict_proba(calibration_x)[:, 1]
        timestamps = [row.timestamp for row in calibration_rows]
        self.continuation_calibrator.fit(
            raw_continuation.tolist(),
            [row.labels["favorable_continuation"] for row in calibration_rows],
            timestamps,
        )
        self.retracement_calibrator.fit(
            raw_retracement.tolist(),
            [row.labels["material_retracement"] for row in calibration_rows],
            timestamps,
        )
        self.training_distribution = feature_distribution_summary(
            [row.features for row in training_rows], self.feature_names
        )
        return self

    def _validate_rows(self, rows: Sequence[MLRow]) -> None:
        if any(row.row_kind != "EXIT" for row in rows):
            raise ValueError("Exit models can train only on EXIT rows.")
        if any(row.feature_version != self.feature_version for row in rows):
            raise ValueError("Exit feature version mismatch.")
        if any(row.label_version != self.label_version for row in rows):
            raise ValueError("Exit label version mismatch.")
        if any(later.timestamp < earlier.timestamp for earlier, later in zip(rows, rows[1:])):
            raise ValueError("Exit model rows must remain chronological.")

    @property
    def fitted(self) -> bool:
        return (
            self.continuation_model is not None
            and self.retracement_model is not None
            and self.return_model is not None
            and self.continuation_calibrator.fitted
            and self.retracement_calibrator.fitted
        )

    def _importance(self) -> tuple[tuple[str, float], ...]:
        assert self.continuation_model is not None
        assert self.retracement_model is not None
        assert self.return_model is not None
        values = (
            np.asarray(self.continuation_model.feature_importances_, dtype=float)
            + np.asarray(self.retracement_model.feature_importances_, dtype=float)
            + np.asarray(self.return_model.feature_importances_, dtype=float)
        ) / 3.0
        ranked = sorted(zip(self.feature_names, values.tolist()), key=lambda item: item[1], reverse=True)
        return tuple((name, float(value)) for name, value in ranked[:5])

    def _ood_fraction(self, features: Mapping[str, float]) -> float:
        outside = sum(
            float(features[name]) < self.training_distribution[name]["min"]
            or float(features[name]) > self.training_distribution[name]["max"]
            for name in self.feature_names
        )
        return outside / len(self.feature_names)

    def predict_features(self, features: Mapping[str, float]) -> ExitPrediction:
        if not self.fitted:
            raise RuntimeError("Exit model has not been trained and calibrated.")
        assert self.continuation_model is not None
        assert self.retracement_model is not None
        assert self.return_model is not None
        vector = np.asarray([ordered_feature_vector(features, self.feature_names)])
        raw_continuation = float(self.continuation_model.predict_proba(vector)[0, 1])
        raw_retracement = float(self.retracement_model.predict_proba(vector)[0, 1])
        continuation = float(
            self.continuation_calibrator.predict([raw_continuation])[0]
        )
        retracement = float(
            self.retracement_calibrator.predict([raw_retracement])[0]
        )
        expected_return = float(self.return_model.predict(vector)[0])
        uncertainty = (
            4.0 * continuation * (1.0 - continuation)
            + 4.0 * retracement * (1.0 - retracement)
        ) / 2.0
        return ExitPrediction(
            raw_continuation_probability=raw_continuation,
            raw_retracement_probability=raw_retracement,
            continuation_probability=continuation,
            retracement_probability=retracement,
            expected_remaining_return=expected_return,
            uncertainty=uncertainty,
            ood_fraction=self._ood_fraction(features),
            model_version=self.model_id,
            feature_version=self.feature_version,
            primary_features=self._importance(),
        )

    def evaluate(
        self, rows: Sequence[MLRow]
    ) -> dict[str, ClassificationMetrics | RegressionMetrics]:
        self._validate_rows(rows)
        predictions = [self.predict_features(row.features) for row in rows]
        return {
            "continuation": classification_metrics(
                [row.labels["favorable_continuation"] for row in rows],
                [item.continuation_probability for item in predictions],
            ),
            "retracement": classification_metrics(
                [row.labels["material_retracement"] for row in rows],
                [item.retracement_probability for item in predictions],
            ),
            "remaining_return": regression_metrics(
                [row.labels["future_return_from_current_price"] for row in rows],
                [item.expected_remaining_return for item in predictions],
            ),
        }


class AdaptiveExitBrain:
    """Convert remaining-opportunity estimates into one constrained action."""

    def __init__(
        self,
        model: ExitModelAdapter,
        *,
        config: ExitPolicyConfig = ExitPolicyConfig(),
        current_entry_probability_provider=None,
        audit_logger=None,
    ) -> None:
        self.model = model
        self.config = config
        self.current_entry_probability_provider = current_entry_probability_provider
        self.audit_logger = audit_logger

    def __call__(
        self,
        state: PositionState,
        data: MarketData,
        snapshot: MarketSnapshot,
    ) -> PositionDecision:
        entry_probability = (
            state.current_confidence
            if self.current_entry_probability_provider is None
            else self.current_entry_probability_provider(snapshot)
        )
        features = exit_features_from_state(
            state, data, current_entry_probability=entry_probability
        )
        prediction = self.model.predict_features(features)
        decision = self._policy_decision(state, snapshot, prediction)
        if self.audit_logger is not None:
            self.audit_logger(
                {
                    "timestamp": decision.timestamp.isoformat(),
                    "trade_id": state.trade_id,
                    "symbol": state.symbol,
                    "brain": "POSITION",
                    "action": decision.action.value,
                    "model_version": decision.model_version,
                    "feature_version": decision.feature_version,
                    "continuation_probability": decision.continuation_probability,
                    "retracement_probability": decision.retracement_probability,
                    "expected_remaining_return": decision.expected_remaining_return,
                    "uncertainty": prediction.uncertainty,
                    "ood_fraction": prediction.ood_fraction,
                    "feature_values": features,
                    "reasons": decision.human_readable_reasons,
                }
            )
        return decision

    def _decision(
        self,
        state: PositionState,
        prediction: ExitPrediction,
        action: PositionAction,
        *,
        confidence: float,
        codes: tuple[str, ...],
        reasons: tuple[str, ...],
        close_fraction: float = 0.0,
        new_stop: float | None = None,
    ) -> PositionDecision:
        return PositionDecision(
            action=action,
            confidence=max(0.0, min(1.0, confidence)),
            close_fraction=close_fraction,
            new_stop=new_stop,
            reason_codes=codes,
            human_readable_reasons=reasons,
            timestamp=state.last_evaluation_time,
            model_version=prediction.model_version,
            feature_version=prediction.feature_version,
            continuation_probability=prediction.continuation_probability,
            retracement_probability=prediction.retracement_probability,
            expected_remaining_return=prediction.expected_remaining_return,
            uncertainty=prediction.uncertainty,
            primary_features=prediction.primary_features,
        )

    def _policy_decision(
        self,
        state: PositionState,
        snapshot: MarketSnapshot,
        prediction: ExitPrediction,
    ) -> PositionDecision:
        config = self.config
        continuation = prediction.continuation_probability
        retracement = prediction.retracement_probability
        remaining_return = prediction.expected_remaining_return
        prefix = (
            f"Continuation {continuation:.1%}; retracement {retracement:.1%}; "
            f"expected remaining return {remaining_return:.2%}."
        )

        if (
            prediction.ood_fraction > config.maximum_ood_fraction
            or prediction.uncertainty > config.maximum_uncertainty
        ):
            return self._decision(
                state,
                prediction,
                PositionAction.HOLD,
                confidence=1.0 - prediction.uncertainty,
                codes=("MODEL_ABSTENTION",),
                reasons=(prefix, "Model reliability is insufficient; no discretionary risk increase is allowed."),
            )

        if (
            remaining_return <= config.full_exit_return
            and retracement >= config.full_exit_retracement_probability
            and continuation <= config.full_exit_max_continuation_probability
        ):
            return self._decision(
                state,
                prediction,
                PositionAction.EXIT_FULL,
                confidence=max(retracement, 1.0 - continuation),
                close_fraction=1.0,
                codes=("NEGATIVE_REMAINING_EDGE", "HIGH_RETRACEMENT_RISK"),
                reasons=(prefix, "Remaining expected opportunity is negative and reversal risk dominates."),
            )

        if (
            state.unrealized_pnl > 0
            and state.remaining_position_size / state.position_size > 0.60
            and remaining_return <= 0
            and retracement >= config.partial_retracement_probability
        ):
            return self._decision(
                state,
                prediction,
                PositionAction.TAKE_PARTIAL_PROFIT,
                confidence=retracement,
                close_fraction=config.partial_fraction,
                codes=("WEAKENING_EDGE", "PROFIT_PROTECTION"),
                reasons=(prefix, "The position is profitable, but remaining edge weakened; reduce exposure without closing all of it."),
            )

        if (
            state.unrealized_pnl <= 0
            and state.remaining_position_size / state.position_size > 0.50
            and remaining_return <= config.full_exit_return
            and retracement >= config.full_exit_retracement_probability
        ):
            return self._decision(
                state,
                prediction,
                PositionAction.REDUCE_POSITION,
                confidence=retracement,
                close_fraction=config.reduce_fraction,
                codes=("ADVERSE_FORWARD_FORECAST", "RISK_REDUCTION"),
                reasons=(prefix, "Risk is reduced because the forward forecast deteriorated, not merely because current PnL is negative."),
            )

        if (
            state.current_r >= config.trail_min_r
            and continuation >= config.trail_min_continuation_probability
            and remaining_return > 0
        ):
            trailing = atr_trailing_stop(
                state,
                atr=snapshot.atr or 0.0,
                multiplier=config.atr_trailing_multiplier,
            )
            if trailing is not None:
                return self._decision(
                    state,
                    prediction,
                    PositionAction.TRAIL_STOP,
                    confidence=continuation,
                    new_stop=trailing,
                    codes=("POSITIVE_CONTINUATION", "ATR_PROFIT_TRAIL"),
                    reasons=(prefix, "Continuation remains positive; a deterministic ATR trail protects accrued profit."),
                )

        if (
            state.current_r >= config.move_stop_min_r
            and retracement >= config.move_stop_retracement_probability
        ):
            if state.direction.value == "LONG":
                candidate = max(
                    state.current_stop,
                    state.entry_price + 0.25 * (state.current_price - state.entry_price),
                )
                candidate = min(candidate, state.current_price - 1e-12)
                moved = candidate > state.current_stop
            else:
                candidate = min(
                    state.current_stop,
                    state.entry_price - 0.25 * (state.entry_price - state.current_price),
                )
                candidate = max(candidate, state.current_price + 1e-12)
                moved = candidate < state.current_stop
            if moved:
                return self._decision(
                    state,
                    prediction,
                    PositionAction.MOVE_STOP,
                    confidence=retracement,
                    new_stop=candidate,
                    codes=("RISING_RETRACEMENT_RISK", "LOCK_PARTIAL_R"),
                    reasons=(prefix, "The deterministic stop rule locks part of the favorable move without widening risk."),
                )

        return self._decision(
            state,
            prediction,
            PositionAction.HOLD,
            confidence=max(continuation, 1.0 - retracement),
            codes=("REMAINING_EDGE_ACCEPTABLE",),
            reasons=(prefix, "Current evidence does not justify changing exposure."),
        )
