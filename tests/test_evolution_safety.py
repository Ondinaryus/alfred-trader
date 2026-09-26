from __future__ import annotations

from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from alfred_trader.domain import Action, TradeIdea
from alfred_trader.evolution.bootstrap import (
    DEMO_CANDIDATE_ID,
    DEMO_EXPERIMENT_ID,
    FOUNDATION_EXPERIMENT_ID,
    bootstrap_evolution_foundation,
)
from alfred_trader.evolution.config import (
    PROTECTED_CONSTITUTION,
    EvolutionConfig,
    ExperimentBudget,
    ProtectedChangeRecommendation,
    protected_override_paths,
    validate_experiment_configuration,
)
from alfred_trader.evolution.counterfactual import (
    CounterfactualResult,
    CounterfactualStatus,
    DataUse,
    DecisionTimeFeatureSet,
    TimedDatum,
)
from alfred_trader.evolution.cycles import (
    EvolutionCycleService,
    ExperimentBudgetExceeded,
)
from alfred_trader.evolution.drift import DriftMonitor
from alfred_trader.evolution.experiments import ExperimentService
from alfred_trader.evolution.gates import PromotionGateEngine, evaluate_gate
from alfred_trader.evolution.memory import EvolutionMemory, EvolutionStorageError
from alfred_trader.evolution.models import (
    AuditEventType,
    CandidateArtifact,
    CandidateArtifactType,
    CandidateStatus,
    ChangeLevel,
    ComponentRegistration,
    DriftAction,
    DriftType,
    EvolutionCycleStatus,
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
    ResearchReliability,
    Severity,
)
from alfred_trader.evolution.registry import ComponentRegistry
from alfred_trader.risk import ALLOWED_LEVERAGE, assess_risk


NOW = datetime(2026, 9, 22, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def memory(tmp_path) -> EvolutionMemory:
    return EvolutionMemory(tmp_path / "evolution.db")


def _idea() -> TradeIdea:
    return TradeIdea(
        symbol="BTCUSDT",
        action=Action.LONG,
        confidence=0.9,
        entry=100.0,
        stop=99.0,
        targets=(102.0,),
        requested_leverage=100,
        reasons=("test",),
    )


def _seed_hypothesis(memory: EvolutionMemory, suffix: str) -> Hypothesis:
    observation_id = f"O-{suffix}"
    try:
        memory.get_observation(observation_id)
    except KeyError:
        memory.save_observation(
            Observation(
                observation_id,
                NOW,
                "tests",
                "ENTRY_MODEL",
                "SAFETY",
                Severity.HIGH,
                f"Safety observation {suffix}.",
            )
        )
    hypothesis = Hypothesis(
        hypothesis_id=f"H-{suffix}",
        created_at=NOW,
        statement=f"Candidate {suffix} may satisfy frozen safety gates.",
        motivation="Exercise governed promotion mechanics.",
        source_observation_ids=(observation_id,),
        source_research_ids=(),
        target_component="ENTRY_MODEL",
        expected_effect="No effect unless every gate and registry check passes.",
        risk="The candidate can be rejected.",
        primary_metrics=("unit_tests_pass",),
    )
    memory.save_hypothesis(hypothesis)
    return hypothesis


def _manifest(suffix: str) -> ExperimentManifest:
    return ExperimentManifest(
        hypothesis_id=f"H-{suffix}",
        candidate_concept=f"candidate {suffix}",
        baseline_version="entry-v1",
        data_periods={
            "train": "2022",
            "calibration": "2023-H1",
            "validation": "2023-H2",
            "untouched_test": "2024-Q1",
        },
        symbols=("BTCUSDT",),
        timeframes=("15m",),
        feature_version="feature-v1",
        label_version="label-v1",
        model_configuration={"max_depth": 3},
        execution_cost_assumptions={"taker_bps": 5},
        risk_engine_configuration_reference=PROTECTED_CONSTITUTION.version,
        primary_metrics=("unit_tests_pass",),
        promotion_gate_set_id=f"GS-{suffix}",
        random_seed=42,
        created_at=NOW,
    )


def _experiment(suffix: str, *, status: ExperimentStatus = ExperimentStatus.IDEA) -> Experiment:
    return Experiment(
        experiment_id=f"E-{suffix}",
        hypothesis_id=f"H-{suffix}",
        created_at=NOW,
        target_component="ENTRY_MODEL",
        baseline_version="entry-v1",
        candidate_version=f"entry-{suffix.lower()}",
        status=status,
        symbols=("BTCUSDT",),
        timeframes=("15m",),
        train_period="2022",
        calibration_period="2023-H1",
        validation_period="2023-H2",
        untouched_test_period="2024-Q1",
        feature_version="feature-v1",
        label_version="label-v1",
        model_version=f"model-{suffix.lower()}",
        configuration={"max_depth": 3},
        primary_metrics=("unit_tests_pass",),
        secondary_metrics=(),
        promotion_gate_set_id=f"GS-{suffix}",
        created_by="HUMAN",
        manifest=_manifest(suffix),
    )


def _gate_set(suffix: str) -> PromotionGateSet:
    return PromotionGateSet(
        gate_set_id=f"GS-{suffix}",
        experiment_id=f"E-{suffix}",
        created_at=NOW,
        gates=(
            GateDefinition(
                f"G-{suffix}-TESTS",
                "Unit tests",
                GateType.MUST_PASS,
                "unit_tests_pass",
                True,
                "Tests must pass.",
            ),
            GateDefinition(
                f"G-{suffix}-PF",
                "Profit factor",
                GateType.MINIMUM,
                "profit_factor",
                1.1,
                "Profit factor must meet the frozen minimum.",
            ),
            GateDefinition(
                f"G-{suffix}-DD",
                "Drawdown",
                GateType.MAXIMUM,
                "max_drawdown",
                0.10,
                "Drawdown may not exceed the frozen maximum.",
            ),
            GateDefinition(
                f"G-{suffix}-REL",
                "Expected R improvement",
                GateType.RELATIVE_TO_BASELINE,
                "expected_r",
                0.05,
                "Expected R must improve relative to the baseline.",
            ),
            GateDefinition(
                f"G-{suffix}-INFO",
                "Turnover disclosure",
                GateType.INFORMATIONAL,
                "turnover",
                None,
                "Turnover is retained but is not dispositive in this test.",
            ),
        ),
    )


def _create_frozen_experiment(memory: EvolutionMemory, suffix: str):
    _seed_hypothesis(memory, suffix)
    experiments = ExperimentService(memory)
    gates = PromotionGateEngine(memory)
    experiments.create(_experiment(suffix))
    gates.create(_gate_set(suffix))
    gates.freeze(f"GS-{suffix}", at=NOW + timedelta(minutes=1))
    experiments.freeze_manifest(f"E-{suffix}", at=NOW + timedelta(minutes=1))
    candidate = _register_candidate(memory, suffix)
    for status in (
        ExperimentStatus.PLANNED,
        ExperimentStatus.READY,
        ExperimentStatus.RUNNING,
        ExperimentStatus.VALIDATING,
    ):
        experiments.transition(f"E-{suffix}", status, reason="governed test lifecycle")
    experiments.open_untouched_test(
        f"E-{suffix}",
        candidate_id=candidate.candidate_id,
        at=NOW + timedelta(minutes=2),
    )
    return experiments, gates, candidate


def _register_candidate(memory: EvolutionMemory, suffix: str) -> CandidateArtifact:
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
    return candidate


def _make_promotion_eligible(memory: EvolutionMemory, suffix: str):
    experiments, gates, candidate = _create_frozen_experiment(memory, suffix)
    experiments.record_result(
        ExperimentResult(
            result_id=f"R-{suffix}",
            experiment_id=f"E-{suffix}",
            created_at=NOW + timedelta(minutes=3),
            test_status="UNTOUCHED_TEST_COMPLETE",
            profit_factor=1.2,
            max_drawdown=0.08,
            expected_r=0.20,
            turnover=3.0,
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
        metrics={
            "unit_tests_pass": True,
            "profit_factor": 1.2,
            "max_drawdown": 0.08,
            "expected_r": 0.20,
            "turnover": 3.0,
        },
        baseline_metrics={"expected_r": 0.10},
        success_decision=PromotionDecisionType.PROMOTE,
        decision_id=f"PD-{suffix}",
    )
    assert decision.eligible
    return candidate, decision


@pytest.mark.parametrize(
    "configuration",
    [
        {"max_leverage": 11},
        {"risk": {"global_maximum_leverage": 11}},
        {"requested_risk_pct": 0.01},
        {"portfolio": {"maximum_account_risk_per_trade": 0.01}},
        {"controls": {"risk_engine_final_veto": False}},
        {"live_trading_enabled": True},
        {"validation_before_promotion_required": False},
    ],
)
def test_protected_constitution_overrides_are_rejected_at_any_depth(configuration):
    assert protected_override_paths(configuration)
    with pytest.raises(ValueError, match="Protected Constitution"):
        validate_experiment_configuration(configuration)


def test_protected_change_can_be_recommended_but_never_applied():
    recommendation = ProtectedChangeRecommendation(
        recommendation_id="PCR-1",
        created_at=NOW,
        proposed_field="global_maximum_leverage",
        proposed_value=12,
        evidence=("research-only evidence",),
        reason="Human review requested.",
    )
    assert recommendation.change_level is ChangeLevel.LEVEL_E_PROTECTED_CHANGE
    assert not recommendation.applied

    with pytest.raises(ValueError, match="cannot apply"):
        replace(recommendation, applied=True)


def test_all_autonomy_defaults_are_disabled():
    config = EvolutionConfig()
    automatic_fields = [
        field.name for field in fields(config) if field.name.startswith("automatic_")
    ]
    assert automatic_fields
    assert {name: getattr(config, name) for name in automatic_fields} == {
        name: False for name in automatic_fields
    }
    assert not config.automation_enabled


def test_risk_engine_caps_remain_authoritative_after_rejected_evolution_overrides():
    before = assess_risk(
        _idea(),
        equity=10_000,
        requested_risk_pct=0.50,
        volatility=0.01,
        hard_max_leverage=100,
    )
    with pytest.raises(ValueError):
        validate_experiment_configuration(
            {"risk": {"maximum_account_risk_per_trade": 0.50, "max_leverage": 100}}
        )
    after = assess_risk(
        _idea(),
        equity=10_000,
        requested_risk_pct=0.50,
        volatility=0.01,
        hard_max_leverage=100,
    )

    assert before == after
    assert after.account_risk_pct == PROTECTED_CONSTITUTION.maximum_account_risk_per_trade == 0.005
    assert after.approved_leverage == PROTECTED_CONSTITUTION.global_maximum_leverage == 10
    assert max(ALLOWED_LEVERAGE) == 10


def test_every_gate_type_has_declared_pass_and_failure_behavior():
    minimum = GateDefinition("MIN", "minimum", GateType.MINIMUM, "score", 1.0, "min")
    maximum = GateDefinition("MAX", "maximum", GateType.MAXIMUM, "risk", 0.1, "max")
    relative = GateDefinition("REL", "relative", GateType.RELATIVE_TO_BASELINE, "edge", 0.2, "relative")
    required = GateDefinition("REQ", "required", GateType.MUST_PASS, "tests", True, "required")
    informational = GateDefinition("INFO", "info", GateType.INFORMATIONAL, "note", None, "info")

    assert evaluate_gate(minimum, {"score": 1.0}, {}).passed
    assert not evaluate_gate(minimum, {"score": 0.99}, {}).passed
    assert evaluate_gate(maximum, {"risk": 0.1}, {}).passed
    assert not evaluate_gate(maximum, {"risk": 0.11}, {}).passed
    assert evaluate_gate(relative, {"edge": 1.2}, {"edge": 1.0}).passed
    assert not evaluate_gate(relative, {"edge": 1.19}, {"edge": 1.0}).passed
    assert evaluate_gate(required, {"tests": True}, {}).passed
    assert not evaluate_gate(required, {"tests": False}, {}).passed
    info_result = evaluate_gate(informational, {}, {})
    assert info_result.passed and info_result.informational


def test_gate_set_freeze_pass_failure_and_decisions_persist(memory):
    _, gates, candidate = _create_frozen_experiment(memory, "GATES")
    passing = gates.evaluate(
        "GS-GATES",
        candidate_id=candidate.candidate_id,
        metrics={
            "unit_tests_pass": True,
            "profit_factor": 1.2,
            "max_drawdown": 0.08,
            "expected_r": 0.20,
            "turnover": 2.0,
        },
        baseline_metrics={"expected_r": 0.10},
        decision_id="PD-PASS",
    )
    failing = gates.evaluate(
        "GS-GATES",
        candidate_id=candidate.candidate_id,
        metrics={
            "unit_tests_pass": True,
            "profit_factor": 0.9,
            "max_drawdown": 0.12,
            "expected_r": 0.11,
        },
        baseline_metrics={"expected_r": 0.10},
        decision_id="PD-FAIL",
    )

    assert passing.eligible
    assert passing.decision is PromotionDecisionType.ADVANCE_TO_CHALLENGER
    assert not passing.failed_gates
    assert not failing.eligible
    assert failing.decision is PromotionDecisionType.REJECT
    assert set(failing.failed_gates) == {"G-GATES-PF", "G-GATES-DD", "G-GATES-REL"}
    assert memory.get_promotion_decision("PD-PASS") == passing
    assert memory.get_promotion_decision("PD-FAIL") == failing
    assert any(
        event.event_type is AuditEventType.CANDIDATE_REJECTED
        for event in memory.list_audit_events()
    )


def test_gates_and_manifest_cannot_change_after_freeze_or_untouched_open(memory):
    experiments, gates, _ = _create_frozen_experiment(memory, "IMMUTABLE")
    frozen_gates = memory.get_gate_set("GS-IMMUTABLE")
    replacement = (
        GateDefinition("G-NEW", "easier", GateType.MINIMUM, "profit_factor", 0.1, "changed"),
    )
    with pytest.raises(ValueError, match="Frozen or opened gate definitions"):
        gates.replace_gates("GS-IMMUTABLE", replacement)
    with pytest.raises(ValueError, match="Frozen or opened promotion gates"):
        memory.save_gate_set(replace(frozen_gates, gates=replacement))

    experiment = memory.get_experiment("E-IMMUTABLE")
    with pytest.raises(ValueError, match="frozen experiment manifest"):
        experiments.attach_manifest(
            experiment.experiment_id,
            replace(experiment.manifest, random_seed=7),
        )
    assert memory.get_gate_set("GS-IMMUTABLE").untouched_test_opened_at is not None
    assert memory.get_experiment("E-IMMUTABLE").untouched_test_opened_at is not None


def test_candidate_cannot_become_champion_directly_from_idea(memory):
    _seed_hypothesis(memory, "DIRECT")
    ExperimentService(memory).create(_experiment("DIRECT"))
    gates = PromotionGateEngine(memory)
    gates.create(_gate_set("DIRECT"))
    gates.freeze("GS-DIRECT", at=NOW)
    candidate = _register_candidate(memory, "DIRECT")
    registry = ComponentRegistry(memory)

    with pytest.raises(ValueError, match=r"Use promote\(\)"):
        registry.set_status(
            candidate.candidate_id,
            CandidateStatus.CHAMPION,
            reason="attempted bypass",
        )
    with pytest.raises(ValueError, match="PROMOTION_ELIGIBLE"):
        gates.evaluate(
            "GS-DIRECT",
            candidate_id=candidate.candidate_id,
            metrics={
                "unit_tests_pass": True,
                "profit_factor": 2.0,
                "max_drawdown": 0.01,
                "expected_r": 0.5,
            },
            baseline_metrics={"expected_r": 0.0},
            success_decision=PromotionDecisionType.PROMOTE,
        )
    with pytest.raises(ValueError, match="Invalid experiment transition"):
        memory.get_experiment("E-DIRECT").transition(ExperimentStatus.CHAMPION)
    assert registry.champion(CandidateArtifactType.ENTRY_MODEL) is None


def test_promotion_history_component_state_rollback_and_audit(memory):
    first, first_decision = _make_promotion_eligible(memory, "PROMO-A")
    registry = ComponentRegistry(memory)
    first_history = registry.promote(
        first.candidate_id,
        reason="First candidate passed every frozen gate.",
        metrics={"profit_factor": 1.2},
    )
    assert memory.get_experiment(first.experiment_id).status is ExperimentStatus.CHAMPION
    second, second_decision = _make_promotion_eligible(memory, "PROMO-B")
    second_history = registry.promote(
        second.candidate_id,
        reason="Second candidate passed every frozen gate.",
        metrics={"profit_factor": 1.3},
    )
    assert memory.get_experiment(second.experiment_id).status is ExperimentStatus.CHAMPION

    assert memory.get_promotion_decision(first_decision.decision_id) == first_decision
    assert memory.get_promotion_decision(second_decision.decision_id) == second_decision
    assert first_history.old_champion_id is None
    assert second_history.old_champion_id == first.candidate_id
    assert second_history.rollback_target == first.candidate_id
    assert registry.champion(CandidateArtifactType.ENTRY_MODEL).candidate_id == second.candidate_id

    rollback = registry.rollback(
        CandidateArtifactType.ENTRY_MODEL,
        reason="Monitoring detected governed degradation.",
    )
    assert rollback.old_champion_id == second.candidate_id
    assert rollback.new_champion_id == first.candidate_id
    assert rollback.rolled_back_from_history_id == second_history.history_id
    assert registry.champion(CandidateArtifactType.ENTRY_MODEL).candidate_id == first.candidate_id
    assert memory.list_champion_history() == (first_history, second_history, rollback)
    audit_types = [event.event_type for event in memory.list_audit_events()]
    assert audit_types.count(AuditEventType.CHAMPION_CHANGED) == 2
    assert audit_types.count(AuditEventType.PROMOTION_APPROVED) == 2
    assert audit_types[-1] is AuditEventType.ROLLBACK


def test_drift_event_persists_without_changing_component_state(memory):
    memory.save_component_registration(
        ComponentRegistration(
            candidate_id="C-ACTIVE",
            component_type=CandidateArtifactType.ENTRY_MODEL,
            status=CandidateStatus.CHAMPION,
            version="entry-v1",
            updated_at=NOW,
            active=True,
        )
    )
    before = memory.list_component_registrations()
    monitor = DriftMonitor(memory)

    assert monitor.evaluate(
        drift_type=DriftType.PERFORMANCE_DRIFT,
        component="ENTRY_MODEL",
        metric="expected_r",
        reference_value=0.20,
        current_value=0.19,
        absolute_threshold=0.05,
    ) is None
    event = monitor.evaluate(
        drift_type=DriftType.PERFORMANCE_DRIFT,
        component="ENTRY_MODEL",
        metric="expected_r",
        reference_value=0.20,
        current_value=-0.10,
        absolute_threshold=0.05,
        drift_id="D-TEST",
        detected_at=NOW,
    )

    assert event is not None
    assert event.recommended_action is DriftAction.CREATE_CHALLENGER
    assert memory.get_drift_event("D-TEST") == event
    assert memory.list_component_registrations() == before
    drift_audit = memory.list_audit_events()[-1]
    assert drift_audit.event_type is AuditEventType.DRIFT_DETECTED
    assert drift_audit.metadata["component_state_changed"] is False


def test_manual_cycle_persists_and_enforces_experiment_budget(memory):
    config = EvolutionConfig(
        database_path=memory.db_path,
        budget=ExperimentBudget(
            max_experiments_per_cycle=1,
            max_concurrent_experiments=2,
            max_failed_experiments_per_cycle=2,
            max_candidates_per_component=2,
        ),
    )
    service = EvolutionCycleService(memory, config)
    cycle = service.start(cycle_id="EC-TEST")
    updated = service.note_experiment_created(cycle.cycle_id)
    assert updated.experiments_created == 1

    with pytest.raises(ExperimentBudgetExceeded, match="per cycle"):
        service.assert_can_create_experiment(
            cycle.cycle_id, target_component="ENTRY_MODEL"
        )
    completed = service.finish(cycle.cycle_id, observations_created=2)
    assert completed.status is EvolutionCycleStatus.COMPLETED
    assert completed.observations_created == 2
    assert memory.get_cycle(cycle.cycle_id) == completed
    assert [event.event_type for event in memory.list_audit_events()] == [
        AuditEventType.EVOLUTION_CYCLE_STARTED,
        AuditEventType.EVOLUTION_CYCLE_COMPLETED,
    ]


def test_cycle_callback_failure_is_contained_and_records_no_model_change(memory):
    memory.save_component_registration(
        ComponentRegistration(
            "C-STABLE",
            CandidateArtifactType.ENTRY_MODEL,
            CandidateStatus.CHAMPION,
            "entry-stable",
            NOW,
            active=True,
        )
    )
    before = memory.list_component_registrations()

    def crashing_diagnostic(_cycle):
        raise RuntimeError("diagnostic crashed")

    cycle, result = EvolutionCycleService(memory).run_manual(crashing_diagnostic)
    assert result is None
    assert cycle.status is EvolutionCycleStatus.COMPLETED_WITH_ERRORS
    assert cycle.errors == ("diagnostic crashed",)
    assert memory.list_component_registrations() == before


def test_counterfactual_is_research_only_and_future_data_cannot_enter_features(memory):
    past = TimedDatum("return_1", 0.01, NOW - timedelta(minutes=15), DataUse.DECISION_TIME_DATA)
    research_future = TimedDatum("later_high", 110.0, NOW + timedelta(hours=1), DataUse.RESEARCH_TIME_DATA)
    future_feature = TimedDatum("future_close", 105.0, NOW + timedelta(minutes=15), DataUse.DECISION_TIME_DATA)

    assert DecisionTimeFeatureSet(NOW, (past,)).values() == {"return_1": 0.01}
    with pytest.raises(ValueError, match="RESEARCH_TIME_DATA"):
        DecisionTimeFeatureSet(NOW, (research_future,))
    with pytest.raises(ValueError, match="future observation"):
        DecisionTimeFeatureSet(NOW, (future_feature,))

    result = CounterfactualResult(
        result_id="CF-TEST",
        trade_id="TRADE-1",
        experiment_id=None,
        created_at=NOW + timedelta(hours=2),
        question="What if the position had been held longer?",
        assumptions={"extra_bars": 4},
        outcome_metrics={"net_pnl": 12.0},
        research_data=(research_future,),
        limitations=("Uses outcomes unavailable at decision time.",),
    )
    memory.save_counterfactual(result)
    assert memory.get_counterfactual(result.result_id) == result
    assert result.status is CounterfactualStatus.POST_TRADE_RESEARCH_ONLY


def test_evolution_database_failure_leaves_risk_and_reference_state_unchanged(tmp_path):
    healthy = EvolutionMemory(tmp_path / "healthy.db")
    registration = ComponentRegistration(
        "C-STABLE",
        CandidateArtifactType.ENTRY_MODEL,
        CandidateStatus.CHAMPION,
        "entry-stable",
        NOW,
        active=True,
    )
    healthy.save_component_registration(registration)
    risk_before = assess_risk(_idea(), equity=10_000, volatility=0.01)
    registry_before = healthy.list_component_registrations()

    unavailable_path = tmp_path / "not-a-database"
    unavailable_path.mkdir()
    with pytest.raises(EvolutionStorageError, match="database path is a directory"):
        EvolutionMemory(unavailable_path)

    assert healthy.list_component_registrations() == registry_before
    assert assess_risk(_idea(), equity=10_000, volatility=0.01) == risk_before


def test_bootstrap_seeds_phase3_artifacts_planned_work_and_safe_demo(memory):
    artifact_root = Path(__file__).resolve().parents[1] / "artifacts" / "phase3"
    first = bootstrap_evolution_foundation(
        memory,
        phase3_artifact_root=artifact_root,
        include_demonstration=True,
    )
    second = bootstrap_evolution_foundation(
        memory,
        phase3_artifact_root=artifact_root,
        include_demonstration=True,
    )

    assert first == {
        "phase3_observations_inserted": 10,
        "planned_experiment_inserted": True,
        "phase3_artifacts_registered": 3,
        "demonstration_inserted": True,
    }
    assert second == {
        "phase3_observations_inserted": 0,
        "planned_experiment_inserted": False,
        "phase3_artifacts_registered": 0,
        "demonstration_inserted": False,
    }
    observations = memory.list_observations()
    assert len(observations) == 10
    assert {item.source for item in observations} == {"docs/PHASE_3_RESULTS.md"}
    assert all(item.status.value == "OPEN" for item in observations)

    planned = memory.get_experiment(FOUNDATION_EXPERIMENT_ID)
    assert planned.status is ExperimentStatus.PLANNED
    assert "DERIVATIVES_FOUNDATION" in planned.target_component
    assert planned.manifest is None

    historical = [
        item
        for item in memory.list_candidates()
        if item.status is CandidateStatus.RESEARCH_BASELINE
    ]
    assert len(historical) == 3
    assert all(
        item.configuration["conclusion"] == "No Challenger B or C earned promotion."
        for item in historical
    )
    registry = ComponentRegistry(memory)
    assert all(
        registry.champion(component) is None
        for component in (
            CandidateArtifactType.ENTRY_MODEL,
            CandidateArtifactType.EXIT_MODEL,
            CandidateArtifactType.MODEL_BUNDLE,
        )
    )

    demo_experiment = memory.get_experiment(DEMO_EXPERIMENT_ID)
    demo_candidate = memory.get_candidate(DEMO_CANDIDATE_ID)
    assert demo_experiment.demonstration_only
    assert demo_experiment.status is ExperimentStatus.REJECTED
    assert demo_candidate.demonstration_only
    assert demo_candidate.status is CandidateStatus.REJECTED
    assert memory.get_promotion_decision("PD-DEMO-0001").decision is PromotionDecisionType.REJECT
    assert memory.get_experiment_result("R-DEMO-0001").test_status == "DEMONSTRATION_ONLY_SYNTHETIC"
