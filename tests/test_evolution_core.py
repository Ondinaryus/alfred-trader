from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.evolution.audit import AuditService
from alfred_trader.evolution.diagnostics import (
    DiagnosticCategory,
    analyze_trades,
)
from alfred_trader.evolution.experiments import ExperimentService
from alfred_trader.evolution.gates import PromotionGateEngine
from alfred_trader.evolution.hypotheses import (
    HypothesisService,
    find_rejected_candidates,
    find_related_experiments,
    find_similar_hypotheses,
)
from alfred_trader.evolution.memory import EvolutionMemory
from alfred_trader.evolution.models import (
    AuditEventType,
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
    HypothesisStatus,
    Observation,
    PromotionGateSet,
    RecordStatus,
    ResearchItem,
    ResearchReliability,
    Severity,
)
from alfred_trader.evolution.observations import (
    ObservationService,
    ResearchItemService,
)
from alfred_trader.evolution.planner import (
    PriorityFactors,
    current_phase3_priorities,
    score_research_priority,
)
from alfred_trader.evolution.registry import (
    ComponentRegistry,
    aggregate_experiment_categories,
)


NOW = datetime(2026, 9, 22, 8, 0, tzinfo=timezone.utc)


@pytest.fixture
def memory(tmp_path) -> EvolutionMemory:
    return EvolutionMemory(tmp_path / "evolution.db")


def _observation(identifier: str = "O-TEST-0001") -> Observation:
    return Observation(
        observation_id=identifier,
        created_at=NOW,
        source="tests",
        component="ENTRY_MODEL",
        category="RECALL",
        severity=Severity.HIGH,
        summary="Validation recall was lower than its preregistered reference.",
        metrics={"recall": 0.02},
        affected_symbols=("BTCUSDT",),
        affected_regimes=("bull",),
        evidence=("frozen validation report",),
    )


def _research(identifier: str = "RI-TEST-0001") -> ResearchItem:
    return ResearchItem(
        research_id=identifier,
        created_at=NOW,
        title="Point-in-time calibration note",
        topic="calibration",
        source_type="internal_report",
        source_reference="docs/test-note.md",
        publisher="ALFRED test suite",
        publication_date=NOW - timedelta(days=1),
        retrieved_at=NOW,
        reliability_grade=ResearchReliability.OFFICIAL,
        claim="Calibration must use only chronologically available samples.",
        summary="A provenance rule to investigate, not an instruction to change a model.",
        affected_modules=("alfred_trader.ml.calibration",),
    )


def _hypothesis(
    identifier: str = "H-TEST-0001",
    *,
    observation_id: str = "O-TEST-0001",
    research_id: str | None = "RI-TEST-0001",
    statement: str = "Cross-fitted probabilities may improve calibration provenance.",
    status: HypothesisStatus = HypothesisStatus.PROPOSED,
    retry_of: str | None = None,
    retry_reason: str | None = None,
) -> Hypothesis:
    return Hypothesis(
        hypothesis_id=identifier,
        created_at=NOW,
        statement=statement,
        motivation="A frozen observation merits an isolated experiment.",
        source_observation_ids=(observation_id,),
        source_research_ids=(research_id,) if research_id else (),
        target_component="ENTRY_MODEL",
        expected_effect="Better calibrated out-of-sample probabilities.",
        risk="The candidate may be worse and must be rejected if gates fail.",
        primary_metrics=("brier_score",),
        secondary_metrics=("recall",),
        status=status,
        retry_of_hypothesis_id=retry_of,
        retry_reason=retry_reason,
    )


def _manifest(
    *,
    hypothesis_id: str = "H-TEST-0001",
    gate_set_id: str = "GS-TEST-0001",
    seed: int = 42,
) -> ExperimentManifest:
    return ExperimentManifest(
        hypothesis_id=hypothesis_id,
        candidate_concept="Cross-fitted probability feature",
        baseline_version="entry-v1",
        data_periods={
            "train": "2022",
            "calibration": "2023-H1",
            "validation": "2023-Q3",
            "untouched_test": "2024-Q1",
        },
        symbols=("BTCUSDT",),
        timeframes=("15m",),
        feature_version="features-v2",
        label_version="labels-v1",
        model_configuration={"max_depth": 3},
        execution_cost_assumptions={"taker_bps": 5},
        risk_engine_configuration_reference="protected-constitution-v1",
        primary_metrics=("brier_score",),
        promotion_gate_set_id=gate_set_id,
        random_seed=seed,
        dataset_fingerprints={"train": "sha256:test"},
        code_version="test-revision",
        created_at=NOW,
    )


def _experiment(
    identifier: str = "E-TEST-0001",
    *,
    hypothesis_id: str = "H-TEST-0001",
    gate_set_id: str = "GS-TEST-0001",
    status: ExperimentStatus = ExperimentStatus.IDEA,
    manifest: ExperimentManifest | None = None,
) -> Experiment:
    return Experiment(
        experiment_id=identifier,
        hypothesis_id=hypothesis_id,
        created_at=NOW,
        target_component="ENTRY_MODEL",
        baseline_version="entry-v1",
        candidate_version=f"entry-{identifier.lower()}",
        status=status,
        symbols=("BTCUSDT",),
        timeframes=("15m",),
        train_period="2022",
        calibration_period="2023-H1",
        validation_period="2023-Q3",
        untouched_test_period="2024-Q1",
        feature_version="features-v2",
        label_version="labels-v1",
        model_version="model-v2",
        configuration={"max_depth": 3},
        primary_metrics=("brier_score",),
        secondary_metrics=("recall",),
        promotion_gate_set_id=gate_set_id,
        created_by="HUMAN",
        manifest=manifest,
    )


def _seed_linked_hypothesis(memory: EvolutionMemory) -> Hypothesis:
    ObservationService(memory).create(_observation())
    ResearchItemService(memory).create(_research())
    hypothesis = _hypothesis()
    HypothesisService(memory).create(hypothesis)
    return hypothesis


def _basic_gate_set(
    experiment_id: str = "E-TEST-0001",
    gate_set_id: str = "GS-TEST-0001",
) -> PromotionGateSet:
    return PromotionGateSet(
        gate_set_id=gate_set_id,
        experiment_id=experiment_id,
        created_at=NOW,
        gates=(
            GateDefinition(
                gate_id="G-UNIT",
                name="Unit tests",
                gate_type=GateType.MUST_PASS,
                metric="unit_tests_pass",
                threshold=True,
                description="All tests must pass.",
            ),
        ),
    )


def test_observation_research_hypothesis_links_and_audits_persist(memory):
    observation = _observation()
    research = _research()
    hypothesis = _hypothesis()

    ObservationService(memory).create(observation)
    ResearchItemService(memory).create(research)
    HypothesisService(memory).create(hypothesis)

    assert memory.get_observation(observation.observation_id) == observation
    assert memory.get_research_item(research.research_id) == research
    stored = memory.get_hypothesis(hypothesis.hypothesis_id)
    assert stored == hypothesis
    assert stored.source_observation_ids == (observation.observation_id,)
    assert stored.source_research_ids == (research.research_id,)
    assert [event.event_type for event in memory.list_audit_events()] == [
        AuditEventType.OBSERVATION_CREATED,
        AuditEventType.RESEARCH_ADDED,
        AuditEventType.HYPOTHESIS_CREATED,
    ]


def test_experiment_and_nullable_result_round_trip_across_connections(memory):
    _seed_linked_hypothesis(memory)
    manifest = _manifest()
    service = ExperimentService(memory)
    service.create(_experiment(manifest=manifest))
    service.freeze_manifest("E-TEST-0001", at=NOW + timedelta(minutes=1))
    result = ExperimentResult(
        result_id="ER-TEST-0001",
        experiment_id="E-TEST-0001",
        created_at=NOW + timedelta(hours=1),
        test_status="VALIDATION_COMPLETE",
        net_return=-0.01,
        trade_count=7,
        profit_factor=None,
        brier_score=0.18,
        symbol_results={"BTCUSDT": {"net_return": -0.01}},
        limitations=("One symbol only.",),
    )
    service.record_result(result)

    reopened = EvolutionMemory(memory.db_path)
    assert reopened.get_experiment("E-TEST-0001").manifest == manifest
    assert reopened.get_experiment_result(result.result_id) == result
    assert reopened.list_experiment_results() == (result,)


def test_valid_experiment_lifecycle_records_state_and_timestamps(memory):
    _seed_linked_hypothesis(memory)
    service = ExperimentService(memory)
    service.create(_experiment(manifest=_manifest()))
    PromotionGateEngine(memory).create(_basic_gate_set())
    PromotionGateEngine(memory).freeze("GS-TEST-0001", at=NOW + timedelta(minutes=1))
    service.freeze_manifest("E-TEST-0001", at=NOW + timedelta(minutes=1))
    candidate = CandidateArtifact(
        candidate_id="C-LIFECYCLE",
        component_type=CandidateArtifactType.ENTRY_MODEL,
        version="entry-e-test-0001",
        parent_champion_version="entry-v1",
        experiment_id="E-TEST-0001",
        artifact_location="artifacts/lifecycle.joblib",
        configuration={},
        created_at=NOW,
    )
    ComponentRegistry(memory).register(candidate)
    for index, status in enumerate(
        (
            ExperimentStatus.PLANNED,
            ExperimentStatus.BUILDING,
            ExperimentStatus.READY,
            ExperimentStatus.RUNNING,
            ExperimentStatus.VALIDATING,
        ),
        start=3,
    ):
        service.transition(
            "E-TEST-0001",
            status,
            reason=f"test transition to {status.value}",
            at=NOW + timedelta(minutes=index),
        )
    service.open_untouched_test(
        "E-TEST-0001",
        candidate_id=candidate.candidate_id,
        at=NOW + timedelta(minutes=8),
    )
    service.record_result(
        ExperimentResult(
            result_id="ER-LIFECYCLE-UNTOUCHED",
            experiment_id="E-TEST-0001",
            created_at=NOW + timedelta(minutes=8, seconds=30),
            test_status="UNTOUCHED_TEST_COMPLETE",
        )
    )
    for index, status in enumerate(
        (
            ExperimentStatus.CHALLENGER,
            ExperimentStatus.SHADOW,
            ExperimentStatus.PROMOTION_ELIGIBLE,
        ),
        start=9,
    ):
        current = service.transition(
            "E-TEST-0001",
            status,
            reason=f"test transition to {status.value}",
            at=NOW + timedelta(minutes=index),
        )

    assert current.status is ExperimentStatus.PROMOTION_ELIGIBLE
    assert current.started_at == NOW + timedelta(minutes=6)
    assert current.untouched_test_opened_at == NOW + timedelta(minutes=8)
    assert current.completed_at is None


@pytest.mark.parametrize(
    ("starting_status", "new_status"),
    [
        (ExperimentStatus.IDEA, ExperimentStatus.CHAMPION),
        (ExperimentStatus.FAILED, ExperimentStatus.CHAMPION),
        (ExperimentStatus.REJECTED, ExperimentStatus.RUNNING),
    ],
)
def test_invalid_experiment_lifecycle_transitions_are_rejected(
    starting_status, new_status
):
    experiment = _experiment(status=starting_status)
    with pytest.raises(ValueError, match="Invalid experiment transition"):
        experiment.transition(new_status, at=NOW + timedelta(minutes=1))


def test_frozen_manifest_cannot_be_mutated_through_service_or_memory(memory):
    _seed_linked_hypothesis(memory)
    service = ExperimentService(memory)
    service.create(_experiment(manifest=_manifest()))
    frozen = service.freeze_manifest("E-TEST-0001", at=NOW + timedelta(minutes=1))
    modified_manifest = replace(frozen.manifest, random_seed=99)

    with pytest.raises(ValueError, match="frozen experiment manifest"):
        service.attach_manifest("E-TEST-0001", modified_manifest)
    with pytest.raises(ValueError, match="frozen experiment manifest"):
        memory.save_experiment(replace(frozen, manifest=modified_manifest))
    assert memory.get_experiment("E-TEST-0001").manifest.random_seed == 42


def test_rejected_experiment_and_candidate_remain_permanent_memory(memory):
    _seed_linked_hypothesis(memory)
    service = ExperimentService(memory)
    service.create(_experiment(manifest=_manifest()))
    service.freeze_manifest("E-TEST-0001", at=NOW)
    for status in (
        ExperimentStatus.PLANNED,
        ExperimentStatus.READY,
        ExperimentStatus.RUNNING,
        ExperimentStatus.VALIDATING,
        ExperimentStatus.REJECTED,
    ):
        service.transition("E-TEST-0001", status, reason="frozen rejection evidence")

    candidate = CandidateArtifact(
        candidate_id="C-REJECTED",
        component_type=CandidateArtifactType.ENTRY_MODEL,
        version="entry-rejected-v1",
        parent_champion_version="entry-v1",
        experiment_id="E-TEST-0001",
        artifact_location="artifacts/rejected.joblib",
        configuration={"max_depth": 3},
        created_at=NOW,
    )
    registry = ComponentRegistry(memory)
    registry.register(candidate)
    registry.set_status(
        candidate.candidate_id,
        CandidateStatus.REJECTED,
        reason="Candidate failed objective validation.",
    )

    reopened = EvolutionMemory(memory.db_path)
    assert reopened.get_experiment("E-TEST-0001").status is ExperimentStatus.REJECTED
    assert reopened.get_candidate("C-REJECTED").status is CandidateStatus.REJECTED
    assert find_rejected_candidates(reopened) == (reopened.get_candidate("C-REJECTED"),)


def test_candidate_registry_keeps_components_independent(memory):
    _seed_linked_hypothesis(memory)
    ExperimentService(memory).create(_experiment())
    registry = ComponentRegistry(memory)
    entry = CandidateArtifact(
        "C-ENTRY",
        CandidateArtifactType.ENTRY_MODEL,
        "entry-v2",
        "entry-v1",
        "E-TEST-0001",
        "artifacts/entry-v2.joblib",
        {},
        NOW,
    )
    exit_candidate = CandidateArtifact(
        "C-EXIT",
        CandidateArtifactType.EXIT_MODEL,
        "exit-v2",
        "exit-v1",
        "E-TEST-0001",
        "artifacts/exit-v2.joblib",
        {},
        NOW,
    )
    registry.register(entry)
    registry.register(exit_candidate)
    registry.set_status("C-ENTRY", CandidateStatus.CHALLENGER, reason="validated entry")
    registry.set_status("C-EXIT", CandidateStatus.SHADOW, reason="shadow exit")

    assert [item.candidate_id for item in registry.list_component(CandidateArtifactType.ENTRY_MODEL)] == ["C-ENTRY"]
    assert [item.candidate_id for item in registry.list_component(CandidateArtifactType.EXIT_MODEL)] == ["C-EXIT"]
    assert registry.list_component(CandidateArtifactType.ENTRY_MODEL)[0].status is CandidateStatus.CHALLENGER
    assert registry.list_component(CandidateArtifactType.EXIT_MODEL)[0].status is CandidateStatus.SHADOW
    assert registry.champion(CandidateArtifactType.ENTRY_MODEL) is None
    assert registry.champion(CandidateArtifactType.EXIT_MODEL) is None


def test_similar_hypothesis_lookup_and_rejected_retry_governance(memory):
    ObservationService(memory).create(_observation())
    old = _hypothesis(
        research_id=None,
        status=HypothesisStatus.REJECTED,
        statement="Cross-fitted entry probabilities may improve exit calibration.",
    )
    HypothesisService(memory).create(old)
    similar_statement = "Cross fitted entry probabilities may improve calibration for exits."

    assert find_similar_hypotheses(
        memory, similar_statement, target_component="ENTRY_MODEL"
    ) == (old,)
    with pytest.raises(ValueError, match="similar hypothesis already exists"):
        HypothesisService(memory).create(
            _hypothesis(
                "H-DUPLICATE",
                research_id=None,
                statement=similar_statement,
            )
        )
    with pytest.raises(ValueError, match="retry reason"):
        HypothesisService(memory).create(
            _hypothesis(
                "H-RETRY-NO-REASON",
                research_id=None,
                statement=similar_statement,
                retry_of=old.hypothesis_id,
            )
        )

    retry = _hypothesis(
        "H-RETRY",
        research_id=None,
        statement=similar_statement,
        retry_of=old.hypothesis_id,
        retry_reason="NEW_DATA: a later preregistered regime is now available.",
    )
    assert HypothesisService(memory).create(retry) == retry


def test_related_experiment_lookup_includes_similar_hypotheses(memory):
    ObservationService(memory).create(_observation())
    first = _hypothesis(research_id=None, status=HypothesisStatus.REJECTED)
    memory.save_hypothesis(first)
    second = _hypothesis(
        "H-TEST-0002",
        research_id=None,
        statement="Cross fitted probabilities may improve calibration provenance.",
        retry_of=first.hypothesis_id,
        retry_reason="NEW_DATA is available.",
    )
    memory.save_hypothesis(second)
    memory.save_experiment(
        _experiment(
            "E-TEST-0002",
            hypothesis_id=second.hypothesis_id,
            gate_set_id="GS-TEST-0002",
        )
    )

    related = find_related_experiments(memory, first)
    assert [item.experiment_id for item in related] == ["E-TEST-0002"]


def test_diagnostic_report_is_structured_and_explicitly_non_causal():
    trades = (
        {
            "symbol": "BTCUSDT",
            "action": "LONG",
            "confidence": 0.45,
            "volatility": 0.04,
            "leverage": 2,
            "entry_timestamp": NOW,
            "exit_timestamp": NOW + timedelta(hours=2),
            "decision_reasons": ("breakout",),
            "exit_reason": "MODEL_REDUCE",
            "gross_pnl": 10.0,
            "net_pnl": -2.0,
            "fees": 8.0,
            "slippage": 4.0,
            "partial_exit_count": 1,
        },
        {
            "symbol": "ETHUSDT",
            "action": "SHORT",
            "confidence": 0.50,
            "volatility": 0.05,
            "leverage": 3,
            "entry_timestamp": NOW,
            "exit_timestamp": NOW + timedelta(minutes=20),
            "decision_reasons": ("mean reversion",),
            "exit_reason": "STOP",
            "gross_pnl": -5.0,
            "net_pnl": -7.0,
            "fees": 1.0,
            "slippage": 1.0,
            "partial_exit_count": 1,
        },
    )
    report = analyze_trades(trades, report_id="DR-TEST", created_at=NOW)

    assert report.trade_count == 2
    assert set(report.breakdowns) == {
        "symbol",
        "direction",
        "confidence_bucket",
        "volatility_bucket",
        "leverage",
        "time_of_day",
        "trade_duration",
        "entry_reason",
        "exit_reason",
    }
    assert DiagnosticCategory.COST_DRAG in report.categories
    assert DiagnosticCategory.EXCESSIVE_PARTIAL_EXIT in report.categories
    assert any("not causal" in limitation.lower() for limitation in report.limitations)


def test_research_priority_is_deterministic_and_phase3_order_is_frozen():
    factors = PriorityFactors(1.0, 0.98, 0.95, 0.95, 0.5, 0.25, 0.1, 0.9)
    first = score_research_priority(factors)
    second = score_research_priority(factors)

    assert first == second
    assert first.score == 91
    priorities = current_phase3_priorities()
    assert [(item.rank, item.priority_id) for item in priorities] == [
        (1, "P-0001"),
        (2, "P-0002"),
        (3, "P-0003"),
        (4, "P-0004"),
        (5, "P-0005"),
        (6, "P-0006"),
        (7, "P-0007"),
        (8, "P-0008"),
    ]
    status_by_id = {
        item.priority_id: item.implementation_status for item in priorities
    }
    assert status_by_id["P-0001"] == "IMPLEMENTED_FOUNDATION_PHASE_4A"
    assert status_by_id["P-0007"] == "IMPLEMENTED_FOUNDATION_PHASE_4A"
    assert status_by_id["P-0008"] == "PLANNING_ONLY"


def test_audit_log_is_append_only_and_filterable(memory):
    service = AuditService(memory)
    first = service.record(
        AuditEventType.OBSERVATION_CREATED,
        "O-AUDIT",
        "first event",
        timestamp=NOW,
    )
    second = service.record(
        AuditEventType.HYPOTHESIS_CREATED,
        "O-AUDIT",
        "second event",
        timestamp=NOW + timedelta(seconds=1),
    )

    assert service.for_entity("O-AUDIT") == (first, second)
    with pytest.raises(FileExistsError):
        service.record(
            AuditEventType.RESEARCH_ADDED,
            "RI-OTHER",
            "cannot overwrite",
            audit_id=first.audit_id,
        )
    assert service.for_entity("O-AUDIT") == (first, second)


def test_meta_learning_aggregation_retains_failures_and_metric_improvements(memory):
    _seed_linked_hypothesis(memory)
    experiment = _experiment(status=ExperimentStatus.REJECTED)
    memory.save_experiment(experiment)
    memory.save_experiment_result(
        ExperimentResult(
            "ER-META",
            experiment.experiment_id,
            NOW,
            "REJECTED",
            symbol_results={"metric_improvements": {"brier_score": -0.03}},
        )
    )
    candidate = CandidateArtifact(
        "C-META",
        CandidateArtifactType.ENTRY_MODEL,
        "entry-meta-v1",
        "entry-v1",
        experiment.experiment_id,
        "artifacts/meta.joblib",
        {},
        NOW,
        status=CandidateStatus.REJECTED,
    )
    memory.save_candidate(candidate)
    gate_set = _basic_gate_set()
    memory.save_gate_set(replace(gate_set, frozen_at=NOW))
    # The gate engine supplies the rejection decision and its human-readable reason.
    decision = PromotionGateEngine(memory).evaluate(
        gate_set.gate_set_id,
        candidate_id=candidate.candidate_id,
        metrics={"unit_tests_pass": False},
        decision_id="PD-META",
    )
    assert not decision.eligible

    stats = aggregate_experiment_categories(memory)
    assert len(stats) == 1
    assert stats[0].category == "entry_model"
    assert stats[0].experiment_count == 1
    assert stats[0].rejected_count == 1
    assert stats[0].promotion_rate == 0.0
    assert stats[0].average_metric_improvements == {"brier_score": -0.03}
    assert stats[0].rejection_reasons
