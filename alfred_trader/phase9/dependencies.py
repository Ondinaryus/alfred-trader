"""Explicit, versioned shadow-only Exit Brain loading. No latest-model fallback."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable


def configured_exit_brain() -> tuple[Callable | None, str, str | None]:
    """Load only the exact research bundle explicitly selected for Phase 9.

    Never interpret the presence of an artifact as promotion or permission to
    attach a different Phase 10 evidence window.
    """
    bundle_id = os.environ.get("ALFRED_PHASE9_EXIT_BUNDLE_ID", "").strip()
    if not bundle_id:
        return None, "UNAVAILABLE", "ALFRED_PHASE9_EXIT_BUNDLE_ID is not configured."
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", bundle_id):
        return None, "UNAVAILABLE", "Invalid Phase 9 bundle ID."
    root = Path(os.environ.get("ALFRED_PHASE9_ARTIFACTS", "artifacts/phase3"))
    try:
        from alfred_trader.ml.artifacts import ArtifactStore
        from alfred_trader.ml.exit_model import AdaptiveExitBrain

        bundle = ArtifactStore(root / "models").load_bundle(bundle_id)
        if bundle.bundle_id != bundle_id or not bundle.exit_model.model_id:
            raise ValueError("Bundle ID or Exit Model version does not match the configured ID.")
        brain = AdaptiveExitBrain(
            bundle.exit_model, config=bundle.exit_policy,
            current_entry_probability_provider=bundle.entry_model.current_direction_probability,
        )
        return brain, bundle.exit_model.model_id, None
    except Exception as exc:
        # An artifact is a local, explicitly selected research input, not an
        # instruction source. Never substitute another version after failure.
        return None, "UNAVAILABLE", f"Configured Exit Brain {bundle_id} could not load: {type(exc).__name__}: {exc}"
