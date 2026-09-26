from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from alfred_trader.derivatives.readiness import (
    ComponentArchiveSnapshot,
    ReadinessComponent,
    evaluate_derivatives_data_readiness,
)
from alfred_trader.derivatives.reliability import (
    COLLECTOR_RELIABILITY_POLICY_VERSION,
    ArchiveSizeSample,
    CollectorReliabilityPolicy,
    CollectorReliabilitySnapshot,
    CollectorReliabilityStatus,
    evaluate_collector_reliability,
    evaluate_future_derivatives_ml_readiness,
    project_archive_growth,
    project_archive_growth_from_daily_summaries,
    reliability_snapshot_from_daily_summary,
)
from alfred_trader.evolution.bootstrap import (
    FOUNDATION_HYPOTHESIS_ID,
    bootstrap_evolution_foundation,
)
from alfred_trader.evolution.experiments import ExperimentService
from alfred_trader.evolution.gates import PromotionGateEngine
from alfred_trader.evolution.memory import EvolutionMemory
from alfred_trader.evolution.models import (
    AuditActor,
    ChangeLevel,
    Experiment,
    ExperimentStatus,
    GateDefinition,
    GateType,
    PromotionGateSet,
    Severity,
)
from alfred_trader.evolution.phase4b import (
    PHASE4B_EXPERIMENT_ID,
    PHASE4B_GATE_SET_ID,
)
from alfred_trader.evolution.phase4d import (
    register_phase4d_reliability_observation,
)


UTC = timezone.utc
NOW = datetime(2026, 9, 26, tzinfo=UTC)
START = NOW - timedelta(days=1)
STREAMS = {
    f"{symbol}:{stream}": "HEALTHY"
    for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    for stream in (
        "OPEN_INTEREST",
        "TAKER",
        "AGGREGATE_TRADE",
        "LIQUIDATION",
        "ORDERBOOK",
        "FUNDING",
    )
}


def _snapshot(**updates) -> CollectorReliabilitySnapshot:
    values = {
        "archive_id": "archive-public-v1",
        "interval_start": START,
        "interval_end": NOW,
        "service_uptime_pct": 99.9,
        "storage_integrity_ok": True,
        "fingerprint_integrity_ok": True,
        "critical_unresolved_gap_count": 0,
        "critical_alert_count": 0,
        "stream_health": STREAMS,
        "expected_stream_count": len(STREAMS),
    }
    values.update(updates)
    return CollectorReliabilitySnapshot(**values)


def _report(**updates):
    return evaluate_collector_reliability(
        _snapshot(**updates),
        evaluated_at=NOW,
    )


def _data_readiness(*, ready: bool):
    start = NOW - timedelta(days=91 if ready else 5)
    rows = tuple(
        ComponentArchiveSnapshot(
            symbol=symbol,
            component=component,
            archive_start=start,
            archive_end=NOW,
            row_count=10_000,
            coverage=0.99,
            gap_pct=0.0,
            valid_coverage=(
                0.99 if component is ReadinessComponent.ORDERBOOK else None
            ),
        )
        for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT")
        for component in ReadinessComponent
    )
    return evaluate_derivatives_data_readiness(
        rows,
        observed_regime_count=3,
        evaluated_at=NOW,
    )


def _memory(tmp_path) -> EvolutionMemory:
    memory = EvolutionMemory(tmp_path / "evolution.sqlite3")
    bootstrap_evolution_foundation(
        memory,
        phase3_artifact_root=tmp_path / "missing",
        include_demonstration=False,
    )
    ExperimentService(memory).create(
        Experiment(
            experiment_id=PHASE4B_EXPERIMENT_ID,
            hypothesis_id=FOUNDATION_HYPOTHESIS_ID,
            created_at=NOW,
            target_component="DERIVATIVES_DATA",
            baseline_version="technical-v1",
            candidate_version="derivatives-v1",
            status=ExperimentStatus.PLANNED,
            symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT"),
            timeframes=("15m",),
            train_period="NOT_DEFINED",
            calibration_period="NOT_DEFINED",
            validation_period="NOT_DEFINED",
            untouched_test_period="NOT_OPENED",
            feature_version="derivatives-features-v1",
            label_version="NOT_DEFINED",
            model_version="NOT_TRAINED",
            configuration={
                "data_status": "DATA_ACCUMULATING",
                "training_permitted": False,
            },
            primary_metrics=("data_coverage",),
            secondary_metrics=(),
            promotion_gate_set_id=PHASE4B_GATE_SET_ID,
            created_by=AuditActor.SYSTEM.value,
            change_level=ChangeLevel.LEVEL_B_SANDBOX_EXPERIMENT,
        )
    )
    PromotionGateEngine(memory).create(
        PromotionGateSet(
            gate_set_id=PHASE4B_GATE_SET_ID,
            experiment_id=PHASE4B_EXPERIMENT_ID,
            created_at=NOW,
            gates=(
                GateDefinition(
                    "coverage",
                    "coverage",
                    GateType.MINIMUM,
                    "coverage",
                    0.95,
                    "Data gate",
                ),
            ),
        )
    )
    return memory


def test_collector_reliability_policy_is_versioned_and_fingerprinted():
    policy = CollectorReliabilityPolicy()
    assert policy.version == COLLECTOR_RELIABILITY_POLICY_VERSION
    assert len(policy.fingerprint) == 64
    with pytest.raises(ValueError, match="new policy version"):
        CollectorReliabilityPolicy(version="collector-reliability-v2")


def test_archive_growth_projection_uses_observed_elapsed_time():
    projection = project_archive_growth(
        (
            ArchiveSizeSample(START, 5_000_000_000),
            ArchiveSizeSample(NOW, 6_000_000_000),
        )
    )
    assert projection.available
    assert projection.bytes_per_day == pytest.approx(1_000_000_000)
    assert projection.projected_gb_30_days == pytest.approx(30.0)
    assert projection.projected_gb_90_days == pytest.approx(90.0)


def test_archive_growth_never_hides_conflicts_or_shrinkage():
    with pytest.raises(ValueError, match="Conflicting"):
        project_archive_growth(
            (
                ArchiveSizeSample(START, 1),
                ArchiveSizeSample(START, 2),
            )
        )
    with pytest.raises(ValueError, match="decreased"):
        project_archive_growth(
            (
                ArchiveSizeSample(START, 2),
                ArchiveSizeSample(NOW, 1),
            )
        )


def test_archive_growth_consumes_daily_summary_contract_without_store_coupling():
    projection = project_archive_growth_from_daily_summaries(
        (
            SimpleNamespace(day=date(2026, 9, 24), archive_bytes=2_000_000_000),
            SimpleNamespace(day=date(2026, 9, 25), archive_bytes=2_500_000_000),
        )
    )
    assert projection.bytes_per_day == pytest.approx(500_000_000)
    assert projection.gb_90_days == pytest.approx(45.0)


def test_reliability_gate_passes_only_with_all_process_integrity_evidence():
    report = _report()
    assert report.status is CollectorReliabilityStatus.PASS
    assert report.passed
    assert report.healthy_stream_pct == 100.0
    assert all(report.checks.values())
    assert len(report.fingerprint) == 64


@pytest.mark.parametrize(
    ("updates", "failed_check"),
    (
        ({"service_uptime_pct": 98.99}, "minimum_service_uptime"),
        ({"storage_integrity_ok": False}, "storage_integrity"),
        ({"fingerprint_integrity_ok": False}, "fingerprint_integrity"),
        ({"critical_unresolved_gap_count": 1}, "critical_unresolved_gaps"),
        ({"critical_alert_count": 1}, "critical_alerts"),
        (
            {
                "stream_health": {**STREAMS, "BTCUSDT:ORDERBOOK": "DEGRADED"},
            },
            "source_stream_health",
        ),
    ),
)
def test_reliability_gate_fails_closed_for_each_required_dimension(
    updates, failed_check
):
    report = _report(**updates)
    assert report.status is CollectorReliabilityStatus.FAIL
    assert report.checks[failed_check] is False
    assert report.failed_reasons


def test_source_limited_is_an_explicit_acceptable_stream_state():
    health = dict(STREAMS)
    health["SOLUSDT:LIQUIDATION"] = "SOURCE_LIMITED"
    assert _report(stream_health=health).passed


def test_daily_summary_adapter_fails_closed_on_unresolved_gaps():
    summary = SimpleNamespace(
        day=date(2026, 9, 25),
        archive_id="archive-public-v1",
        service_uptime_pct=99.5,
        unresolved_gap_count=1,
        critical_alert_count=0,
        policy_version="daily-operations-v1",
        fingerprint="f" * 64,
    )
    snapshot = reliability_snapshot_from_daily_summary(
        summary,
        storage_integrity_ok=True,
        fingerprint_integrity_ok=True,
        stream_health=STREAMS,
    )
    assert snapshot.critical_unresolved_gap_count == 1
    assert not evaluate_collector_reliability(
        snapshot, evaluated_at=NOW
    ).passed


def test_future_ml_requires_data_readiness_and_collector_reliability():
    both = evaluate_future_derivatives_ml_readiness(
        _data_readiness(ready=True), _report()
    )
    assert both.ready_for_future_derivatives_ml

    unreliable = evaluate_future_derivatives_ml_readiness(
        _data_readiness(ready=True), _report(critical_alert_count=1)
    )
    assert not unreliable.ready_for_future_derivatives_ml
    assert unreliable.derivatives_data_ready
    assert not unreliable.collector_reliability_passed

    insufficient = evaluate_future_derivatives_ml_readiness(
        _data_readiness(ready=False), _report()
    )
    assert not insufficient.ready_for_future_derivatives_ml
    assert not insufficient.derivatives_data_ready
    assert insufficient.collector_reliability_passed


def test_combined_readiness_rejects_tampered_policy_identity():
    report = _data_readiness(ready=True)
    tampered = replace(report, policy_version="derivatives-readiness-v1")
    with pytest.raises(ValueError, match="current derivatives"):
        evaluate_future_derivatives_ml_readiness(tampered, _report())


def test_phase4d_observation_is_idempotent_factual_and_non_promotional(tmp_path):
    memory = _memory(tmp_path)
    before = {
        table: memory.count(table)
        for table in (
            "experiment_results",
            "candidate_artifacts",
            "promotion_decisions",
            "champion_history",
            "training_jobs",
            "training_results",
        )
    }
    first = register_phase4d_reliability_observation(memory, _report())
    second = register_phase4d_reliability_observation(memory, _report())

    assert first.created and not second.created
    assert first.observation == second.observation
    assert first.observation.severity is Severity.LOW
    assert first.observation.metrics["training_permitted"] is False
    assert first.observation.metrics["automatic_model_action"] is False
    assert memory.get_experiment(PHASE4B_EXPERIMENT_ID).status is ExperimentStatus.PLANNED
    assert {
        table: memory.count(table) for table in before
    } == before


def test_phase4d_failed_integrity_observation_is_high_severity_only(tmp_path):
    memory = _memory(tmp_path)
    registration = register_phase4d_reliability_observation(
        memory,
        _report(fingerprint_integrity_ok=False),
    )
    assert registration.observation.severity is Severity.HIGH
    assert "no model action" in registration.observation.summary
    assert not memory.list_candidates()
    assert not memory.list_experiment_results()
    assert not memory.list_promotion_decisions()
    assert memory.count("training_jobs") == 0
    assert memory.count("training_results") == 0
