"""Append-only model metadata registry."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class ModelMetadata:
    model_id: str
    model_type: str
    training_period: str
    calibration_period: str
    feature_version: str
    label_version: str
    hyperparameters: Mapping[str, object]
    metrics: Mapping[str, object]
    created_at: datetime
    code_data_configuration: Mapping[str, object]
    artifact_path: str
    tuning_trials: int = 0

    def __post_init__(self) -> None:
        if not self.model_id.strip() or not self.model_type.strip():
            raise ValueError("Model ID and type cannot be empty.")
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware.")
        object.__setattr__(self, "created_at", self.created_at.astimezone(timezone.utc))
        if self.tuning_trials < 0:
            raise ValueError("tuning_trials cannot be negative.")

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["created_at"] = self.created_at.isoformat()
        return payload

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> "ModelMetadata":
        return cls(
            model_id=str(payload["model_id"]),
            model_type=str(payload["model_type"]),
            training_period=str(payload["training_period"]),
            calibration_period=str(payload["calibration_period"]),
            feature_version=str(payload["feature_version"]),
            label_version=str(payload["label_version"]),
            hyperparameters=dict(payload.get("hyperparameters", {})),
            metrics=dict(payload.get("metrics", {})),
            created_at=datetime.fromisoformat(str(payload["created_at"])),
            code_data_configuration=dict(payload.get("code_data_configuration", {})),
            artifact_path=str(payload["artifact_path"]),
            tuning_trials=int(payload.get("tuning_trials", 0)),
        )


class ModelRegistry:
    """Small JSON registry that never silently replaces an existing model ID."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def list(self) -> tuple[ModelMetadata, ...]:
        if not self.path.exists():
            return ()
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError("Model registry must contain a JSON list.")
        return tuple(ModelMetadata.from_dict(item) for item in payload)

    def register(self, metadata: ModelMetadata) -> None:
        records = list(self.list())
        if any(item.model_id == metadata.model_id for item in records):
            raise FileExistsError(
                f"Model metadata {metadata.model_id!r} already exists; artifacts are append-only."
            )
        records.append(metadata)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(
            json.dumps([item.to_dict() for item in records], indent=2, sort_keys=True),
            encoding="utf-8",
        )
        temporary.replace(self.path)

    def get(self, model_id: str) -> ModelMetadata:
        for item in self.list():
            if item.model_id == model_id:
                return item
        raise KeyError(f"Model {model_id!r} is not registered.")

    def latest(self, model_type: str) -> ModelMetadata:
        matches = [item for item in self.list() if item.model_type == model_type]
        if not matches:
            raise KeyError(f"No registered model has type {model_type!r}.")
        return max(matches, key=lambda item: item.created_at)
