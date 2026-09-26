"""Idempotent seeding of permanent Phase 3 memory and safe demonstrations."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from .audit import persist_hypothesis
from .experiments import ExperimentService
from .gates import PromotionGateEngine
from .memory import EvolutionMemory
from .models import (
    AuditActor,
    CandidateArtifact,
    CandidateArtifactType,
    CandidateStatus,
    ChangeLevel,
    Experiment,
    ExperimentManifest,
    ExperimentResult,
    ExperimentStatus,
    GateDefinition,
    GateType,
    Hypothesis,
    HypothesisStatus,
    PromotionDecisionType,
    PromotionGateSet,
    utc_now,
)
from .observations import (
    PHASE3_LOW_ENTRY_RECALL_ID,
    PHASE3_PERPETUAL_MECHANICS_MISSING_ID,
    seed_phase3_observations,
)
from .registry import ComponentRegistry


PHASE3_HISTORICAL_EXPERIMENT_ID = "PHASE3-HISTORICAL-20260921"
FOUNDATION_HYPOTHESIS_ID = "H-0001"
FOUNDATION_EXPERIMENT_ID = "E-0001"
FOUNDATION_GATE_SET_ID = "GS-0001"
DEMO_HYPOTHESIS_ID = "H-DEMO-0001"
DEMO_EXPERIMENT_ID = "E-DEMO-0001"
DEMO_GATE_SET_ID = "GS-DEMO-0001"
DEMO_CANDIDATE_ID = "C-DEMO-0001"


def _exists(getter, identifier: str) -> bool:
    try:
        getter(identifier)
        return True
    except KeyError:
        return False


def seed_foundation_experiment(memory: EvolutionMemory) -> bool:
    """Create the real planned E-0001 record without implementing Phase 4."""

    changed = False
    if not _exists(memory.get_hypothesis, FOUNDATION_HYPOTHESIS_ID):
        persist_hypothesis(
            memory,
            Hypothesis(
                hypothesis_id=FOUNDATION_HYPOTHESIS_ID,
                created_at=utc_now(),
                statement=(
                    "Adding point-in-time perpetual funding and mark-price accounting "
                    "may improve simulation realism."
                ),
                motivation=(
                    "Phase 3 explicitly reports funding, mark price, borrow, and perpetual "
                    "mechanics as unmodeled. This hypothesis does not claim profitability."
                ),
                source_observation_ids=(PHASE3_PERPETUAL_MECHANICS_MISSING_ID,),
                source_research_ids=(),
                target_component="BACKTEST_DATA / DERIVATIVES_FOUNDATION",
                expected_effect="More faithful perpetual cost and execution accounting.",
                risk="Incorrect timestamp alignment could introduce leakage or false costs.",
                primary_metrics=("funding_reconciliation", "point_in_time_integrity"),
                secondary_metrics=("net_return_difference", "short_cost_attribution"),
                status=HypothesisStatus.PLANNED,
                priority_score=91.0,
            ),
            actor=AuditActor.SYSTEM,
            reason="Seeded from the permanent documented Phase 3 limitation.",
        )
        changed = True
    if not _exists(memory.get_experiment, FOUNDATION_EXPERIMENT_ID):
        experiment = Experiment(
            experiment_id=FOUNDATION_EXPERIMENT_ID,
            hypothesis_id=FOUNDATION_HYPOTHESIS_ID,
            created_at=utc_now(),
            target_component="BACKTEST_DATA / DERIVATIVES_FOUNDATION",
            baseline_version="baseline-a-v1-fixed-entry-fixed-sl-tp123",
            candidate_version="perpetual-accounting-foundation-v1-planned",
            status=ExperimentStatus.PLANNED,
            symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT"),
            timeframes=("15m",),
            train_period="TO_BE_PREREGISTERED",
            calibration_period="TO_BE_PREREGISTERED",
            validation_period="TO_BE_PREREGISTERED",
            untouched_test_period="TO_BE_PREREGISTERED_AND_UNSEEN",
            feature_version="NOT_IMPLEMENTED",
            label_version="NOT_APPLICABLE_YET",
            model_version="NOT_BUILT",
            configuration={"scope": "funding_and_mark_price_accounting_only"},
            primary_metrics=("funding_reconciliation", "point_in_time_integrity"),
            secondary_metrics=("net_return_difference", "short_cost_attribution"),
            promotion_gate_set_id=FOUNDATION_GATE_SET_ID,
            created_by=AuditActor.SYSTEM.value,
            change_level=ChangeLevel.LEVEL_B_SANDBOX_EXPERIMENT,
        )
        ExperimentService(memory).create(experiment, actor=AuditActor.SYSTEM)
        changed = True
    if not _exists(memory.get_gate_set, FOUNDATION_GATE_SET_ID):
        PromotionGateEngine(memory).create(
            PromotionGateSet(
                gate_set_id=FOUNDATION_GATE_SET_ID,
                experiment_id=FOUNDATION_EXPERIMENT_ID,
                created_at=utc_now(),
                gates=(
                    GateDefinition("G-PT-001", "Point-in-time integrity", GateType.MUST_PASS, "point_in_time_integrity", True, "No future funding or mark value reaches a historical decision."),
                    GateDefinition("G-REC-001", "Funding reconciliation", GateType.MUST_PASS, "funding_reconciliation", True, "Funding cash-flow journal reconciles exactly."),
                    GateDefinition("G-DD-001", "Drawdown safety", GateType.RELATIVE_TO_BASELINE, "max_drawdown_improvement", 0.0, "Candidate may not weaken declared drawdown behavior."),
                ),
            )
        )
        changed = True
    return changed


def register_phase3_research_baselines(
    memory: EvolutionMemory,
    artifact_root: str | Path = "artifacts/phase3",
) -> int:
    """Reference existing immutable artifacts without changing their registry/files."""

    registry_path = Path(artifact_root) / "registry.json"
    if not registry_path.exists():
        return 0
    payload = json.loads(registry_path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError("Phase 3 model registry must contain a list.")
    type_map = {
        "xgboost_entry_brain": CandidateArtifactType.ENTRY_MODEL,
        "xgboost_exit_brain": CandidateArtifactType.EXIT_MODEL,
        "phase3_entry_exit_bundle": CandidateArtifactType.MODEL_BUNDLE,
    }
    service = ComponentRegistry(memory)
    inserted = 0
    for raw in payload:
        if not isinstance(raw, Mapping):
            continue
        model_id = str(raw.get("model_id", ""))
        component = type_map.get(str(raw.get("model_type", "")))
        if not model_id or component is None or _exists(memory.get_candidate, model_id):
            continue
        service.register(
            CandidateArtifact(
                candidate_id=model_id,
                component_type=component,
                version=model_id,
                parent_champion_version=None,
                experiment_id=PHASE3_HISTORICAL_EXPERIMENT_ID,
                artifact_location=str(raw.get("artifact_path", "")),
                configuration={
                    "historical_metadata": dict(raw),
                    "conclusion": "No Challenger B or C earned promotion.",
                },
                created_at=datetime.fromisoformat(str(raw["created_at"])),
                status=CandidateStatus.RESEARCH_BASELINE,
            ),
            actor=AuditActor.SYSTEM,
            historical_reference=True,
        )
        inserted += 1
    return inserted


def run_demonstration_only_flow(memory: EvolutionMemory) -> bool:
    """Persist a predetermined failing gate flow, separate from real evidence."""

    changed = False
    if not _exists(memory.get_hypothesis, DEMO_HYPOTHESIS_ID):
        persist_hypothesis(
            memory,
            Hypothesis(
                hypothesis_id=DEMO_HYPOTHESIS_ID,
                created_at=utc_now(),
                statement="A synthetic calibration-policy candidate may pass declared gates.",
                motivation="DEMONSTRATION_ONLY: exercise registry and rejection mechanics.",
                source_observation_ids=(PHASE3_LOW_ENTRY_RECALL_ID,),
                source_research_ids=(),
                target_component="CALIBRATION_POLICY",
                expected_effect="No real trading effect; predetermined demonstration only.",
                risk="Could be mistaken for real evidence if not clearly labeled.",
                primary_metrics=("unit_tests_pass", "profit_factor"),
                secondary_metrics=("max_drawdown",),
            ),
            actor=AuditActor.SYSTEM,
            reason="DEMONSTRATION_ONLY hypothesis created for deterministic mechanics test.",
        )
        changed = True
    manifest = ExperimentManifest(
        hypothesis_id=DEMO_HYPOTHESIS_ID,
        candidate_concept="DEMONSTRATION_ONLY synthetic calibration policy",
        baseline_version="synthetic-reference-v1",
        data_periods={
            "train": "SYNTHETIC",
            "calibration": "SYNTHETIC",
            "validation": "SYNTHETIC",
            "untouched_test": "SYNTHETIC_PREDETERMINED",
        },
        symbols=("DEMO",),
        timeframes=("15m",),
        feature_version="synthetic-features-v1",
        label_version="synthetic-labels-v1",
        model_configuration={"demonstration_only": True},
        execution_cost_assumptions={"demonstration_only": True},
        risk_engine_configuration_reference="protected-constitution-v1",
        primary_metrics=("unit_tests_pass", "profit_factor"),
        promotion_gate_set_id=DEMO_GATE_SET_ID,
        random_seed=42,
        dataset_fingerprints={"synthetic": "DEMONSTRATION_ONLY"},
        code_version="DEMONSTRATION_ONLY",
    )
    experiment = Experiment(
        experiment_id=DEMO_EXPERIMENT_ID,
        hypothesis_id=DEMO_HYPOTHESIS_ID,
        created_at=utc_now(),
        target_component="CALIBRATION_POLICY",
        baseline_version="synthetic-reference-v1",
        candidate_version="synthetic-candidate-v1",
        status=ExperimentStatus.IDEA,
        symbols=("DEMO",),
        timeframes=("15m",),
        train_period="SYNTHETIC",
        calibration_period="SYNTHETIC",
        validation_period="SYNTHETIC",
        untouched_test_period="SYNTHETIC_PREDETERMINED",
        feature_version="synthetic-features-v1",
        label_version="synthetic-labels-v1",
        model_version="synthetic-model-v1",
        configuration={"demonstration_only": True},
        primary_metrics=("unit_tests_pass", "profit_factor"),
        secondary_metrics=("max_drawdown",),
        promotion_gate_set_id=DEMO_GATE_SET_ID,
        created_by=AuditActor.SYSTEM.value,
        manifest=manifest,
        demonstration_only=True,
    )
    experiments = ExperimentService(memory)
    if not _exists(memory.get_experiment, DEMO_EXPERIMENT_ID):
        experiments.create(experiment, actor=AuditActor.SYSTEM)
        changed = True
    else:
        existing_experiment = memory.get_experiment(DEMO_EXPERIMENT_ID)
        if existing_experiment.manifest is None:
            experiments.attach_manifest(
                DEMO_EXPERIMENT_ID, manifest, actor=AuditActor.SYSTEM
            )
            changed = True
    gates = PromotionGateEngine(memory)
    if not _exists(memory.get_gate_set, DEMO_GATE_SET_ID):
        gates.create(
            PromotionGateSet(
                gate_set_id=DEMO_GATE_SET_ID,
                experiment_id=DEMO_EXPERIMENT_ID,
                created_at=utc_now(),
                gates=(
                    GateDefinition("G-DEMO-TEST", "Unit tests", GateType.MUST_PASS, "unit_tests_pass", True, "Synthetic tests must pass."),
                    GateDefinition("G-DEMO-PF", "Profit factor", GateType.MINIMUM, "profit_factor", 1.0, "Synthetic profit factor must reach 1.0."),
                    GateDefinition("G-DEMO-DD", "Drawdown", GateType.MAXIMUM, "max_drawdown", 0.10, "Synthetic maximum drawdown must not exceed 10%."),
                ),
            )
        )
        changed = True
    if memory.get_gate_set(DEMO_GATE_SET_ID).frozen_at is None:
        gates.freeze(DEMO_GATE_SET_ID, actor=AuditActor.SYSTEM)
        changed = True
    if memory.get_experiment(DEMO_EXPERIMENT_ID).manifest_frozen_at is None:
        experiments.freeze_manifest(DEMO_EXPERIMENT_ID, actor=AuditActor.SYSTEM)
        changed = True
    demonstration_path = (
        ExperimentStatus.IDEA,
        ExperimentStatus.PLANNED,
        ExperimentStatus.BUILDING,
        ExperimentStatus.READY,
        ExperimentStatus.RUNNING,
        ExperimentStatus.VALIDATING,
    )
    current_status = memory.get_experiment(DEMO_EXPERIMENT_ID).status
    if current_status in demonstration_path:
        for status in demonstration_path[demonstration_path.index(current_status) + 1 :]:
            experiments.transition(
                DEMO_EXPERIMENT_ID,
                status,
                reason=f"DEMONSTRATION_ONLY lifecycle transition to {status.value}.",
                actor=AuditActor.SYSTEM,
            )
            changed = True
    elif current_status is not ExperimentStatus.REJECTED:
        raise ValueError(
            "The DEMONSTRATION_ONLY experiment is in an unexpected lifecycle state: "
            f"{current_status.value}."
        )
    candidate = CandidateArtifact(
        candidate_id=DEMO_CANDIDATE_ID,
        component_type=CandidateArtifactType.CALIBRATION_POLICY,
        version="synthetic-candidate-v1",
        parent_champion_version="synthetic-reference-v1",
        experiment_id=DEMO_EXPERIMENT_ID,
        artifact_location="DEMONSTRATION_ONLY://no-real-artifact",
        configuration={"demonstration_only": True},
        created_at=utc_now(),
        status=CandidateStatus.CANDIDATE,
        demonstration_only=True,
    )
    registry = ComponentRegistry(memory)
    if not _exists(memory.get_candidate, DEMO_CANDIDATE_ID):
        registry.register(candidate, actor=AuditActor.SYSTEM)
        changed = True
    elif not any(
        item.candidate_id == DEMO_CANDIDATE_ID
        for item in memory.list_component_registrations()
    ):
        registry.register(memory.get_candidate(DEMO_CANDIDATE_ID), actor=AuditActor.SYSTEM)
        changed = True
    if not _exists(memory.get_experiment_result, "R-DEMO-0001"):
        experiments.record_result(
            ExperimentResult(
                result_id="R-DEMO-0001",
                experiment_id=DEMO_EXPERIMENT_ID,
                created_at=utc_now(),
                test_status="DEMONSTRATION_ONLY_SYNTHETIC",
                net_return=-0.01,
                net_pnl=-100.0,
                trade_count=10,
                win_rate=0.4,
                profit_factor=0.80,
                max_drawdown=0.05,
                limitations=("Predetermined synthetic values; not trading research evidence.",),
            ),
            actor=AuditActor.SYSTEM,
        )
        changed = True
    if not _exists(memory.get_promotion_decision, "PD-DEMO-0001"):
        decision = gates.evaluate(
            DEMO_GATE_SET_ID,
            candidate_id=DEMO_CANDIDATE_ID,
            metrics={"unit_tests_pass": True, "profit_factor": 0.80, "max_drawdown": 0.05},
            baseline_metrics={},
            success_decision=PromotionDecisionType.ADVANCE_TO_CHALLENGER,
            actor=AuditActor.SYSTEM,
            decision_id="PD-DEMO-0001",
        )
        changed = True
    else:
        decision = memory.get_promotion_decision("PD-DEMO-0001")
    assert decision.decision is PromotionDecisionType.REJECT
    if memory.get_candidate(DEMO_CANDIDATE_ID).status is not CandidateStatus.REJECTED:
        registry.set_status(
            DEMO_CANDIDATE_ID,
            CandidateStatus.REJECTED,
            actor=AuditActor.SYSTEM,
            reason="DEMONSTRATION_ONLY candidate failed the frozen profit-factor gate.",
        )
        changed = True
    if memory.get_experiment(DEMO_EXPERIMENT_ID).status is not ExperimentStatus.REJECTED:
        experiments.transition(
            DEMO_EXPERIMENT_ID,
            ExperimentStatus.REJECTED,
            reason="DEMONSTRATION_ONLY gate rejection persisted as research memory.",
            actor=AuditActor.SYSTEM,
        )
        changed = True
    return changed


def bootstrap_evolution_foundation(
    memory: EvolutionMemory,
    *,
    phase3_artifact_root: str | Path = "artifacts/phase3",
    include_demonstration: bool = True,
) -> dict[str, int | bool]:
    observation_count_before = memory.count("observations")
    seed_phase3_observations(memory)
    observations_inserted = memory.count("observations") - observation_count_before
    planned = seed_foundation_experiment(memory)
    artifacts = register_phase3_research_baselines(memory, phase3_artifact_root)
    demonstration = run_demonstration_only_flow(memory) if include_demonstration else False
    return {
        "phase3_observations_inserted": observations_inserted,
        "planned_experiment_inserted": planned,
        "phase3_artifacts_registered": artifacts,
        "demonstration_inserted": demonstration,
    }
