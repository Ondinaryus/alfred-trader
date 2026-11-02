"""Manual READY reports with temporary databases and immutable evidence only."""

from dataclasses import replace
from datetime import timedelta
import hashlib
import sqlite3

import pytest

from alfred_trader.evolution.memory import EvolutionMemory
from alfred_trader.evolution.outcome_contracts import FrozenResearchCohort, OutcomeEligibilityPolicy
from alfred_trader.evolution.phase10 import CompleteOutcomeAdapter
from alfred_trader.evolution.readiness import ForbiddenEvidenceRegister, cohort_readiness
from alfred_trader.evolution.research_v2 import ManualCohortResearch
from alfred_trader.phase10.performance import _metrics
from alfred_trader.phase10.position_contracts import OutcomeQuality, ShadowTrack
from alfred_trader.phase10.position_store import PositionOutcomeStore
from test_phase10_position_outcomes import T0, _make_outcome


@pytest.fixture
def ready(tmp_path):
    source = PositionOutcomeStore(tmp_path / "v2.db")
    memory = EvolutionMemory(tmp_path / "evolution.db")
    policy = OutcomeEligibilityPolicy("complete-research", "v1", T0)
    adapter = CompleteOutcomeAdapter(source.path, memory)
    adapter.activate(policy, observed_at=T0)
    outcomes = tuple(_make_outcome(position_id=f"pos-{i}", position_outcome_id=f"out-{i}",
        close_time=T0 + timedelta(days=1 + 30 * i / 99), net_pnl=-1 if i % 3 == 0 else 2,
        r_multiple=-.5 if i % 3 == 0 else 1, symbol="BTCUSDT" if i < 70 else "ETHUSDT",
        regime_at_entry=None if i >= 80 else "TREND", total_fees=None, estimated_slippage=None,
        gross_pnl=None, entry_fee=None, exit_fees=None) for i in range(100))
    for row in outcomes:
        source.save_position_outcome(row)
    cutoff = T0 + timedelta(days=32)
    adapter.ingest(observed_at=cutoff)
    receipts = adapter.research.receipts(adapter.source_id)
    cohort = FrozenResearchCohort("cohort", adapter.source_id, policy.policy_id, policy.version,
        cutoff, "BASELINE", receipts[0].model_versions,
        tuple((r.source_outcome_id, r.source_fingerprint) for r in receipts),
        tuple((r.source_outcome_id, "RESEARCH") for r in receipts))
    adapter.research.freeze(cohort)
    # In this synthetic test there are no frozen/opened windows. Real invocations
    # must provide the actual complete forbidden register, including Phase 10.
    register = ForbiddenEvidenceRegister("test-inventory-v1", (), inventory_complete=True)
    return source, memory, adapter, policy, cohort, outcomes, receipts, register


def evaluate(ready, **overrides):
    _, _, _, policy, cohort, outcomes, receipts, register = ready
    values = dict(cohort=cohort, policy=policy, receipts=receipts, outcomes=outcomes,
                  register=register, excluded_ids=())
    values.update(overrides)
    return cohort_readiness(**values)


def test_ready_boundary_bucket_and_performance_definitions(ready):
    source, memory, _, _, cohort, outcomes, _, register = ready
    assert evaluate(ready).status == "READY"
    assert evaluate(ready, bucket=("symbol", "ETHUSDT")).bucket_ready  # Exactly 30.
    before = hashlib.sha256(source.path.read_bytes()).hexdigest()
    result = ManualCohortResearch(str(source.path), memory).report(cohort.cohort_id, register=register)
    assert result.readiness.status == "READY" and result.created
    assert result.observation.metrics["performance"] == _metrics(outcomes)
    assert result.observation.metrics["complete_count"] == 100
    assert result.observation.metrics["regime_distribution"]["UNAVAILABLE"] == 20
    assert result.diagnosis.metrics["cost_patterns"] == dict.fromkeys(
        ("entry_fee", "exit_fees", "total_fees", "estimated_slippage"))
    assert result.diagnosis.metrics["drawdown"] is None
    assert result.diagnosis.metrics["longest_close_order_runs"] == {"WIN": 2, "LOSS": 1, "BREAKEVEN": 0}
    assert hashlib.sha256(source.path.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("missing", ["cohort", "policy", "receipts", "outcomes", "excluded_ids", "register"])
def test_unavailable_readiness_evidence(ready, missing):
    result = evaluate(ready, **{missing: None})
    assert result.status == "NOT_READY" and "UNAVAILABLE_READINESS_EVIDENCE" in result.reasons
    assert result.eligible_count is None


def test_count_duration_and_bucket_gates(ready):
    _, _, _, policy, cohort, outcomes, receipts, _ = ready
    smaller = replace(cohort, members=cohort.members[:-1], split_roles=cohort.split_roles[:-1], fingerprint="")
    assert "INSUFFICIENT_COMPLETE_OUTCOMES" in evaluate(ready, cohort=smaller).reasons
    assert "INSUFFICIENT_OBSERVED_DAYS" in evaluate(ready, policy=replace(policy, research_days=31)).reasons
    assert "INSUFFICIENT_BUCKET_COUNT" in evaluate(ready, bucket=("direction", "SHORT")).reasons
    assert "UNAVAILABLE_BUCKET_EVIDENCE" in evaluate(ready, bucket=("regime_at_entry", "UNKNOWN")).reasons
    assert "UNAVAILABLE_BUCKET_EVIDENCE" in evaluate(ready, bucket=("unsupported", "BTCUSDT")).reasons
    assert "UNAVAILABLE_FORBIDDEN_EVIDENCE_REGISTER" in evaluate(ready,
        register=replace(ready[-1], inventory_complete=False)).reasons


@pytest.mark.parametrize("field,value,reason", [
    ("source_fingerprint", None, "MISSING_PROVENANCE"),
    ("entry_model_version", "other", "MIXED_TRACK_MODEL_SCOPE"),
    ("track", ShadowTrack.CHALLENGER, "MIXED_TRACK_MODEL_SCOPE"),
    ("r_multiple", None, "INVALID_OR_UNAVAILABLE_REQUIRED_LABELS"),
    ("net_pnl", float("nan"), "INVALID_OR_UNAVAILABLE_REQUIRED_LABELS"),
    ("duration_seconds", float("inf"), "INVALID_NONFINITE_METRICS"),
    ("quality", OutcomeQuality.PARTIAL, "NOT_COMPLETE"),
    ("quality", OutcomeQuality.INVALID, "NOT_COMPLETE"),
])
def test_invalid_member_gates(ready, field, value, reason):
    rows = ready[5]
    changed = replace(rows[0], **{field: value}, fingerprint="")
    result = evaluate(ready, outcomes=(changed, *rows[1:]))
    assert result.status == "NOT_READY" and reason in result.reasons


def test_membership_scope_cutoff_exclusion_and_forbidden_gates(ready):
    _, _, _, policy, cohort, rows, receipts, register = ready
    identity = rows[0].position_outcome_id
    assert "PRE_ACTIVATION_EXCLUDED_EVIDENCE" in evaluate(ready, excluded_ids=(identity,)).reasons
    assert "POST_CUTOFF_EVIDENCE" in evaluate(ready,
        receipts=tuple(replace(r, first_observed_at=cohort.cutoff + timedelta(days=1)) for r in receipts)).reasons
    assert "FORBIDDEN_EVIDENCE_WINDOW" in evaluate(ready,
        register=replace(register, outcome_ids=(identity,))).reasons
    assert "FORBIDDEN_EVIDENCE_WINDOW" in evaluate(ready,
        register=replace(register, windows=(("phase10-frozen", T0, T0 + timedelta(days=1)),))).reasons
    assert "POLICY_MISMATCH" in evaluate(ready, policy=replace(policy, version="v2")).reasons
    assert "UNAVAILABLE_READINESS_EVIDENCE" in evaluate(ready, outcomes=rows[1:]).reasons
    assert "EVIDENCE_FINGERPRINT_CONFLICT" in evaluate(ready,
        receipts=tuple(replace(r, source_fingerprint="wrong") for r in receipts)).reasons
    assert "MIXED_TRACK_MODEL_SCOPE" in evaluate(ready,
        receipts=tuple(replace(r, model_versions=("other", "exit", "risk")) for r in receipts)).reasons


def test_january_2024_always_forbidden(ready):
    from datetime import datetime, timezone
    rows = ready[5]
    row = replace(rows[0], decision_time=datetime(2024, 1, 31, tzinfo=timezone.utc), fingerprint="")
    assert "FORBIDDEN_EVIDENCE_WINDOW" in evaluate(ready, outcomes=(row, *rows[1:])).reasons
    cohort = ready[4]
    reserved = replace(cohort, split_roles=tuple((identity, "UNTOUCHED_TEST") for identity, _ in cohort.members), fingerprint="")
    assert "FORBIDDEN_EVIDENCE_WINDOW" in evaluate(ready, cohort=reserved).reasons


def test_aggregate_overflow_and_duplicate_evidence_fail_closed(ready):
    rows = ready[5]
    huge = tuple(replace(row, net_pnl=1e308, fingerprint="") for row in rows)
    assert "INVALID_NONFINITE_METRICS" in evaluate(ready, outcomes=huge).reasons
    assert "DUPLICATE_READINESS_EVIDENCE" in evaluate(ready, outcomes=(*rows, rows[0])).reasons


def test_ready_only_deterministic_append_reports_no_lifecycle_actions(ready):
    source, memory, adapter, _, cohort, _, _, register = ready
    service = ManualCohortResearch(str(source.path), memory)
    assert service.report(cohort.cohort_id, register=None).readiness.status == "NOT_READY"
    assert memory.count("observations") == 0
    first = service.report(cohort.cohort_id, register=register)
    audit_count = memory.count("audit_events")
    second = ManualCohortResearch(str(source.path), EvolutionMemory(memory.db_path)).report(cohort.cohort_id, register=register)
    assert first.observation == second.observation and first.diagnosis == second.diagnosis
    assert not second.created and memory.count("observations") == 2
    assert memory.count("audit_events") == audit_count
    assert adapter.research.cohort(cohort.cohort_id) == cohort
    for table in ("hypotheses", "experiments", "training_jobs", "training_results", "candidate_artifacts",
                  "shadow_comparisons", "promotion_decisions", "champion_history", "evolution_cycles"):
        assert memory.count(table) == 0
    with pytest.raises(ValueError, match="conflict"):
        service.report(cohort.cohort_id, register=replace(register, version="changed"))
    assert memory.count("observations") == 2 and memory.count("audit_events") == audit_count


def test_partial_future_and_nonmember_outcomes_never_enter_summary(ready):
    source, memory, adapter, _, cohort, _, _, register = ready
    for identity, quality, closed in (("partial", OutcomeQuality.PARTIAL, T0 + timedelta(days=1)),
        ("invalid", OutcomeQuality.INVALID, T0 + timedelta(days=1)),
        ("future", OutcomeQuality.COMPLETE, cohort.cutoff + timedelta(days=1))):
        source.save_position_outcome(_make_outcome(position_id=identity, position_outcome_id=identity,
            quality=quality, close_time=closed, net_pnl=999999))
    adapter.ingest(observed_at=cohort.cutoff)
    result = ManualCohortResearch(str(source.path), memory).report(cohort.cohort_id, register=register)
    assert result.observation.metrics["complete_count"] == 100
    assert result.observation.metrics["performance"]["net_pnl"] == 98
    assert result.observation.metrics["source_exclusion_counts_at_cutoff"] == {"NOT_COMPLETE": 2}


def test_missing_member_source_and_changed_payload_no_writes(ready):
    source, memory, _, _, cohort, _, _, register = ready
    with sqlite3.connect(source.path) as db:
        db.execute("DELETE FROM position_outcomes WHERE position_outcome_id='out-0'")
    result = ManualCohortResearch(str(source.path), memory).report(cohort.cohort_id, register=register)
    assert result.readiness.status == "NOT_READY" and result.observation is None
    assert memory.count("observations") == 0
