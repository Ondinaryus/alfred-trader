"""Manual hypotheses/frozen plans with prospective holdouts, no execution."""
from dataclasses import replace
from datetime import timedelta
import sqlite3

import pytest

from alfred_trader.evolution.memory import EvolutionMemory, _dumps
from alfred_trader.evolution.models import AuditActor, GateDefinition, GateType
from alfred_trader.evolution.outcome_contracts import FrozenResearchCohort, OutcomeEligibilityPolicy, digest
from alfred_trader.evolution.phase10 import CompleteOutcomeAdapter
from alfred_trader.evolution.plan_contracts import HypothesisBinding, ChronologicalSplit, ManualExperimentPlan
from alfred_trader.evolution.manual_plans import ManualResearchPlans
from alfred_trader.evolution.readiness import ForbiddenEvidenceRegister
from alfred_trader.evolution.research_v2 import ManualCohortResearch
from alfred_trader.phase10.position_store import PositionOutcomeStore
from test_phase10_position_outcomes import T0, _make_outcome


@pytest.fixture
def plans(tmp_path):
    source = PositionOutcomeStore(tmp_path / "v2.db")
    memory = EvolutionMemory(tmp_path / "evolution.db")
    adapter = CompleteOutcomeAdapter(source.path, memory)
    policy = OutcomeEligibilityPolicy("complete", "v1", T0)
    adapter.activate(policy, observed_at=T0)
    rows = []
    for i in range(100):
        decision = T0 + timedelta(days=i + 1)
        row = _make_outcome(position_id=f"pos-{i}", position_outcome_id=f"out-{i}", decision_time=decision,
            entry_time=decision + timedelta(minutes=1), close_time=decision + timedelta(hours=1), regime_at_entry="TREND")
        rows.append(row)
        source.save_position_outcome(row)
        adapter.ingest(observed_at=decision + timedelta(hours=2))
    cutoff = T0 + timedelta(days=101)
    receipts = adapter.research.receipts(adapter.source_id)
    cohort = FrozenResearchCohort("cohort", adapter.source_id, policy.policy_id, policy.version, cutoff,
        "BASELINE", receipts[0].model_versions, tuple((r.source_outcome_id, r.source_fingerprint) for r in receipts),
        tuple((r.source_outcome_id, "RESEARCH") for r in receipts))
    adapter.research.freeze(cohort)
    register = ForbiddenEvidenceRegister("synthetic-inventory", (), inventory_complete=True)
    report = ManualCohortResearch(str(source.path), memory).report(cohort.cohort_id, register=register)
    hypothesis = HypothesisBinding("H-manual", cohort.cohort_id, cohort.fingerprint, report.diagnosis.observation_id,
        digest(_dumps(report.diagnosis)), "ENTRY_POLICY", "Versioned policy has higher prospective expectancy R than the reference.",
        "expectancy_r", "INCREASE", "Reject if held-out expectancy R does not exceed the frozen reference gate.",
        cohort.track, cohort.model_versions, ("BTCUSDT",), ("TREND",), "researcher", cutoff + timedelta(hours=1))
    splits = (
        ChronologicalSplit("TRAIN", rows[0].decision_time, rows[49].close_time + timedelta(hours=1),
            rows[49].close_time + timedelta(hours=1), tuple(r.position_outcome_id for r in rows[:50])),
        ChronologicalSplit("VALIDATION", rows[50].decision_time, rows[-1].close_time + timedelta(hours=1),
            rows[-1].close_time + timedelta(hours=1), tuple(r.position_outcome_id for r in rows[50:])),
        ChronologicalSplit("UNTOUCHED_TEST", cutoff + timedelta(days=2), cutoff + timedelta(days=32), cutoff + timedelta(days=32)))
    plan = ManualExperimentPlan("E-manual", hypothesis.hypothesis_id, hypothesis.fingerprint,
        cohort.cohort_id, cohort.fingerprint, "entry-policy-v2-proposed", "pit-features-v1", "outcome-r-v1", "1h",
        splits, 3600, 3600, 42, (("fee_rate", .0005), ("slippage_bps", 1.0)),
        (("expectancy_r", "PerformanceEngine average R over COMPLETE outcomes"),),
        (GateDefinition("expectancy", "Positive expectancy", GateType.MINIMUM, "expectancy_r", .1, "Frozen manual rejection threshold"),),
        1, register.fingerprint, "researcher", hypothesis.created_at + timedelta(hours=1))
    return source, memory, adapter, register, hypothesis, plan


def service(plans):
    return ManualResearchPlans(str(plans[0].path), plans[1])


def test_ready_hypothesis_and_plan_reuse_existing_records_idempotent(plans):
    source, memory, adapter, register, hypothesis, plan = plans
    api = service(plans)
    assert api.create_hypothesis(hypothesis, register=register, actor=AuditActor.HUMAN)
    assert not api.create_hypothesis(hypothesis, register=register, actor=AuditActor.HUMAN)
    assert api.create_experiment(plan, register=register, actor=AuditActor.HUMAN)
    assert not api.create_experiment(plan, register=register, actor=AuditActor.HUMAN)
    experiment = memory.get_experiment(plan.experiment_id)
    assert experiment.status.value == "PLANNED" and experiment.manifest_frozen_at == plan.created_at
    assert experiment.configuration["training_permitted"] is False
    assert experiment.manifest.dataset_fingerprints["hypothesis"] == hypothesis.fingerprint
    assert experiment.manifest.dataset_fingerprints["cohort"] == hypothesis.cohort_fingerprint
    assert experiment.configuration["purge_seconds"] == 3600 and experiment.configuration["embargo_seconds"] == 3600
    assert experiment.configuration["trial_budget"] == 1
    assert memory.get_gate_set(experiment.promotion_gate_set_id).frozen_at == plan.created_at
    assert memory.get_hypothesis(hypothesis.hypothesis_id).statement == hypothesis.claim
    for table in ("training_jobs", "training_results", "experiment_results", "candidate_artifacts", "shadow_comparisons",
                  "promotion_decisions", "champion_history", "evolution_cycles"):
        assert memory.count(table) == 0
    assert adapter.research.cohort(hypothesis.cohort_id).fingerprint == hypothesis.cohort_fingerprint


@pytest.mark.parametrize("field", ["claim", "primary_metric", "rejection_criteria", "created_by", "version"])
def test_falsifiability_fields_required(plans, field):
    with pytest.raises(ValueError):
        replace(plans[4], **{field: ""})


def test_manual_only_no_automatic_hypotheses(plans):
    _, memory, _, register, hypothesis, plan = plans
    assert memory.count("hypotheses") == 0 and memory.count("experiments") == 0
    for actor in (AuditActor.SYSTEM, AuditActor.EVOLUTION_ENGINE, AuditActor.TRAINING_PIPELINE):
        with pytest.raises(ValueError, match="HUMAN"):
            service(plans).create_hypothesis(hypothesis, register=register, actor=actor)
        with pytest.raises(ValueError, match="HUMAN"):
            service(plans).create_experiment(plan, register=register, actor=actor)


def test_missing_diagnosis_not_ready_unknown_claim_and_bindings(plans):
    _, memory, _, register, hypothesis, _ = plans
    api = service(plans)
    for changed in (replace(hypothesis, cohort_fingerprint="wrong"), replace(hypothesis, diagnosis_fingerprint="wrong"),
                    replace(hypothesis, primary_metric="unavailable_metric"), replace(hypothesis, symbols=("SOLUSDT",))):
        with pytest.raises(ValueError):
            api.create_hypothesis(changed, register=register, actor=AuditActor.HUMAN)
    with pytest.raises(ValueError, match="NOT_READY"):
        api.create_hypothesis(hypothesis, register=replace(register, inventory_complete=False), actor=AuditActor.HUMAN)
    with sqlite3.connect(memory.db_path) as db:
        db.execute("DELETE FROM observations WHERE observation_id=?", (hypothesis.diagnosis_id,))
    with pytest.raises(ValueError, match="Existing deterministic"):
        api.create_hypothesis(hypothesis, register=register, actor=AuditActor.HUMAN)
    assert memory.count("hypotheses") == 0


def test_hypothesis_identity_and_plan_binding_conflicts(plans):
    _, memory, _, register, hypothesis, plan = plans
    api = service(plans)
    api.create_hypothesis(hypothesis, register=register, actor=AuditActor.HUMAN)
    with pytest.raises(ValueError, match="conflict"):
        api.create_hypothesis(replace(hypothesis, claim="Different falsifiable claim"), register=register, actor=AuditActor.HUMAN)
    with pytest.raises(ValueError, match="binding conflict"):
        api.create_experiment(replace(plan, hypothesis_fingerprint="wrong"), register=register, actor=AuditActor.HUMAN)
    assert memory.count("experiments") == 0


@pytest.mark.parametrize("failure", ["order", "availability", "membership", "purge", "embargo", "exposed"])
def test_split_safety_rejection(plans, failure):
    _, memory, _, register, hypothesis, plan = plans
    api = service(plans)
    api.create_hypothesis(hypothesis, register=register, actor=AuditActor.HUMAN)
    train, validation, test = plan.splits
    if failure == "order":
        with pytest.raises(ValueError):
            replace(plan, splits=(validation, train, test))
        return
    if failure == "availability":
        train = replace(train, availability_cutoff=train.end - timedelta(hours=1))
    if failure == "membership":
        train = replace(train, outcome_ids=train.outcome_ids[:-1])
    if failure == "purge":
        plan = replace(plan, purge_seconds=1)
    if failure == "embargo":
        plan = replace(plan, embargo_seconds=86400 * 2)
    if failure == "exposed":
        test = replace(test, outcome_ids=("out-0",))
    with pytest.raises(ValueError):
        api.create_experiment(replace(plan, splits=(train, validation, test)), register=register, actor=AuditActor.HUMAN)
    assert memory.count("experiments") == 0


def test_forbidden_and_previously_opened_test_rejection(plans):
    _, memory, _, register, hypothesis, plan = plans
    api = service(plans)
    api.create_hypothesis(hypothesis, register=register, actor=AuditActor.HUMAN)
    test = plan.splits[-1]
    forbidden = replace(register, windows=(("frozen-phase10", test.start, test.end),))
    cohort = api.research.adapter.research.cohort(hypothesis.cohort_id)
    with pytest.raises(ValueError, match="Forbidden"):
        api._split_proof(plan, cohort, forbidden)
    # A changed register also changes the deterministic diagnosis; this fails closed before creation.
    with pytest.raises(ValueError):
        api.create_experiment(replace(plan, forbidden_register_fingerprint=forbidden.fingerprint), register=forbidden, actor=AuditActor.HUMAN)
    api.create_experiment(plan, register=register, actor=AuditActor.HUMAN)
    old = memory.get_experiment(plan.experiment_id)
    memory.save_experiment(replace(old, untouched_test_opened_at=plan.created_at, untouched_candidate_id="already-exposed"))
    with pytest.raises(ValueError, match="Previously exposed"):
        api.create_experiment(replace(plan, experiment_id="E-second"), register=register, actor=AuditActor.HUMAN)


def test_frozen_plan_metrics_gates_budget_and_results_guard(plans):
    _, memory, _, register, hypothesis, plan = plans
    api = service(plans)
    api.create_hypothesis(hypothesis, register=register, actor=AuditActor.HUMAN)
    for kwargs in ({"trial_budget": 0}, {"gates": ()}, {"metric_definitions": ()}, {"cost_assumptions": ()}):
        with pytest.raises(ValueError):
            replace(plan, **kwargs)
    api.create_experiment(plan, register=register, actor=AuditActor.HUMAN)
    for changed in (replace(plan, seed=99), replace(plan, trial_budget=2), replace(plan, component_version="other")):
        with pytest.raises(ValueError, match="conflict"):
            api.create_experiment(changed, register=register, actor=AuditActor.HUMAN)
    experiment = memory.get_experiment(plan.experiment_id)
    with pytest.raises(ValueError, match="frozen"):
        memory.save_experiment(replace(experiment, configuration={**experiment.configuration, "trial_budget": 99}))
    # Orphan result simulates administrative evidence: must not overwrite/reuse its identity.
    with sqlite3.connect(memory.db_path) as db:
        db.execute("INSERT INTO experiment_results VALUES (?,?,?,?,?)", ("orphan", "E-orphan", plan.created_at.isoformat(), "FAILED", "{}"))
    with pytest.raises(ValueError, match="before any result"):
        api.create_experiment(replace(plan, experiment_id="E-orphan"), register=register, actor=AuditActor.HUMAN)


def test_plan_nested_metadata_is_immutable_and_unknowns_rejected(plans):
    plan = plans[-1]
    costs = [["fee_rate", .0005]]
    metrics = [["expectancy_r", "Existing COMPLETE average R"]]
    immutable = replace(plan, cost_assumptions=costs, metric_definitions=metrics)
    fingerprint = immutable.fingerprint
    costs[0][1] = 99
    metrics[0][1] = "changed"
    assert immutable.fingerprint == fingerprint
    for changes in ({"cost_assumptions": (("UNKNOWN", 0.0),)},
                    {"metric_definitions": (("expectancy_r", "UNAVAILABLE"),)}):
        with pytest.raises(ValueError):
            replace(plan, **changes)


def test_source_outside_cohort_already_exposes_prospective_test(plans):
    source, memory, _, register, hypothesis, plan = plans
    api = service(plans)
    api.create_hypothesis(hypothesis, register=register, actor=AuditActor.HUMAN)
    start = plan.splits[-1].start
    source.save_position_outcome(_make_outcome(position_id="exposed", position_outcome_id="exposed",
        decision_time=start, entry_time=start + timedelta(minutes=1), close_time=start + timedelta(hours=1)))
    with pytest.raises(ValueError, match="Already observed"):
        api.create_experiment(plan, register=register, actor=AuditActor.HUMAN)
    assert memory.count("experiments") == 0


def test_split_second_read_fingerprint_conflict_fails_closed(plans, monkeypatch):
    _, memory, _, register, hypothesis, plan = plans
    api = service(plans)
    api.create_hypothesis(hypothesis, register=register, actor=AuditActor.HUMAN)
    original = api.research.adapter._snapshot
    calls = 0
    def changed_snapshot():
        nonlocal calls
        calls += 1
        rows = original()
        if calls >= 3:  # Both READY validations succeeded; split re-read now conflicts.
            return (replace(rows[0], net_pnl=999, fingerprint=""), *rows[1:])
        return rows
    monkeypatch.setattr(api.research.adapter, "_snapshot", changed_snapshot)
    with pytest.raises(ValueError, match="fingerprint/provenance"):
        api.create_experiment(plan, register=register, actor=AuditActor.HUMAN)
    assert memory.count("experiments") == 0


@pytest.mark.parametrize("period", ["unknown", "2026-12-31/2026-01-01"])
def test_unknown_or_reversed_opened_holdout_fails_closed(plans, period):
    _, memory, _, register, hypothesis, plan = plans
    api = service(plans)
    api.create_hypothesis(hypothesis, register=register, actor=AuditActor.HUMAN)
    api.create_experiment(plan, register=register, actor=AuditActor.HUMAN)
    old = memory.get_experiment(plan.experiment_id)
    # Administrative corruption of temporary evidence only: public APIs cannot rewrite this.
    with sqlite3.connect(memory.db_path) as db:
        altered = replace(old, untouched_test_period=period,
            untouched_test_opened_at=plan.created_at, untouched_candidate_id="exposed")
        db.execute("UPDATE experiments SET payload_json=? WHERE experiment_id=?", (_dumps(altered), plan.experiment_id))
    with pytest.raises(ValueError, match="NOT_READY"):
        api.create_experiment(replace(plan, experiment_id="E-second"), register=register, actor=AuditActor.HUMAN)


def test_protected_controls_cannot_be_disguised_as_costs(plans):
    _, memory, _, register, hypothesis, plan = plans
    api = service(plans)
    api.create_hypothesis(hypothesis, register=register, actor=AuditActor.HUMAN)
    with pytest.raises(ValueError):
        api.create_experiment(replace(plan, cost_assumptions=(("maximum_account_risk_per_trade", .1),)),
            register=register, actor=AuditActor.HUMAN)
    assert memory.count("experiments") == 0
