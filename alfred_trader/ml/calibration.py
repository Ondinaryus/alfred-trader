"""Chronological probability calibration with explicit provenance."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Sequence

import numpy as np
from sklearn.linear_model import LogisticRegression


def _logit(values: np.ndarray) -> np.ndarray:
    clipped = np.clip(values.astype(float), 1e-6, 1.0 - 1e-6)
    return np.log(clipped / (1.0 - clipped)).reshape(-1, 1)


@dataclass
class SigmoidCalibrator:
    """Platt-style sigmoid fit only on a declared chronological calibration set."""

    method: str = "sigmoid_platt"
    fitted_start: datetime | None = None
    fitted_end: datetime | None = None
    fitted_timestamps: tuple[datetime, ...] = ()
    sample_count: int = 0
    _model: LogisticRegression | None = field(default=None, repr=False)
    _constant_probability: float | None = field(default=None, repr=False)

    def fit(
        self,
        raw_probabilities: Sequence[float],
        labels: Sequence[int | float],
        timestamps: Sequence[datetime],
    ) -> "SigmoidCalibrator":
        if not raw_probabilities or len(raw_probabilities) != len(labels):
            raise ValueError("Calibration probabilities and labels must be non-empty and aligned.")
        if len(timestamps) != len(labels):
            raise ValueError("Calibration timestamps must align with labels.")
        normalized: list[datetime] = []
        for timestamp in timestamps:
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError("Calibration timestamps must be timezone-aware.")
            normalized.append(timestamp.astimezone(timezone.utc))
        if any(later < earlier for earlier, later in zip(normalized, normalized[1:])):
            raise ValueError("Calibration samples must be chronological and never shuffled.")

        probabilities = np.asarray(raw_probabilities, dtype=float)
        targets = np.asarray(labels, dtype=int)
        if np.any(~np.isfinite(probabilities)) or np.any(
            (probabilities < 0) | (probabilities > 1)
        ):
            raise ValueError("Raw calibration probabilities must be finite within [0, 1].")
        if not set(np.unique(targets)).issubset({0, 1}):
            raise ValueError("Calibration labels must be binary.")

        self.fitted_timestamps = tuple(normalized)
        self.fitted_start = normalized[0]
        self.fitted_end = normalized[-1]
        self.sample_count = len(targets)
        if len(np.unique(targets)) < 2:
            # Laplace smoothing is explicit and safe for a degenerate small set.
            self._constant_probability = float((targets.sum() + 1) / (len(targets) + 2))
            self._model = None
        else:
            model = LogisticRegression(
                C=1.0,
                solver="lbfgs",
                max_iter=1_000,
                random_state=42,
            )
            model.fit(_logit(probabilities), targets)
            self._model = model
            self._constant_probability = None
        return self

    @property
    def fitted(self) -> bool:
        return self.sample_count > 0 and (
            self._model is not None or self._constant_probability is not None
        )

    def predict(self, raw_probabilities: Iterable[float]) -> np.ndarray:
        if not self.fitted:
            raise RuntimeError("Probability calibrator has not been fitted.")
        values = np.asarray(list(raw_probabilities), dtype=float)
        if np.any(~np.isfinite(values)) or np.any((values < 0) | (values > 1)):
            raise ValueError("Raw probabilities must be finite within [0, 1].")
        if self._constant_probability is not None:
            calibrated = np.full(len(values), self._constant_probability, dtype=float)
        else:
            assert self._model is not None
            calibrated = self._model.predict_proba(_logit(values))[:, 1]
        return np.clip(calibrated, 0.0, 1.0)

    def to_metadata(self) -> dict[str, object]:
        return {
            "method": self.method,
            "sample_count": self.sample_count,
            "fitted_start": self.fitted_start.isoformat() if self.fitted_start else None,
            "fitted_end": self.fitted_end.isoformat() if self.fitted_end else None,
            "constant_probability": self._constant_probability,
        }
