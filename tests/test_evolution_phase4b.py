from __future__ import annotations

import hashlib
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from alfred_trader.evolution.bootstrap import (
    FOUNDATION_EXPERIMENT_ID,
    FOUNDATION_HYPOTHESIS_ID,
    bootstrap_evolution_foundation,
)
from alfred_trader.evolution.config import PROTECTED_CONSTITUTION
from alfred_trader.evolution.experiments import ExperimentService
from alfred_trader.evolution.memory import EvolutionMemory
from alfred_trader.evolution.models import (
    AuditActor,
    AuditEventType,
    CandidateArtifact,
    CandidateArtifactType,
    CandidateStatus,
    ChangeLevel,
    ComponentRegistration,
    Experiment,
    ExperimentStatus,
)
from alfred_trader.evolution.phase4 import PHASE4A_EXPERIMENT_ID
from alfred_trader.evolution.phase4b import (
    PHASE4B_ARCHIVE_OBSERVATION_ID,
    PHASE4B_DATA_STATUS,
    PHASE4B_EXPERIMENT_ID,
    PHASE4B_FEATURE_VERSION,
    PHASE4B_GATE_SET_ID,
    PHASE4B_RETENTION_OBSERVATION_ID,
    ArchiveDatasetFact,
    DataAccumulationRequirements,
    DataAccumulationSnapshot,
    Phase4BDataAccumulationEvidence,
    SourceRetentionFact,
    evaluate_data_accumulation,
    register_phase4b_data_accumulation,
    require_data_ready_for_training,
)


NOW = datetime(2026, 9, 23, 12, 0, tzinfo=timezone.utc)
ARCHIVE_START = datetime(2026, 9, 22, 9, 30, tzinfo=timezone.utc)
ARCHIVE_END = datetime(2026, 9, 23, 11, 45, tzinfo=timezone.utc)


@pytest.fixture
def memory(tmp_path: Path) -> EvolutionMemory:
    store = EvolutionMemory(tmp_path / "evolution.db")
    bootstrap_evolution_foundation(
        store,
        phase3_artifact_root=tmp_path / "missing-phase3-artifacts",
        include_demonstration=False,
    )
    ExperimentService(store).create(
        Experiment(
            experiment_id=PHASE4A_EXPERIMENT_ID,
            hypothesis_id=FOUNDATION_HYPOTHESIS_ID,
            created_at=NOW - timedelta(days=1),
            target_component="BACKTEST_DATA / DERIVATIVES_FOUNDATION",
            baseline_version="baseline-a-v1-fixed-entry-fixed-sl-tp123",
            candidate_version="perpetual-realism-foundation-v1",
            status=ExperimentStatus.PLANNED,
            symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT"),
            timeframes=("15m",),
            train_period="NOT_APPLICABLE",
            calibration_period="NOT_APPLICABLE",
            validation_period="KNOWN_RESEARCH",
            untouched_test_period="NOT_OPENED",
            feature_version="derivatives-feature-hooks-v1",
            label_version="NOT_APPLICABLE",
            model_version="perpetual-realism-foundation-v1",
            configuration={"phase": "PHASE_4A"},
            primary_metrics=("point_in_time_integrity",),
            secondary_metrics=("funding_reconciliation",),
            promotion_gate_set_id="GS-P4A-FIXTURE",
            created_by=AuditActor.SYSTEM.value,
            change_level=ChangeLevel.LEVEL_B_SANDBOX_EXPERIMENT,
        ),
        actor=AuditActor.SYSTEM,
    )
    champion = CandidateArtifact(
        candidate_id="C-EXISTING-FEATURE-CHAMPION",
        component_type=CandidateArtifactType.FEATURE_SET,
        version="technical-features-existing-v1",
        parent_champion_version=None,
        experiment_id=FOUNDATION_EXPERIMENT_ID,
        artifact_location="artifacts/existing-features.json",
        configuration={"source": "fixture"},
        created_at=NOW - timedelta(days=2),
        status=CandidateStatus.CHAMPION,
    )
    store.save_candidate(champion)
    store.save_component_registration(
        ComponentRegistration(
            candidate_id=champion.candidate_id,
            component_type=champion.component_type,
            status=champion.status,
            version=champion.version,
            updated_at=champion.created_at,
            active=True,
        )
    )
    return store


def _evidence(tmp_path: Path) -> Phase4BDataAccumulationEvidence:
    artifact = tmp_path / "phase4b-data-evidence.json"
    artifact.write_text(
        '{"phase":"PHASE_4B","evaluation":"DATA_AVAILABILITY_ONLY"}',
        encoding="utf-8",
    )
    artifact_hash = hashlib.sha256(artifact.read_bytes()).hexdigest()
    return Phase4BDataAccumulationEvidence(
        recorded_at=NOW,
        symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT"),
        timeframes=("5m", "15m"),
        retention_facts=(
            SourceRetentionFact(
                source_id="BINANCE_OPEN_INTEREST_HISTORY",
                event_type="OPEN_INTEREST",
                endpoint_or_stream="GET /futures/data/openInterestHist",
                retention_description="Public historical access is retention-limited.",
                retention_limit_days=30,
                historical_backfill_available=True,
                alfred_archive_required=True,
                source_reference="Binance USD-M Open Interest Statistics documentation",
                verified_at=NOW - timedelta(hours=2),
            ),
            SourceRetentionFact(
                source_id="BINANCE_FORCE_ORDER_STREAM",
                event_type="LIQUIDATION",
                endpoint_or_stream="<symbol>@forceOrder",
                retention_description=(
                    "Public source is a live stream; complete pre-archive history is unavailable."
                ),
                historical_backfill_available=False,
                alfred_archive_required=True,
                source_reference="Binance USD-M Liquidation Order Streams documentation",
                verified_at=NOW - timedelta(hours=2),
            ),
        ),
        archive_datasets=(
            ArchiveDatasetFact(
                dataset_id="phase4b-btc-open-interest-5m-v1",
                dataset_version="binance-usdm-open-interest-v1",
                event_type="OPEN_INTEREST",
                archive_start=ARCHIVE_START,
                archive_end=ARCHIVE_END,
                row_count=316,
                coverage=0.99,
                gap_pct=0.63,
                data_fingerprint=hashlib.sha256(b"btc-oi").hexdigest(),
                source_reference="GET /futures/data/openInterestHist",
            ),
            ArchiveDatasetFact(
                dataset_id="phase4b-btc-liquidation-stream-v1",
                dataset_version="binance-usdm-force-order-v1",
                event_type="LIQUIDATION",
                archive_start=ARCHIVE_START + timedelta(minutes=5),
                archive_end=ARCHIVE_END,
                row_count=4,
                coverage=0.75,
                gap_pct=25.0,
                data_fingerprint=hashlib.sha256(b"btc-liquidation").hexdigest(),
                source_reference="<symbol>@forceOrder",
            ),
        ),
        evidence_artifact_path=artifact,
        evidence_artifact_sha256=artifact_hash,
        code_version="phase4b-test-code-v1",
        limitations=(
            "The archive is too short for model training.",
            "Pre-archive liquidation events are unavailable and were not fabricated.",
        ),
    )


def test_data_accumulation_gates_fail_closed_without_enough_history() -> None:
    requirements = DataAccumulationRequirements()
    snapshot = DataAccumulationSnapshot(
        accumulated_days=29,
        minimum_rows_across_required_sources=4_999,
        minimum_coverage_across_required_sources=0.94,
        maximum_gap_pct_across_required_sources=1.01,
        observed_regime_count=2,
        required_sources_complete=False,
        point_in_time_integrity=False,
    )

    status = evaluate_data_accumulation(snapshot, requirements)

    assert not status.ready_for_training
    assert set(status.checks) == {
        "minimum_days",
        "minimum_rows",
        "minimum_coverage",
        "maximum_gap_pct",
        "minimum_regime_diversity",
        "required_sources_complete",
        "point_in_time_integrity",
    }
    assert not any(status.checks.values())
    with pytest.raises(ValueError, match="training is blocked"):
        require_data_ready_for_training(snapshot, requirements)


def test_data_accumulation_gates_can_pass_without_profitability_input() -> None:
    requirements = DataAccumulationRequirements()
    snapshot = DataAccumulationSnapshot(
        accumulated_days=90,
        minimum_rows_across_required_sources=5_000,
        minimum_coverage_across_required_sources=0.95,
        maximum_gap_pct_across_required_sources=1.0,
        observed_regime_count=3,
        required_sources_complete=True,
        point_in_time_integrity=True,
    )

    status = require_data_ready_for_training(snapshot, requirements)

    assert status.ready_for_training
    assert all(status.checks.values())
    assert not status.reasons
    assert not any("return" in metric or "profit" in metric for metric in status.checks)


def test_phase4b_registration_records_facts_and_only_a_planned_experiment(
    memory: EvolutionMemory, tmp_path: Path
) -> None:
    evidence = _evidence(tmp_path)
    foundation_before = memory.get_experiment(FOUNDATION_EXPERIMENT_ID)
    phase4a_before = memory.get_experiment(PHASE4A_EXPERIMENT_ID)
    protected_before = asdict(PROTECTED_CONSTITUTION)
    candidates_before = memory.list_candidates()

    registration = register_phase4b_data_accumulation(memory, evidence)

    assert registration.created_records == 5
    assert registration.experiment.status is ExperimentStatus.PLANNED
    assert registration.experiment.feature_version == PHASE4B_FEATURE_VERSION
    assert registration.experiment.configuration["data_status"] == PHASE4B_DATA_STATUS
    assert registration.experiment.configuration["training_permitted"] is False
    assert registration.experiment.manifest is None
    assert registration.experiment.manifest_frozen_at is None
    assert registration.experiment.untouched_test_opened_at is None
    assert registration.experiment.untouched_candidate_id is None
    assert registration.gate_set.gate_set_id == PHASE4B_GATE_SET_ID
    assert registration.gate_set.frozen_at is None
    assert registration.gate_set.untouched_test_opened_at is None
    assert {gate.metric for gate in registration.gate_set.gates} >= {
        "accumulated_days",
        "minimum_rows_across_required_sources",
        "minimum_coverage_across_required_sources",
        "maximum_gap_pct_across_required_sources",
        "observed_regime_count",
    }
    assert {
        observation.observation_id for observation in registration.observations
    } == {PHASE4B_RETENTION_OBSERVATION_ID, PHASE4B_ARCHIVE_OBSERVATION_ID}
    archive = memory.get_observation(PHASE4B_ARCHIVE_OBSERVATION_ID)
    assert archive.metrics["archive_start"] == ARCHIVE_START.isoformat()
    retention = memory.get_observation(PHASE4B_RETENTION_OBSERVATION_ID)
    assert (
        retention.metrics["sources"]["BINANCE_OPEN_INTEREST_HISTORY"][
            "retention_limit_days"
        ]
        == 30
    )
    assert memory.list_candidates() == candidates_before
    assert memory.get_experiment(FOUNDATION_EXPERIMENT_ID) == foundation_before
    assert memory.get_experiment(PHASE4A_EXPERIMENT_ID) == phase4a_before
    assert asdict(PROTECTED_CONSTITUTION) == protected_before
    assert not memory.list_promotion_decisions()
    assert not memory.list_champion_history()
    assert not any(
        event.event_type is AuditEventType.UNTOUCHED_TEST_OPENED
        and event.entity_id == PHASE4B_EXPERIMENT_ID
        for event in memory.list_audit_events()
    )
    assert not any(
        result.experiment_id == PHASE4B_EXPERIMENT_ID
        for result in memory.list_experiment_results()
    )


def test_phase4b_registration_is_exactly_idempotent(
    memory: EvolutionMemory, tmp_path: Path
) -> None:
    evidence = _evidence(tmp_path)
    first = register_phase4b_data_accumulation(memory, evidence)
    counts = {
        table: memory.count(table)
        for table in (
            "observations",
            "hypotheses",
            "experiments",
            "promotion_gate_sets",
            "candidate_artifacts",
            "audit_events",
        )
    }

    second = register_phase4b_data_accumulation(memory, evidence)

    assert first.created_records == 5
    assert second.created_records == 0
    assert first.experiment == second.experiment
    assert first.gate_set == second.gate_set
    assert counts == {table: memory.count(table) for table in counts}


def test_phase4b_changed_evidence_requires_a_new_version_and_writes_nothing(
    memory: EvolutionMemory, tmp_path: Path
) -> None:
    evidence = _evidence(tmp_path)
    register_phase4b_data_accumulation(memory, evidence)
    before = {
        table: memory.count(table)
        for table in (
            "observations",
            "hypotheses",
            "experiments",
            "promotion_gate_sets",
            "audit_events",
        )
    }

    with pytest.raises(ValueError, match="different contract"):
        register_phase4b_data_accumulation(
            memory, replace(evidence, code_version="phase4b-test-code-v2")
        )

    assert before == {table: memory.count(table) for table in before}


def test_phase4b_tampered_artifact_is_rejected_before_any_write(
    memory: EvolutionMemory, tmp_path: Path
) -> None:
    evidence = _evidence(tmp_path)
    evidence.evidence_artifact_path.write_text("tampered", encoding="utf-8")
    before = {
        table: memory.count(table)
        for table in ("observations", "hypotheses", "experiments", "audit_events")
    }

    with pytest.raises(ValueError, match="fingerprint mismatch"):
        register_phase4b_data_accumulation(memory, evidence)

    assert before == {table: memory.count(table) for table in before}
    with pytest.raises(KeyError):
        memory.get_experiment(PHASE4B_EXPERIMENT_ID)


def test_phase4b_contract_rejects_invalid_provenance_and_protected_reference(
    tmp_path: Path,
) -> None:
    evidence = _evidence(tmp_path)

    with pytest.raises(ValueError, match="current Protected Constitution"):
        replace(evidence, risk_engine_configuration_reference="unfrozen-risk-rules")
    with pytest.raises(ValueError, match="feature version must remain"):
        replace(evidence, feature_version="silently-changed-phase3-inputs")
    with pytest.raises(ValueError, match="recorded_at cannot predate"):
        replace(evidence, recorded_at=ARCHIVE_END - timedelta(seconds=1))
    with pytest.raises(ValueError, match="data_fingerprint"):
        replace(evidence.archive_datasets[0], data_fingerprint="not-a-sha256")


def test_phase4b_archive_start_is_derived_from_earliest_real_dataset(
    tmp_path: Path,
) -> None:
    evidence = _evidence(tmp_path)

    assert evidence.archive_start == ARCHIVE_START
    assert evidence.archive_start != evidence.recorded_at


def test_phase4b_registration_refuses_a_mutated_foundation(
    memory: EvolutionMemory, tmp_path: Path
) -> None:
    foundation = memory.get_experiment(FOUNDATION_EXPERIMENT_ID)
    memory.save_experiment(replace(foundation, status=ExperimentStatus.BUILDING))
    before = memory.count("observations")

    with pytest.raises(ValueError, match="unchanged PLANNED"):
        register_phase4b_data_accumulation(memory, _evidence(tmp_path))

    assert memory.count("observations") == before
    with pytest.raises(KeyError):
        memory.get_experiment(PHASE4B_EXPERIMENT_ID)
