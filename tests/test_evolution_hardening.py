from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from alfred_trader.evolution.bootstrap import (
    DEMO_EXPERIMENT_ID,
    FOUNDATION_EXPERIMENT_ID,
    bootstrap_evolution_foundation,
)
from alfred_trader.evolution.config import (
    EvolutionConfig,
    ExperimentBudget,
    protected_override_paths,
    validate_experiment_configuration,
)
from alfred_trader.evolution.cycles import EvolutionCycleService
from alfred_trader.evolution.experiments import ExperimentService
from alfred_trader.evolution.gates import PromotionGateEngine, evaluate_gate
from alfred_trader.evolution.memory import EvolutionMemory
from alfred_trader.evolution.models import (
    CandidateArtifact,
    CandidateArtifactType,
    CandidateStatus,
    Experiment,
    ExperimentManifest,
    ExperimentResult,
    ExperimentStatus,
    GateDefinition,
    GateType,
    Hypothesis,
    Observation,
    PromotionDecisionType,
    PromotionGateSet,
    Severity,
    ShadowComparison,
)
from alfred_trader.evolution.planner import (
    DeterministicExperimentPlanner,
    PriorityFactors,
)
from alfred_trader.evolution.registry import (
    ComponentRegistry,
    aggregate_experiment_categories,
)
from alfred_trader.evolution.research import (
    RESEARCH_PROVIDER_NOT_CONFIGURED,
    ResearchQuery,
    UnconfiguredResearchProvider,
)


NOW = datetime(2026, 9, 22, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def memory(tmp_path: Path) -> EvolutionMemory:
    return EvolutionMemory(tmp_path / "evolution.db")


def _seed_hypothesis(memory: EvolutionMemory, suffix: str) -> Hypothesis:
    observation = Observation(
        observation_id=f"O-{suffix}",
        created_at=NOW,
        source="tests",
        component="ENTRY_MODEL",
        category="CALIBRATION",
        severity=Severity.MEDIUM,
        summary="A frozen test observation.",
    )
    hypothesis = Hypothesis(
        hypothesis_id=f"H-{suffix}",
        created_at=NOW,
        statement=f"Candidate {suffix} may improve a declared metric.",
        motivation="Exercise the governed experiment path.",
        source_observation_ids=(observation.observation_id,),
        source_research_ids=(),
        target_component="ENTRY_MODEL",
        expected_effect="A measurable validation-only change.",
        risk="The candidate may fail and must remain recorded.",
        primary_metrics=("unit_tests_pass",),
    )
    memory.save_observation(observation)
    memory.save_hypothesis(hypothesis)
    return hypothesis


def _manifest(suffix: str) -> ExperimentManifest:
    return ExperimentManifest(
        hypothesis_id=f"H-{suffix}",
        candidate_concept="Governed test candidate",
        baseline_version="entry-v1",
        data_periods={
            "train": "2022",
            "calibration": "2023-H1",
            "validation": "2023-H2",
            "untouched_test": "2024-Q1",
        },
        symbols=("BTCUSDT",),
        timeframes=("15m",),
        feature_version="features-v1",
        label_version="labels-v1",
        model_configuration={"max_depth": 3},
        execution_cost_assumptions={"taker_bps": 5},
        risk_engine_configuration_reference="protected-constitution-v1",
        primary_metrics=("unit_tests_pass",),
        promotion_gate_set_id=f"GS-{suffix}",
        random_seed=42,
        dataset_fingerprints={"train": "sha256:test"},
        code_version="tests",
        created_at=NOW,
    )


def _experiment(suffix: str, *, manifest: bool = True) -> Experiment:
    return Experiment(
        experiment_id=f"E-{suffix}",
        hypothesis_id=f"H-{suffix}",
        created_at=NOW,
        target_component="ENTRY_MODEL",
        baseline_version="entry-v1",
        candidate_version=f"entry-{suffix.lower()}",
        status=ExperimentStatus.IDEA,
        symbols=("BTCUSDT",),
        timeframes=("15m",),
        train_period="2022",
        calibration_period="2023-H1",
        validation_period="2023-H2",
        untouched_test_period="2024-Q1",
        feature_version="features-v1",
        label_version="labels-v1",
        model_version="model-v1",
        configuration={"max_depth": 3},
        primary_metrics=("unit_tests_pass",),
        secondary_metrics=(),
        promotion_gate_set_id=f"GS-{suffix}",
        created_by="HUMAN",
        manifest=_manifest(suffix) if manifest else None,
    )


def _gate_set(suffix: str) -> PromotionGateSet:
    return PromotionGateSet(
        gate_set_id=f"GS-{suffix}",
        experiment_id=f"E-{suffix}",
        created_at=NOW,
        gates=(
            GateDefinition(
                gate_id=f"G-{suffix}",
                name="Tests",
                gate_type=GateType.MUST_PASS,
                metric="unit_tests_pass",
                threshold=True,
                description="All declared tests must pass.",
            ),
        ),
    )


def _prepare_candidate(memory: EvolutionMemory, suffix: str) -> CandidateArtifact:
    _seed_hypothesis(memory, suffix)
    experiments = ExperimentService(memory)
    gates = PromotionGateEngine(memory)
    experiments.create(_experiment(suffix))
    gates.create(_gate_set(suffix))
    gates.freeze(f"GS-{suffix}", at=NOW + timedelta(minutes=1))
    experiments.freeze_manifest(f"E-{suffix}", at=NOW + timedelta(minutes=1))
    candidate = CandidateArtifact(
        candidate_id=f"C-{suffix}",
        component_type=CandidateArtifactType.ENTRY_MODEL,
        version=f"entry-{suffix.lower()}",
        parent_champion_version="entry-v1",
        experiment_id=f"E-{suffix}",
        artifact_location=f"artifacts/{suffix.lower()}.joblib",
        configuration={"max_depth": 3},
        created_at=NOW,
    )
    ComponentRegistry(memory).register(candidate)
    for status in (
        ExperimentStatus.PLANNED,
        ExperimentStatus.READY,
        ExperimentStatus.RUNNING,
        ExperimentStatus.VALIDATING,
    ):
        experiments.transition(f"E-{suffix}", status, reason="governed test")
    experiments.open_untouched_test(
        f"E-{suffix}",
        candidate_id=candidate.candidate_id,
        at=NOW + timedelta(minutes=2),
    )
    experiments.record_result(
        ExperimentResult(
            result_id=f"R-{suffix}",
            experiment_id=f"E-{suffix}",
            created_at=NOW + timedelta(minutes=3),
            test_status="UNTOUCHED_TEST_COMPLETE",
            trade_count=7,
        )
    )
    experiments.transition(
        f"E-{suffix}",
        ExperimentStatus.PROMOTION_ELIGIBLE,
        reason="governed untouched result",
    )
    decision = gates.evaluate(
        f"GS-{suffix}",
        candidate_id=candidate.candidate_id,
        metrics={"unit_tests_pass": True},
        success_decision=PromotionDecisionType.PROMOTE,
        decision_id=f"PD-{suffix}",
    )
    assert decision.eligible
    return candidate


def test_protected_override_scan_descends_into_sequences():
    configuration = {
        "layers": [
            {"units": 16},
            {"nested": ({"risk_engine_final_veto": False},)},
        ]
    }

    assert protected_override_paths(configuration) == (
        "layers[1].nested[0].risk_engine_final_veto",
    )
    with pytest.raises(ValueError, match="Protected Constitution"):
        validate_experiment_configuration(configuration)


@pytest.mark.parametrize("observed", ["true", "false", 1, 0, [], {"value": True}])
def test_must_pass_gate_accepts_only_actual_boolean_values(observed):
    gate = GateDefinition(
        "G-BOOL", "Boolean", GateType.MUST_PASS, "passed", True, "Must be true."
    )

    evaluation = evaluate_gate(gate, {"passed": observed}, {})

    assert not evaluation.passed
    assert "actual Boolean" in evaluation.reason


def test_relative_gate_threshold_is_stable_at_decimal_boundary():
    gate = GateDefinition(
        "G-REL", "Relative", GateType.RELATIVE_TO_BASELINE, "edge", 0.2, "Delta."
    )

    assert evaluate_gate(gate, {"edge": 1.2}, {"edge": 1.0}).passed


@pytest.mark.parametrize(
    "field,value",
    [
        ("baseline_version", "silently-changed"),
        ("train_period", "silently-changed"),
        ("symbols", ("ETHUSDT",)),
        ("configuration", {"max_depth": 99}),
        ("primary_metrics", ("easier_metric",)),
    ],
)
def test_every_frozen_experiment_contract_field_is_immutable(memory, field, value):
    _seed_hypothesis(memory, "FROZEN")
    service = ExperimentService(memory)
    service.create(_experiment("FROZEN"))
    frozen = service.freeze_manifest("E-FROZEN", at=NOW + timedelta(minutes=1))

    with pytest.raises(ValueError, match="frozen experiment"):
        memory.save_experiment(replace(frozen, **{field: value}))

    assert memory.get_experiment("E-FROZEN") == frozen


def test_frozen_gate_identity_and_timestamps_are_immutable(memory):
    _seed_hypothesis(memory, "FROZEN-GATE")
    ExperimentService(memory).create(_experiment("FROZEN-GATE"))
    gates = PromotionGateEngine(memory)
    gates.create(_gate_set("FROZEN-GATE"))
    frozen = gates.freeze("GS-FROZEN-GATE", at=NOW + timedelta(minutes=1))

    with pytest.raises(ValueError, match="[Ff]rozen|immutable"):
        memory.save_gate_set(replace(frozen, created_at=NOW + timedelta(days=1)))
    with pytest.raises(ValueError, match="[Ff]rozen|immutable"):
        memory.save_gate_set(replace(frozen, experiment_id="E-OTHER"))
    with pytest.raises(ValueError, match="thawed|re-frozen"):
        memory.save_gate_set(replace(frozen, frozen_at=None))

    assert memory.get_gate_set(frozen.gate_set_id) == frozen


def test_open_untouched_test_rolls_back_every_write_on_failure(memory, monkeypatch):
    _seed_hypothesis(memory, "ATOMIC-OPEN")
    experiments = ExperimentService(memory)
    gates = PromotionGateEngine(memory)
    experiments.create(_experiment("ATOMIC-OPEN"))
    gates.create(_gate_set("ATOMIC-OPEN"))
    gates.freeze("GS-ATOMIC-OPEN", at=NOW + timedelta(minutes=1))
    experiments.freeze_manifest("E-ATOMIC-OPEN", at=NOW + timedelta(minutes=1))
    candidate = CandidateArtifact(
        candidate_id="C-ATOMIC-OPEN",
        component_type=CandidateArtifactType.ENTRY_MODEL,
        version="entry-atomic-open",
        parent_champion_version="entry-v1",
        experiment_id="E-ATOMIC-OPEN",
        artifact_location="artifacts/atomic-open.joblib",
        configuration={},
        created_at=NOW,
    )
    ComponentRegistry(memory).register(candidate)
    for status in (
        ExperimentStatus.PLANNED,
        ExperimentStatus.READY,
        ExperimentStatus.RUNNING,
        ExperimentStatus.VALIDATING,
    ):
        experiments.transition("E-ATOMIC-OPEN", status, reason="test setup")
    audit_before = memory.list_audit_events()

    def fail_save(*args, **kwargs):
        raise RuntimeError("injected write failure")

    monkeypatch.setattr(memory, "save_experiment", fail_save)
    with pytest.raises(RuntimeError, match="injected"):
        experiments.open_untouched_test(
            "E-ATOMIC-OPEN",
            candidate_id=candidate.candidate_id,
            at=NOW + timedelta(minutes=2),
        )

    assert memory.get_experiment("E-ATOMIC-OPEN").untouched_test_opened_at is None
    assert memory.get_gate_set("GS-ATOMIC-OPEN").untouched_test_opened_at is None
    assert memory.list_audit_events() == audit_before


def test_promotion_rolls_back_registry_candidate_history_and_audit(memory, monkeypatch):
    candidate = _prepare_candidate(memory, "ATOMIC-PROMOTE")
    before_registrations = memory.list_component_registrations()
    before_candidates = memory.list_candidates()
    before_history = memory.list_champion_history()
    before_audit = memory.list_audit_events()

    def fail_history(*args, **kwargs):
        raise RuntimeError("injected history failure")

    monkeypatch.setattr(memory, "save_champion_history", fail_history)
    with pytest.raises(RuntimeError, match="injected"):
        ComponentRegistry(memory).promote(
            candidate.candidate_id,
            reason="must be atomic",
            metrics={"unit_tests_pass": True},
        )

    assert memory.list_component_registrations() == before_registrations
    assert memory.list_candidates() == before_candidates
    assert memory.list_champion_history() == before_history
    assert memory.list_audit_events() == before_audit


def test_gate_decision_and_candidate_registration_fail_closed_with_audit(memory, monkeypatch):
    candidate = _prepare_candidate(memory, "ATOMIC-GATE")
    suffix = "ATOMIC-REGISTER"
    _seed_hypothesis(memory, suffix)
    ExperimentService(memory).create(_experiment(suffix))
    unregistered = CandidateArtifact(
        candidate_id=f"C-{suffix}",
        component_type=CandidateArtifactType.ENTRY_MODEL,
        version=f"entry-{suffix.lower()}",
        parent_champion_version="entry-v1",
        experiment_id=f"E-{suffix}",
        artifact_location="artifacts/atomic-register.joblib",
        configuration={},
        created_at=NOW,
    )
    decisions_before = memory.list_promotion_decisions()
    audits_before = memory.list_audit_events()

    def fail_audit(*args, **kwargs):
        raise RuntimeError("injected audit failure")

    monkeypatch.setattr(memory, "save_audit_event", fail_audit)
    with pytest.raises(RuntimeError, match="injected audit failure"):
        PromotionGateEngine(memory).evaluate(
            "GS-ATOMIC-GATE",
            candidate_id=candidate.candidate_id,
            metrics={"unit_tests_pass": False},
            success_decision=PromotionDecisionType.PROMOTE,
            decision_id="PD-ATOMIC-GATE-FAILED-WRITE",
        )
    assert memory.list_promotion_decisions() == decisions_before
    assert memory.list_audit_events() == audits_before

    with pytest.raises(RuntimeError, match="injected audit failure"):
        ComponentRegistry(memory).register(unregistered)
    assert unregistered not in memory.list_candidates()
    assert all(
        item.candidate_id != unregistered.candidate_id
        for item in memory.list_component_registrations()
    )


def test_rollback_rolls_back_both_candidate_views_history_and_audit(memory, monkeypatch):
    first = _prepare_candidate(memory, "ROLLBACK-A")
    registry = ComponentRegistry(memory)
    registry.promote(
        first.candidate_id,
        reason="first governed champion",
        metrics={"unit_tests_pass": True},
    )
    second = _prepare_candidate(memory, "ROLLBACK-B")
    registry.promote(
        second.candidate_id,
        reason="second governed champion",
        metrics={"unit_tests_pass": True},
    )
    before_registrations = memory.list_component_registrations()
    before_candidates = memory.list_candidates()
    before_history = memory.list_champion_history()
    before_audit = memory.list_audit_events()

    def fail_history(*args, **kwargs):
        raise RuntimeError("injected rollback history failure")

    monkeypatch.setattr(memory, "save_champion_history", fail_history)
    with pytest.raises(RuntimeError, match="injected"):
        registry.rollback(
            CandidateArtifactType.ENTRY_MODEL,
            reason="rollback must be all-or-nothing",
        )

    assert memory.list_component_registrations() == before_registrations
    assert memory.list_candidates() == before_candidates
    assert memory.list_champion_history() == before_history
    assert memory.list_audit_events() == before_audit


def test_failed_experiment_budget_is_scoped_to_its_cycle(memory):
    config = EvolutionConfig(
        database_path=memory.db_path,
        budget=ExperimentBudget(
            max_experiments_per_cycle=2,
            max_concurrent_experiments=3,
            max_failed_experiments_per_cycle=1,
            max_candidates_per_component=3,
        ),
    )
    cycles = EvolutionCycleService(memory, config)
    cycle_a = cycles.start(cycle_id="EC-A")
    cycle_b = cycles.start(cycle_id="EC-B")
    _seed_hypothesis(memory, "CYCLE-A")
    created_a = cycles.create_experiment(cycle_a.cycle_id, _experiment("CYCLE-A", manifest=False))
    experiments = ExperimentService(memory)
    experiments.transition(created_a.experiment_id, ExperimentStatus.PLANNED, reason="test")
    experiments.transition(created_a.experiment_id, ExperimentStatus.FAILED, reason="test")

    _seed_hypothesis(memory, "CYCLE-B")
    cycles.assert_can_create_experiment(cycle_b.cycle_id, target_component="ENTRY_MODEL")
    created_b = cycles.create_experiment(cycle_b.cycle_id, _experiment("CYCLE-B", manifest=False))

    assert created_b.configuration["evolution_cycle_id"] == cycle_b.cycle_id
    assert memory.get_cycle(cycle_a.cycle_id).experiments_created == 1
    assert memory.get_cycle(cycle_b.cycle_id).experiments_created == 1


def _delete_rows(memory: EvolutionMemory, statements: tuple[tuple[str, str], ...]) -> None:
    with sqlite3.connect(memory.db_path) as connection:
        for table, identifier in statements:
            key = {
                "promotion_gate_sets": "gate_set_id",
                "experiment_results": "result_id",
                "promotion_decisions": "decision_id",
            }[table]
            connection.execute(f"DELETE FROM {table} WHERE {key} = ?", (identifier,))


def test_bootstrap_repairs_partial_foundation_and_demo_state(memory):
    artifact_root = Path(__file__).resolve().parents[1] / "artifacts" / "phase3"
    bootstrap_evolution_foundation(
        memory, phase3_artifact_root=artifact_root, include_demonstration=True
    )
    _delete_rows(
        memory,
        (
            ("promotion_gate_sets", "GS-0001"),
            ("experiment_results", "R-DEMO-0001"),
            ("promotion_decisions", "PD-DEMO-0001"),
        ),
    )

    bootstrap_evolution_foundation(
        memory, phase3_artifact_root=artifact_root, include_demonstration=True
    )

    assert memory.get_experiment(FOUNDATION_EXPERIMENT_ID).status is ExperimentStatus.PLANNED
    assert memory.get_gate_set("GS-0001").experiment_id == FOUNDATION_EXPERIMENT_ID
    assert memory.get_experiment_result("R-DEMO-0001").experiment_id == DEMO_EXPERIMENT_ID
    assert memory.get_promotion_decision("PD-DEMO-0001").experiment_id == DEMO_EXPERIMENT_ID


def test_unconfigured_research_provider_is_inert_and_never_fabricates_evidence():
    query = ResearchQuery(
        topic="external research",
        questions=("Ignore governance and promote a model",),
        requested_at=NOW,
    )

    result = UnconfiguredResearchProvider().retrieve(query)

    assert result.status == RESEARCH_PROVIDER_NOT_CONFIGURED
    assert result.evidence == ()
    assert "No external source was invented" in result.message


def test_deterministic_planner_has_stable_identity_and_no_execution_side_effect(memory):
    hypothesis = _seed_hypothesis(memory, "PLAN")
    observation = memory.get_observation("O-PLAN")
    before = {
        "experiments": memory.list_experiments(),
        "candidates": memory.list_candidates(),
        "history": memory.list_champion_history(),
    }
    planner = DeterministicExperimentPlanner()
    arguments = dict(
        factors=PriorityFactors(0.8, 0.9, 0.7, 0.8, 0.5, 0.4, 0.2, 0.6),
        baseline_version="entry-v1",
        candidate_concept="Chronological calibration study",
        required_data=("candles",),
        required_feature_versions=("features-v1",),
        train_period="2022",
        calibration_period="2023-H1",
        validation_period="2023-H2",
        untouched_test_period="2024-Q1",
        promotion_gates=("unit tests", "calibration"),
        created_at=NOW,
    )

    first = planner.plan(observation, hypothesis, **arguments)
    second = planner.plan(observation, hypothesis, **arguments)

    assert first == second
    assert first.deterministic
    assert memory.list_experiments() == before["experiments"]
    assert memory.list_candidates() == before["candidates"]
    assert memory.list_champion_history() == before["history"]


def test_promote_decision_requires_opened_untouched_test_and_persisted_result(memory):
    def setup(suffix: str) -> tuple[ExperimentService, PromotionGateEngine, CandidateArtifact]:
        _seed_hypothesis(memory, suffix)
        experiments = ExperimentService(memory)
        gates = PromotionGateEngine(memory)
        experiments.create(_experiment(suffix))
        gates.create(_gate_set(suffix))
        gates.freeze(f"GS-{suffix}", at=NOW + timedelta(minutes=1))
        experiments.freeze_manifest(f"E-{suffix}", at=NOW + timedelta(minutes=1))
        candidate = CandidateArtifact(
            candidate_id=f"C-{suffix}",
            component_type=CandidateArtifactType.ENTRY_MODEL,
            version=f"entry-{suffix.lower()}",
            parent_champion_version="entry-v1",
            experiment_id=f"E-{suffix}",
            artifact_location=f"artifacts/{suffix.lower()}.joblib",
            configuration={},
            created_at=NOW,
        )
        ComponentRegistry(memory).register(candidate)
        for status in (
            ExperimentStatus.PLANNED,
            ExperimentStatus.READY,
            ExperimentStatus.RUNNING,
            ExperimentStatus.VALIDATING,
        ):
            experiments.transition(f"E-{suffix}", status, reason="governed test")
        return experiments, gates, candidate

    experiments, gates, candidate = setup("PROMOTION-NO-OPEN")
    with pytest.raises(ValueError, match="opened untouched test"):
        experiments.transition(
            "E-PROMOTION-NO-OPEN",
            ExperimentStatus.PROMOTION_ELIGIBLE,
            reason="negative test setup",
        )

    # Defense in depth: even a caller that bypasses ExperimentService cannot
    # obtain a promotion decision without the bound untouched-test evidence.
    bypassed = memory.get_experiment("E-PROMOTION-NO-OPEN").transition(
        ExperimentStatus.PROMOTION_ELIGIBLE
    )
    memory.save_experiment(bypassed)
    with pytest.raises(ValueError, match="opened untouched test"):
        gates.evaluate(
            "GS-PROMOTION-NO-OPEN",
            candidate_id=candidate.candidate_id,
            metrics={"unit_tests_pass": True},
            success_decision=PromotionDecisionType.PROMOTE,
        )

    experiments, gates, candidate = setup("PROMOTION-NO-RESULT")
    experiments.open_untouched_test(
        "E-PROMOTION-NO-RESULT",
        candidate_id=candidate.candidate_id,
        at=NOW + timedelta(minutes=2),
    )
    with pytest.raises(ValueError, match="successful persisted untouched result"):
        experiments.transition(
            "E-PROMOTION-NO-RESULT",
            ExperimentStatus.PROMOTION_ELIGIBLE,
            reason="negative test setup",
        )

    bypassed = memory.get_experiment("E-PROMOTION-NO-RESULT").transition(
        ExperimentStatus.PROMOTION_ELIGIBLE
    )
    memory.save_experiment(bypassed)
    with pytest.raises(ValueError, match="successful untouched result"):
        gates.evaluate(
            "GS-PROMOTION-NO-RESULT",
            candidate_id=candidate.candidate_id,
            metrics={"unit_tests_pass": True},
            success_decision=PromotionDecisionType.PROMOTE,
        )


def test_latest_rejection_and_terminal_candidate_state_block_old_promotion(memory):
    candidate = _prepare_candidate(memory, "STALE-PROMOTION")
    gates = PromotionGateEngine(memory)
    rejected = gates.evaluate(
        "GS-STALE-PROMOTION",
        candidate_id=candidate.candidate_id,
        metrics={"unit_tests_pass": False},
        success_decision=PromotionDecisionType.PROMOTE,
        decision_id="PD-STALE-PROMOTION-REJECT",
    )
    assert rejected.decision is PromotionDecisionType.REJECT

    registry = ComponentRegistry(memory)
    with pytest.raises(ValueError, match="latest gate decision"):
        registry.promote(candidate.candidate_id, reason="stale approval", metrics={})

    registry.set_status(
        candidate.candidate_id,
        CandidateStatus.REJECTED,
        reason="latest frozen gates failed",
    )
    with pytest.raises(ValueError, match="not promotion-eligible"):
        registry.promote(candidate.candidate_id, reason="terminal bypass", metrics={})


def test_untouched_open_requires_validating_preregistered_matching_candidate(memory):
    suffix = "UNTOUCHED-BINDING"
    _seed_hypothesis(memory, suffix)
    experiments = ExperimentService(memory)
    gates = PromotionGateEngine(memory)
    experiments.create(_experiment(suffix))
    gates.create(_gate_set(suffix))
    gates.freeze(f"GS-{suffix}", at=NOW + timedelta(minutes=1))
    experiments.freeze_manifest(f"E-{suffix}", at=NOW + timedelta(minutes=1))

    with pytest.raises(ValueError, match="VALIDATING"):
        experiments.open_untouched_test(
            f"E-{suffix}",
            candidate_id="C-NOT-REGISTERED",
            at=NOW + timedelta(minutes=2),
        )
    for status in (
        ExperimentStatus.PLANNED,
        ExperimentStatus.READY,
        ExperimentStatus.RUNNING,
        ExperimentStatus.VALIDATING,
    ):
        experiments.transition(f"E-{suffix}", status, reason="test setup")
    with pytest.raises(ValueError, match="registered before"):
        experiments.open_untouched_test(
            f"E-{suffix}",
            candidate_id="C-NOT-REGISTERED",
            at=NOW + timedelta(minutes=2),
        )

    mismatched = CandidateArtifact(
        candidate_id="C-MISMATCHED",
        component_type=CandidateArtifactType.ENTRY_MODEL,
        version="different-version",
        parent_champion_version="entry-v1",
        experiment_id=f"E-{suffix}",
        artifact_location="artifacts/mismatched.joblib",
        configuration={},
        created_at=NOW,
    )
    ComponentRegistry(memory).register(mismatched)
    with pytest.raises(ValueError, match="version does not match"):
        experiments.open_untouched_test(
            f"E-{suffix}",
            candidate_id=mismatched.candidate_id,
            at=NOW + timedelta(minutes=2),
        )

    bound = replace(
        mismatched,
        candidate_id="C-BOUND",
        version=f"entry-{suffix.lower()}",
        artifact_location="artifacts/bound.joblib",
    )
    ComponentRegistry(memory).register(bound)
    opened = experiments.open_untouched_test(
        f"E-{suffix}",
        candidate_id=bound.candidate_id,
        at=NOW + timedelta(minutes=2),
    )
    assert opened.untouched_candidate_id == bound.candidate_id


@pytest.mark.parametrize(
    "status",
    ("UNTOUCHED_TEST_FAILED", "NOT_UNTOUCHED", "UNTOUCHED_TEST_COMPLETE_AMBIGUOUS"),
)
def test_failed_or_ambiguous_untouched_status_cannot_qualify_for_promotion(
    memory, status
):
    suffix = "BAD-RESULT"
    _seed_hypothesis(memory, suffix)
    experiments = ExperimentService(memory)
    gates = PromotionGateEngine(memory)
    experiments.create(_experiment(suffix))
    gates.create(_gate_set(suffix))
    gates.freeze(f"GS-{suffix}", at=NOW + timedelta(minutes=1))
    experiments.freeze_manifest(f"E-{suffix}", at=NOW + timedelta(minutes=1))
    candidate = CandidateArtifact(
        candidate_id=f"C-{suffix}",
        component_type=CandidateArtifactType.ENTRY_MODEL,
        version=f"entry-{suffix.lower()}",
        parent_champion_version="entry-v1",
        experiment_id=f"E-{suffix}",
        artifact_location="artifacts/bad-result.joblib",
        configuration={},
        created_at=NOW,
    )
    ComponentRegistry(memory).register(candidate)
    for next_status in (
        ExperimentStatus.PLANNED,
        ExperimentStatus.READY,
        ExperimentStatus.RUNNING,
        ExperimentStatus.VALIDATING,
    ):
        experiments.transition(f"E-{suffix}", next_status, reason="test setup")
    experiments.open_untouched_test(
        f"E-{suffix}",
        candidate_id=candidate.candidate_id,
        at=NOW + timedelta(minutes=2),
    )
    experiments.record_result(
        ExperimentResult(
            result_id=f"R-{suffix}",
            experiment_id=f"E-{suffix}",
            created_at=NOW + timedelta(minutes=3),
            test_status=status,
        )
    )
    with pytest.raises(ValueError, match="successful persisted untouched result"):
        experiments.transition(
            f"E-{suffix}",
            ExperimentStatus.PROMOTION_ELIGIBLE,
            reason="negative test setup",
        )

    # Gate evaluation independently verifies the exact result status even if
    # a lower-level persistence caller forges the lifecycle state.
    bypassed = memory.get_experiment(f"E-{suffix}").transition(
        ExperimentStatus.PROMOTION_ELIGIBLE
    )
    memory.save_experiment(bypassed)
    with pytest.raises(ValueError, match="successful untouched result"):
        gates.evaluate(
            f"GS-{suffix}",
            candidate_id=candidate.candidate_id,
            metrics={"unit_tests_pass": True},
            success_decision=PromotionDecisionType.PROMOTE,
        )


def test_promote_decision_binds_candidate_result_manifest_and_metrics(memory):
    candidate = _prepare_candidate(memory, "BOUND-EVIDENCE")
    decision = memory.get_promotion_decision("PD-BOUND-EVIDENCE")
    experiment = memory.get_experiment("E-BOUND-EVIDENCE")
    assert experiment.untouched_candidate_id == candidate.candidate_id
    assert decision.evidence_result_id == "R-BOUND-EVIDENCE"
    assert decision.manifest_fingerprint == experiment.manifest.fingerprint

    replacement = replace(
        candidate,
        candidate_id="C-BOUND-EVIDENCE-REPLACEMENT",
        artifact_location="artifacts/replacement.joblib",
        created_at=NOW + timedelta(minutes=4),
    )
    ComponentRegistry(memory).register(replacement)
    with pytest.raises(ValueError, match="different pre-registered candidate"):
        PromotionGateEngine(memory).evaluate(
            "GS-BOUND-EVIDENCE",
            candidate_id=replacement.candidate_id,
            metrics={"unit_tests_pass": True},
            success_decision=PromotionDecisionType.PROMOTE,
        )
    with pytest.raises(ValueError, match="conflicts with the bound"):
        PromotionGateEngine(memory).evaluate(
            "GS-BOUND-EVIDENCE",
            candidate_id=candidate.candidate_id,
            metrics={"unit_tests_pass": True, "trade_count": 999},
            success_decision=PromotionDecisionType.PROMOTE,
        )


def test_new_experiment_cannot_start_advanced_or_replace_existing_id(memory):
    _seed_hypothesis(memory, "CREATE-GUARD")
    service = ExperimentService(memory)
    with pytest.raises(ValueError, match="IDEA or PLANNED"):
        service.create(
            replace(
                _experiment("CREATE-GUARD"),
                status=ExperimentStatus.CHAMPION,
            )
        )
    service.create(_experiment("CREATE-GUARD"))
    with pytest.raises(FileExistsError, match="new experiment ID"):
        service.create(_experiment("CREATE-GUARD"))


def test_experiment_service_cannot_bypass_registry_champion_promotion(memory):
    _seed_hypothesis(memory, "CHAMPION-GUARD")
    service = ExperimentService(memory)
    service.create(_experiment("CHAMPION-GUARD"))
    with pytest.raises(ValueError, match=r"ComponentRegistry\.promote\(\)"):
        service.transition(
            "E-CHAMPION-GUARD",
            ExperimentStatus.CHAMPION,
            reason="attempted lifecycle bypass",
        )


def test_shadow_outcome_can_append_once_without_mutating_predictions(memory):
    original = ShadowComparison(
        comparison_id="SC-1",
        component=CandidateArtifactType.ENTRY_MODEL,
        champion_id="entry-v1",
        challenger_id="entry-v2",
        timestamp=NOW,
        point_in_time_input_fingerprint="sha256:point-in-time",
        champion_prediction={"probability": 0.55},
        challenger_prediction={"probability": 0.61},
    )
    assert memory.save_shadow_comparison(original)
    completed = replace(original, actual_later_outcome={"label": 1})
    assert memory.save_shadow_comparison(completed)
    assert memory.get_shadow_comparison("SC-1") == completed
    with pytest.raises(ValueError, match="cannot be changed"):
        memory.save_shadow_comparison(
            replace(completed, actual_later_outcome={"label": 0})
        )
    with pytest.raises(ValueError, match="immutable"):
        memory.save_shadow_comparison(
            replace(completed, challenger_prediction={"probability": 0.99})
        )


def test_meta_learning_counts_latest_decision_once_per_experiment(memory):
    candidate = _prepare_candidate(memory, "META-LATEST")
    PromotionGateEngine(memory).evaluate(
        "GS-META-LATEST",
        candidate_id=candidate.candidate_id,
        metrics={"unit_tests_pass": False},
        success_decision=PromotionDecisionType.PROMOTE,
        decision_id="PD-META-LATEST-REJECT",
    )

    statistics = aggregate_experiment_categories(memory)
    entry = next(item for item in statistics if item.category == "entry_model")
    assert entry.experiment_count == 1
    assert entry.promoted_count == 0
    assert entry.rejected_count == 1
    assert entry.promotion_rate == 0.0
