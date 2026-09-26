from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from alfred_trader.evolution import (
    PHASE4A_CANDIDATE_ID,
    PHASE4A_EXPERIMENT_ID,
    PHASE4A_GATE_SET_ID,
    PHASE4A_RESULT_ID,
    PHASE4A_RESULT_STATUS,
    CandidateArtifactType,
    CandidateStatus,
    CandidateArtifact,
    ComponentRegistration,
    ComponentRegistry,
    EvolutionMemory,
    ExperimentStatus,
    Phase4KnownResearchEvidence,
    Phase4ObservationFact,
    Severity,
    bootstrap_evolution_foundation,
    register_phase4_known_research,
)
from alfred_trader.evolution.bootstrap import FOUNDATION_EXPERIMENT_ID
from alfred_trader.evolution.models import AuditEventType, UNTOUCHED_TEST_COMPLETE


NOW = datetime(2026, 9, 22, 15, 0, tzinfo=timezone.utc)
START = datetime(2023, 11, 1, tzinfo=timezone.utc)
END = datetime(2024, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def memory(tmp_path: Path) -> EvolutionMemory:
    store = EvolutionMemory(tmp_path / "evolution.db")
    bootstrap_evolution_foundation(
        store,
        phase3_artifact_root=tmp_path / "missing-phase3-artifacts",
        include_demonstration=False,
    )
    return store


def _write_result_artifact(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "phase4-known-research.json"
    path.write_text(
        '{"evaluation":"KNOWN_RESEARCH_PERIOD","phase":"PHASE_4A",'
        '"symbols":["BTCUSDT","ETHUSDT","SOLUSDT"]}',
        encoding="utf-8",
    )
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _evidence(tmp_path: Path) -> Phase4KnownResearchEvidence:
    artifact, artifact_hash = _write_result_artifact(tmp_path)
    dataset_keys = tuple(
        f"{symbol}:{dataset_type}:15m"
        for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT")
        for dataset_type in ("perpetual_candles", "mark_price", "funding")
    )
    return Phase4KnownResearchEvidence(
        recorded_at=NOW,
        period_start=START,
        period_end=END,
        symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT"),
        timeframes=("15m",),
        dataset_versions={key: "binance-usdm-v1" for key in dataset_keys},
        dataset_fingerprints={
            key: hashlib.sha256(key.encode("utf-8")).hexdigest()
            for key in dataset_keys
        },
        source_references=(
            "Binance USD-M public continuous klines",
            "Binance USD-M public mark-price klines",
            "Binance USD-M public funding-rate history",
        ),
        result_artifact_path=artifact,
        result_artifact_sha256=artifact_hash,
        code_version="phase4a-test-code-v1",
        implementation_configuration={
            "margin_mode": "ISOLATED",
            "maintenance_margin_model": "APPROXIMATED",
            "same_timestamp_funding_order": "existing_position_then_funding_then_exit_entry",
        },
        execution_cost_assumptions={
            "taker_fee_bps": 5.0,
            "spread_bps": 2.0,
            "slippage_bps": 1.0,
            "liquidation_fee_model": "CONSERVATIVE_APPROXIMATION",
        },
        risk_engine_configuration_reference="protected-constitution-v1",
        integrity_checks={
            "point_in_time_integrity": True,
            "funding_reconciliation": True,
            "dataset_fingerprint_integrity": True,
            "protected_constitution_unchanged": True,
            "real_trading_disabled": True,
        },
        result_metrics={
            "net_pnl": -123.45,
            "trade_count": 42,
            "fees": 48.0,
            "slippage": 9.5,
            "funding": -3.25,
        },
        symbol_results={
            "BTCUSDT": {"net_return": -0.01, "net_funding": -1.0},
            "ETHUSDT": {"net_return": -0.02, "net_funding": -0.75},
            "SOLUSDT": {"net_return": -0.03, "net_funding": -1.5},
        },
        observations=(
            Phase4ObservationFact(
                observation_id="P4-O-0001",
                component="BACKTEST_ACCOUNTING",
                category="FUNDING_ATTRIBUTION",
                severity=Severity.MEDIUM,
                summary=(
                    "Funding changed net PnL by -3.25 USDT across the recorded known "
                    "research comparison."
                ),
                metrics={"net_funding": -3.25},
                evidence=(
                    "The fingerprinted result artifact reconciles funding separately from fees.",
                ),
            ),
            Phase4ObservationFact(
                observation_id="P4-O-0002",
                component="DERIVATIVES_DATA",
                category="DATA_PROVENANCE",
                severity=Severity.INFO,
                summary="All evaluated derivatives datasets have versioned SHA-256 fingerprints.",
                metrics={"dataset_count": len(dataset_keys)},
                evidence=(
                    "Perpetual candles, mark-price data, and funding events were fingerprinted.",
                ),
            ),
        ),
        limitations=(
            "The maintenance-margin model is an approximation, not exact historical Binance tiers.",
            "The interval is known research evidence, not an untouched promotion test.",
        ),
    )


def test_phase4_registration_is_exact_idempotent_and_never_promotes(
    memory: EvolutionMemory, tmp_path: Path
) -> None:
    evidence = _evidence(tmp_path)
    foundation_before = memory.get_experiment(FOUNDATION_EXPERIMENT_ID)

    first = register_phase4_known_research(memory, evidence)
    counts_after_first = {
        table: memory.count(table)
        for table in (
            "experiments",
            "experiment_results",
            "candidate_artifacts",
            "promotion_gate_sets",
            "promotion_decisions",
            "champion_history",
            "observations",
            "audit_events",
        )
    }
    second = register_phase4_known_research(memory, evidence)

    assert first.created_records > 0
    assert second.created_records == 0
    assert first.experiment == second.experiment
    assert first.candidate == second.candidate
    assert first.result == second.result
    assert counts_after_first == {
        table: memory.count(table) for table in counts_after_first
    }

    assert memory.get_experiment(FOUNDATION_EXPERIMENT_ID) == foundation_before
    assert foundation_before.status is ExperimentStatus.PLANNED
    assert foundation_before.manifest is None

    experiment = memory.get_experiment(PHASE4A_EXPERIMENT_ID)
    gate_set = memory.get_gate_set(PHASE4A_GATE_SET_ID)
    candidate = memory.get_candidate(PHASE4A_CANDIDATE_ID)
    registration = next(
        item
        for item in memory.list_component_registrations()
        if item.candidate_id == PHASE4A_CANDIDATE_ID
    )
    result = memory.get_experiment_result(PHASE4A_RESULT_ID)

    assert experiment.status is ExperimentStatus.VALIDATING
    assert experiment.manifest is not None
    assert experiment.manifest_frozen_at == NOW
    assert experiment.manifest.dataset_fingerprints == evidence.dataset_fingerprints
    assert (
        experiment.manifest.execution_cost_assumptions
        == evidence.execution_cost_assumptions
    )
    assert (
        experiment.manifest.risk_engine_configuration_reference
        == evidence.risk_engine_configuration_reference
    )
    assert experiment.untouched_test_opened_at is None
    assert experiment.untouched_candidate_id is None
    assert gate_set.frozen_at == NOW
    assert gate_set.untouched_test_opened_at is None
    assert candidate.status is CandidateStatus.CANDIDATE
    assert candidate.artifact_location == str(evidence.result_artifact_path.resolve())
    assert candidate.configuration["manifest_fingerprint"] == experiment.manifest.fingerprint
    assert candidate.configuration["dataset_fingerprints"] == evidence.dataset_fingerprints
    assert (
        candidate.configuration["execution_cost_assumptions"]
        == evidence.execution_cost_assumptions
    )
    assert registration.status is CandidateStatus.CANDIDATE
    assert not registration.active
    assert result.test_status == PHASE4A_RESULT_STATUS
    assert result.test_status != UNTOUCHED_TEST_COMPLETE
    assert result.funding == -3.25
    assert result.regime_results["manifest_fingerprint"] == experiment.manifest.fingerprint
    assert not memory.list_promotion_decisions()
    assert not memory.list_champion_history()
    assert ComponentRegistry(memory).champion(
        CandidateArtifactType.DERIVATIVES_FOUNDATION
    ) is None
    assert not any(
        event.event_type is AuditEventType.UNTOUCHED_TEST_OPENED
        and event.entity_id == PHASE4A_EXPERIMENT_ID
        for event in memory.list_audit_events()
    )


def test_phase4_registration_verifies_result_artifact_before_any_write(
    memory: EvolutionMemory, tmp_path: Path
) -> None:
    evidence = _evidence(tmp_path)
    evidence.result_artifact_path.write_text("changed after hashing", encoding="utf-8")
    before = {
        table: memory.count(table)
        for table in ("experiments", "experiment_results", "observations", "audit_events")
    }

    with pytest.raises(ValueError, match="fingerprint mismatch"):
        register_phase4_known_research(memory, evidence)

    assert before == {table: memory.count(table) for table in before}
    with pytest.raises(KeyError):
        memory.get_experiment(PHASE4A_EXPERIMENT_ID)


def test_phase4_registration_rejects_changed_evidence_instead_of_overwriting(
    memory: EvolutionMemory, tmp_path: Path
) -> None:
    evidence = _evidence(tmp_path)
    register_phase4_known_research(memory, evidence)
    before_observation = memory.get_observation("P4-O-0001")
    changed_fact = replace(
        evidence.observations[0],
        summary="A different conclusion must use a new observation ID.",
    )
    changed = replace(
        evidence,
        observations=(changed_fact, evidence.observations[1]),
    )
    before_audits = memory.list_audit_events()

    with pytest.raises(ValueError, match="already contains different evidence"):
        register_phase4_known_research(memory, changed)

    assert memory.get_observation("P4-O-0001") == before_observation
    assert memory.list_audit_events() == before_audits


def test_phase4_evidence_requires_complete_integrity_and_exact_symbol_results(
    tmp_path: Path,
) -> None:
    evidence = _evidence(tmp_path)
    incomplete_checks = dict(evidence.integrity_checks)
    incomplete_checks["real_trading_disabled"] = False
    with pytest.raises(ValueError, match="exactly true"):
        replace(evidence, integrity_checks=incomplete_checks)

    with pytest.raises(ValueError, match="exactly the declared symbols"):
        replace(
            evidence,
            symbol_results={"BTCUSDT": evidence.symbol_results["BTCUSDT"]},
        )


def test_phase4_evidence_cannot_override_protected_configuration(tmp_path: Path) -> None:
    evidence = _evidence(tmp_path)
    with pytest.raises(ValueError, match="Protected Constitution"):
        replace(
            evidence,
            implementation_configuration={"maximum_leverage": 20},
        )

    with pytest.raises(ValueError, match="Protected Constitution"):
        replace(
            evidence,
            execution_cost_assumptions={"nested": {"risk_engine_final_veto": True}},
        )


def test_phase4_evidence_rejects_incomplete_or_actionable_contracts(
    tmp_path: Path,
) -> None:
    evidence = _evidence(tmp_path)

    with pytest.raises(ValueError, match="before its research period ends"):
        replace(evidence, recorded_at=END - timedelta(seconds=1))
    with pytest.raises(ValueError, match="current Protected Constitution"):
        replace(evidence, risk_engine_configuration_reference="risk-config-unfrozen")
    with pytest.raises(ValueError, match="autonomous-action switches"):
        replace(
            evidence,
            implementation_configuration={
                **evidence.implementation_configuration,
                "automatic_promotion": False,
            },
        )
    with pytest.raises(ValueError, match="must be finite"):
        replace(evidence, result_metrics={"net_pnl": float("nan")})


def test_phase4_registration_requires_a_nonempty_fingerprinted_result(
    memory: EvolutionMemory, tmp_path: Path
) -> None:
    evidence = _evidence(tmp_path)
    empty = tmp_path / "empty-result.json"
    empty.write_bytes(b"")
    empty_evidence = replace(
        evidence,
        result_artifact_path=empty,
        result_artifact_sha256=hashlib.sha256(b"").hexdigest(),
    )
    before = {
        table: memory.count(table)
        for table in ("experiments", "experiment_results", "candidate_artifacts")
    }

    with pytest.raises(ValueError, match="cannot be empty"):
        register_phase4_known_research(memory, empty_evidence)

    assert before == {table: memory.count(table) for table in before}


def test_phase4_registration_never_changes_an_existing_component_champion(
    memory: EvolutionMemory, tmp_path: Path
) -> None:
    existing = CandidateArtifact(
        candidate_id="C-P4-EXISTING-CHAMPION",
        component_type=CandidateArtifactType.DERIVATIVES_FOUNDATION,
        version="derivatives-foundation-existing-v1",
        parent_champion_version=None,
        experiment_id=FOUNDATION_EXPERIMENT_ID,
        artifact_location="artifacts/existing-derivatives-foundation.json",
        configuration={"source": "test fixture"},
        created_at=NOW - timedelta(days=1),
        status=CandidateStatus.CHAMPION,
    )
    memory.save_candidate(existing)
    memory.save_component_registration(
        ComponentRegistration(
            candidate_id=existing.candidate_id,
            component_type=existing.component_type,
            status=CandidateStatus.CHAMPION,
            version=existing.version,
            updated_at=existing.created_at,
            active=True,
        )
    )
    registry = ComponentRegistry(memory)
    champion_before = registry.champion(CandidateArtifactType.DERIVATIVES_FOUNDATION)

    register_phase4_known_research(memory, _evidence(tmp_path))

    assert registry.champion(CandidateArtifactType.DERIVATIVES_FOUNDATION) == champion_before
    assert not memory.list_promotion_decisions()
    assert not memory.list_champion_history()
