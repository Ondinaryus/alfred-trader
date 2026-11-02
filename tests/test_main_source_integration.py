"""Versioned source-only integration boundaries, not runtime authorization."""
from dataclasses import asdict
from pathlib import Path

from alfred_trader.evolution.config import EvolutionConfig, PROTECTED_CONSTITUTION
from alfred_trader.evolution.training_contracts import TrainingSafetyStatus
from alfred_trader.ml.sampled_entry_labels import PILOT_POLICY

ROOT = Path(__file__).resolve().parents[1]


def test_source_candidate_does_not_install_deferred_workflows_or_prototypes():
    for name in (
        "prototypes", "alfred_trader/offline_export",
        "alfred_trader/evolution/authorization_verifier.py",
        "alfred_trader/evolution/authorization_memory.py",
        "alfred_trader/evolution/execution_scaffold.py",
        "alfred_trader/evolution/execution_artifacts.py",
    ):
        assert not (ROOT / name).exists(), name


def test_source_availability_is_not_autonomy_or_training_approval():
    config = asdict(EvolutionConfig())
    assert all(value is False for key, value in config.items() if key.startswith("automatic_"))
    assert PROTECTED_CONSTITUTION.live_trading_enabled is False
    assert PROTECTED_CONSTITUTION.withdrawals_permitted is False
    assert PROTECTED_CONSTITUTION.risk_engine_final_veto is True
    assert set(TrainingSafetyStatus) == {
        TrainingSafetyStatus.NOT_READY, TrainingSafetyStatus.READY_FOR_AUTHORIZATION}
    assert PILOT_POLICY.data_use == "LABEL_ONLY"


def test_documented_source_groups_are_complete_and_explicitly_scoped():
    text = (ROOT / "docs/MAIN_SOURCE_INTEGRATION_V1.md").read_text(encoding="utf-8")
    for name in ("Pipeline repairs", "Phase 9 shadow accounting",
                 "Phase 10 lifecycle/performance", "Dashboard", "Entry/provenance",
                 "Offline Evolution V2 research", "NOT_GRANTED", "98 historical prototype"):
        assert name in text
    assert "publication-immutable-legacy-evidence-v1" in text
