"""Prediction and exit-quality metrics kept separate from trading PnL."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from statistics import fmean
from typing import Mapping, Sequence

import numpy as np
from sklearn.metrics import (
    accuracy_score,
    brier_score_loss,
    f1_score,
    log_loss,
    mean_absolute_error,
    precision_score,
    recall_score,
)


@dataclass(frozen=True)
class ClassificationMetrics:
    sample_count: int
    positive_rate: float
    brier_score: float
    log_loss: float
    expected_calibration_error: float
    accuracy: float
    precision: float
    recall: float
    f1: float

    def to_dict(self) -> dict[str, float | int]:
        return asdict(self)


@dataclass(frozen=True)
class RegressionMetrics:
    sample_count: int
    mean_absolute_error: float
    mean_error: float

    def to_dict(self) -> dict[str, float | int]:
        return asdict(self)


def expected_calibration_error(
    labels: Sequence[int | float], probabilities: Sequence[float], *, bins: int = 10
) -> float:
    if bins <= 0:
        raise ValueError("bins must be positive.")
    targets = np.asarray(labels, dtype=float)
    predicted = np.asarray(probabilities, dtype=float)
    if len(targets) == 0 or len(targets) != len(predicted):
        raise ValueError("Labels and probabilities must be non-empty and aligned.")
    boundaries = np.linspace(0.0, 1.0, bins + 1)
    error = 0.0
    for index in range(bins):
        lower, upper = boundaries[index], boundaries[index + 1]
        mask = (predicted >= lower) & (
            predicted <= upper if index == bins - 1 else predicted < upper
        )
        if not np.any(mask):
            continue
        error += float(mask.mean()) * abs(
            float(predicted[mask].mean()) - float(targets[mask].mean())
        )
    return error


def classification_metrics(
    labels: Sequence[int | float],
    probabilities: Sequence[float],
    *,
    threshold: float = 0.5,
) -> ClassificationMetrics:
    targets = np.asarray(labels, dtype=int)
    predicted = np.asarray(probabilities, dtype=float)
    if len(targets) == 0 or len(targets) != len(predicted):
        raise ValueError("Labels and probabilities must be non-empty and aligned.")
    if np.any(~np.isfinite(predicted)) or np.any((predicted < 0) | (predicted > 1)):
        raise ValueError("Probabilities must be finite within [0, 1].")
    classes = (predicted >= threshold).astype(int)
    return ClassificationMetrics(
        sample_count=len(targets),
        positive_rate=float(targets.mean()),
        brier_score=float(brier_score_loss(targets, predicted)),
        log_loss=float(log_loss(targets, predicted, labels=[0, 1])),
        expected_calibration_error=expected_calibration_error(targets, predicted),
        accuracy=float(accuracy_score(targets, classes)),
        precision=float(precision_score(targets, classes, zero_division=0)),
        recall=float(recall_score(targets, classes, zero_division=0)),
        f1=float(f1_score(targets, classes, zero_division=0)),
    )


def regression_metrics(
    labels: Sequence[float], predictions: Sequence[float]
) -> RegressionMetrics:
    actual = np.asarray(labels, dtype=float)
    predicted = np.asarray(predictions, dtype=float)
    if len(actual) == 0 or len(actual) != len(predicted):
        raise ValueError("Regression labels and predictions must be non-empty and aligned.")
    if np.any(~np.isfinite(actual)) or np.any(~np.isfinite(predicted)):
        raise ValueError("Regression values must be finite.")
    return RegressionMetrics(
        sample_count=len(actual),
        mean_absolute_error=float(mean_absolute_error(actual, predicted)),
        mean_error=float(fmean(predicted - actual)),
    )


def mfe_capture_ratio(realized_pnl: float, mfe: float) -> float | None:
    """Return realized PnL divided by MFE; negative capture is not hidden."""

    if not math.isfinite(realized_pnl) or not math.isfinite(mfe):
        raise ValueError("PnL and MFE must be finite.")
    if mfe <= 0:
        return None
    return realized_pnl / mfe


def profit_giveback(realized_pnl: float, mfe: float) -> float:
    """Return peak favorable PnL not retained at exit.

    A trade with no positive MFE has no profit to give back and returns zero.
    A trade that was profitable intratrade but closed at a loss can give back
    more than 100% of its MFE; that negative outcome is intentionally visible.
    """

    if not math.isfinite(realized_pnl) or not math.isfinite(mfe):
        raise ValueError("PnL and MFE must be finite.")
    return max(0.0, mfe - realized_pnl) if mfe > 0 else 0.0


def exit_efficiency(
    actual_directional_return: float, best_post_decision_directional_return: float
) -> float | None:
    """Post-trade diagnostic; never a decision-time feature.

    The denominator must be computed only after the trade from a separately
    declared diagnostic horizon. Negative scores remain negative.
    """

    if not math.isfinite(actual_directional_return) or not math.isfinite(
        best_post_decision_directional_return
    ):
        raise ValueError("Exit-efficiency inputs must be finite.")
    if best_post_decision_directional_return <= 0:
        return None
    return actual_directional_return / best_post_decision_directional_return


def feature_distribution_summary(
    rows: Sequence[Mapping[str, float]], feature_names: Sequence[str]
) -> dict[str, dict[str, float]]:
    """Compact training/inference distribution hooks for later drift monitoring."""

    if not rows:
        raise ValueError("Feature distribution summary requires rows.")
    result: dict[str, dict[str, float]] = {}
    for name in feature_names:
        values = np.asarray([float(row[name]) for row in rows], dtype=float)
        if np.any(~np.isfinite(values)):
            raise ValueError(f"Feature {name} contains non-finite values.")
        result[name] = {
            "min": float(values.min()),
            "max": float(values.max()),
            "mean": float(values.mean()),
            "std": float(values.std()),
        }
    return result
