"""Versioned model persistence and compact inference audit hooks."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

import joblib

from .entry_model import EntryPolicyConfig, XGBoostEntryModel
from .exit_model import ExitPolicyConfig, XGBoostExitModel
from .registry import ModelMetadata, ModelRegistry


@dataclass(frozen=True)
class Phase3ModelBundle:
    bundle_id: str
    entry_model: XGBoostEntryModel
    exit_model: XGBoostExitModel
    entry_policy: EntryPolicyConfig = EntryPolicyConfig()
    exit_policy: ExitPolicyConfig = ExitPolicyConfig()


class ArtifactStore:
    """Directory-per-ID artifact store with explicit no-overwrite behavior."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def artifact_directory(self, model_id: str) -> Path:
        return self.root / model_id

    def save(
        self,
        model_id: str,
        payload: object,
        metadata: ModelMetadata,
        *,
        registry: ModelRegistry | None = None,
    ) -> Path:
        if metadata.model_id != model_id:
            raise ValueError("Artifact ID and metadata model_id must match.")
        directory = self.artifact_directory(model_id)
        if directory.exists():
            raise FileExistsError(
                f"Artifact {model_id!r} already exists and will not be overwritten."
            )
        directory.mkdir(parents=True, exist_ok=False)
        artifact_path = directory / "model.joblib"
        temporary = directory / "model.joblib.tmp"
        try:
            joblib.dump(payload, temporary, compress=3)
            temporary.replace(artifact_path)
            (directory / "metadata.json").write_text(
                json.dumps(metadata.to_dict(), indent=2, sort_keys=True),
                encoding="utf-8",
            )
            if registry is not None:
                registry.register(metadata)
        except Exception:
            if temporary.exists():
                temporary.unlink()
            raise
        return artifact_path.resolve()

    def load(self, model_id: str) -> object:
        path = self.artifact_directory(model_id) / "model.joblib"
        if not path.exists():
            raise FileNotFoundError(f"Model artifact {model_id!r} was not found.")
        return joblib.load(path)

    def load_bundle(self, model_id: str) -> Phase3ModelBundle:
        payload = self.load(model_id)
        if not isinstance(payload, Phase3ModelBundle):
            raise TypeError(f"Artifact {model_id!r} is not a Phase 3 model bundle.")
        return payload


def _json_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    return value


class InferenceAuditLog:
    """JSONL hook for future feature/probability/performance drift monitoring."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def record(self, payload: Mapping[str, object]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        enriched = {
            "logged_at": datetime.now(timezone.utc).isoformat(),
            **{str(key): _json_value(value) for key, value in payload.items()},
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(enriched, sort_keys=True) + "\n")

    __call__ = record
