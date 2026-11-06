"""Proof-only safety: all sources, snapshots and artifacts are temporary."""
from dataclasses import replace
from datetime import timedelta
import hashlib
import json
import sqlite3

import pytest

from test_evolution_manual_plans import plans
from alfred_trader.evolution.manual_plans import ManualResearchPlans
from alfred_trader.evolution.memory import _dumps
from alfred_trader.evolution.models import AuditActor
from alfred_trader.evolution.outcome_contracts import digest
from alfred_trader.evolution.training_contracts import (SafetyArtifact, FeatureLineageNode, TrainingProofRow,
    TrainingSafetyManifest, TrainingSafetyStatus, dataset_fingerprint)
from alfred_trader.evolution.training_safety import TrainingSafetyValidator


@pytest.fixture
def safety(plans, tmp_path):
    source, memory, adapter, register, hypothesis, plan = plans
    api = ManualResearchPlans(str(source.path), memory)
    api.create_hypothesis(hypothesis, register=register, actor=AuditActor.HUMAN)
    api.create_experiment(plan, register=register, actor=AuditActor.HUMAN)
    outcomes = {row.position_outcome_id: row for row in adapter._snapshot()}
    receipts = {row.source_outcome_id: row for row in adapter.research.receipts(adapter.source_id)}
    rows = []
    nodes = {}
    market = {}
    for split in plan.splits[:2]:
        for identity in split.outcome_ids:
            outcome = outcomes[identity]
            raw = FeatureLineageNode(identity + "-raw", "MARKET", (), "lineage", None, "raw-snapshot-v1",
                outcome.decision_time - timedelta(minutes=1), outcome.decision_time, 10.0)
            feature = FeatureLineageNode(identity + "-feature", "TRANSFORM", (raw.node_id,), "lineage", "transform",
                "identity-v1", outcome.decision_time, outcome.decision_time, 10.0)
            for node in (raw, feature):
                nodes[node.node_id] = {"fingerprint": node.fingerprint, "origin": node.origin, "data_use": "DECISION_TIME_DATA"}
            nodes[raw.node_id].update(source_artifact_id="market", source_record_id=raw.node_id, source_field="close")
            market[raw.node_id] = {"event_time": raw.event_time.isoformat(), "available_at": raw.available_at.isoformat(), "close": raw.value}
            rows.append(TrainingProofRow(identity, outcome.fingerprint, digest(_dumps(receipts[identity])), split.role,
                outcome.decision_time, (raw, feature), (("market_value", feature.node_id),), outcome.r_multiple,
                receipts[identity].first_observed_at))
    artifacts = []
    def artifact(identity, kind, document):
        path = tmp_path / (identity + ".proof")
        path.write_bytes(document.encode() if isinstance(document, str) else json.dumps(document).encode())
        artifacts.append(SafetyArtifact(identity, str(path), hashlib.sha256(path.read_bytes()).hexdigest(), kind))
    artifact("lineage", "LINEAGE", {"schema": "point-in-time-lineage-v1", "nodes": nodes})
    artifact("market", "MARKET_SNAPSHOT", {"schema": "public-market-snapshot-v1", "data_use": "DECISION_TIME_DATA", "records": market})
    artifact("transform", "TRANSFORM", {"version": "identity-v1", "operation": "identity", "fit_scope": "NONE"})
    artifact("code", "CODE", "# Proposed isolated component implementation; never executed\n")
    artifact("environment", "ENVIRONMENT", {"python": "3.11", "dependencies": {"numpy": "1.26.4"}})
    artifact("label", "LABEL_SPEC", {"version": plan.label_version, "field": "r_multiple",
        "definition": "persisted COMPLETE r_multiple", "availability_rule": "receipt_first_observed"})
    parameters = (("max_depth", 3),)
    artifact("config", "CONFIG", {"plan_fingerprint": plan.fingerprint, "seed": plan.seed,
        "hyperparameters": dict(parameters), "search_trials": [dict(parameters)],
        "feature_names": ["market_value"], "component_version": plan.component_version})
    experiment = memory.get_experiment(plan.experiment_id)
    manifest = TrainingSafetyManifest("safety-1", plan, hypothesis, experiment.manifest.fingerprint,
        digest(_dumps(memory.get_hypothesis(hypothesis.hypothesis_id))),
        digest(_dumps(adapter.research.policy(adapter.source_id))),
        digest(_dumps(memory.get_gate_set(experiment.promotion_gate_set_id))), plan.feature_version,
        ("market_value",), "r_multiple", "label", hypothesis.target_component, "code", "config", "environment",
        parameters, (parameters,), tuple(rows), tuple((role, dataset_fingerprint(tuple(rows), role))
            for role in ("TRAIN", "VALIDATION")), tuple(artifacts), ())
    return manifest, TrainingSafetyValidator(source.path, memory), register, source, memory


def modify(manifest, **changes):
    if "rows" in changes:
        changes["dataset_fingerprints"] = tuple((role, dataset_fingerprint(changes["rows"], role)) for role in ("TRAIN", "VALIDATION"))
    return replace(manifest, **changes)


def not_ready(safety, manifest, reason):
    _, validator, register, _, _ = safety
    report = validator.evaluate(manifest, register=register)
    assert report.status is TrainingSafetyStatus.NOT_READY
    assert any(reason in value for value in report.reasons), report.reasons


def test_ready_no_execution_deterministic_hashes_and_immutable_storage(safety):
    manifest, validator, register, source, memory = safety
    before = hashlib.sha256(source.path.read_bytes()).hexdigest()
    report = validator.evaluate(manifest, register=register)
    assert report.status is TrainingSafetyStatus.READY_FOR_AUTHORIZATION, report.reasons
    assert report == validator.evaluate(manifest, register=register)
    assert validator.store.save_manifest(manifest)
    assert not validator.store.save_manifest(manifest)
    assert validator.store.get_manifest(manifest.manifest_id) == manifest
    assert validator.store.save_report(report)
    assert not validator.store.save_report(report)
    with pytest.raises(ValueError, match="conflict"):
        validator.store.save_manifest(replace(manifest, feature_names=("renamed",)))
    with pytest.raises(ValueError, match="conflict"):
        validator.store.save_report(replace(report, reasons=("changed",)))
    for table in ("training_jobs", "training_results", "candidate_artifacts", "shadow_comparisons", "promotion_decisions", "champion_history", "evolution_cycles"):
        assert memory.count(table) == 0
    assert memory.get_experiment(manifest.plan.experiment_id).configuration["training_permitted"] is False
    assert hashlib.sha256(source.path.read_bytes()).hexdigest() == before
    assert set(TrainingSafetyStatus) == {TrainingSafetyStatus.NOT_READY, TrainingSafetyStatus.READY_FOR_AUTHORIZATION}
    with pytest.raises(ValueError):
        replace(report, status="AUTHORIZED")


@pytest.mark.parametrize("field", ["experiment_manifest_fingerprint", "hypothesis_record_fingerprint", "policy_fingerprint", "gate_fingerprint"])
def test_exact_binding_fingerprints(safety, field):
    manifest = safety[0]
    not_ready(safety, replace(manifest, **{field: "wrong"}), "BINDING_CONFLICT")


@pytest.mark.parametrize("field,value,reason", [("feature_nodes", (), "LINEAGE"),
    ("receipt_fingerprint", "missing", "RECEIPT"), ("label_available_at", "future", "LABEL_VALUE_OR_AVAILABILITY"),
    ("role", "UNTOUCHED_TEST", "ROW_BINDING"), ("label_value", None, "LABEL_VALUE_OR_AVAILABILITY")])
def test_missing_receipt_lineage_and_labels(safety, field, value, reason):
    manifest = safety[0]
    row = manifest.rows[0]
    if value == "future":
        value = manifest.plan.splits[-1].end
    not_ready(safety, modify(manifest, rows=(replace(row, **{field: value}), *manifest.rows[1:])), reason)


def test_future_availability_and_renamed_label_descendant(safety):
    manifest = safety[0]
    row = manifest.rows[0]
    raw, feature = row.feature_nodes
    future = replace(raw, available_at=row.decision_at + timedelta(seconds=1))
    not_ready(safety, modify(manifest, rows=(replace(row, feature_nodes=(future, feature)), *manifest.rows[1:])), "FUTURE_OR_UNAVAILABLE")
    disguised = replace(raw, origin="OUTCOME")
    not_ready(safety, modify(manifest, rows=(replace(row, feature_nodes=(disguised, feature)), *manifest.rows[1:])), "LABEL_OUTCOME_DERIVED")
    not_ready(safety, modify(manifest, rows=(replace(row, feature_nodes=(raw, replace(feature, dependencies=(feature.node_id,)))), *manifest.rows[1:])), "CYCLIC")


def test_market_origin_requires_independent_source_record_not_declaration(safety):
    manifest = safety[0]
    not_ready(safety, replace(manifest, artifacts=tuple(a for a in manifest.artifacts if a.artifact_id != "market")),
              "UNAVAILABLE_OR_NONMARKET_SOURCE_PROOF")
    # Even a freshly hashed lineage document cannot relabel a target column as market data.
    from pathlib import Path
    artifact = next(a for a in manifest.artifacts if a.artifact_id == "lineage")
    document = json.loads(Path(artifact.path).read_bytes())
    raw_id = manifest.rows[0].feature_nodes[0].node_id
    document["nodes"][raw_id]["source_field"] = "net_pnl"
    Path(artifact.path).write_text(json.dumps(document))
    replaced = replace(artifact, sha256=hashlib.sha256(Path(artifact.path).read_bytes()).hexdigest())
    not_ready(safety, replace(manifest, artifacts=tuple(replaced if a.artifact_id == "lineage" else a for a in manifest.artifacts)),
              "UNAVAILABLE_OR_NONMARKET_SOURCE_PROOF")


def test_overlap_dataset_and_purge_metadata_fail_closed(safety):
    manifest = safety[0]
    not_ready(safety, modify(manifest, rows=(*manifest.rows, manifest.rows[0])), "MEMBERSHIP_OR_ROLE_OVERLAP")
    not_ready(safety, replace(manifest, dataset_fingerprints=(("TRAIN", "wrong"), ("VALIDATION", "wrong"))), "DATASET_FINGERPRINT")
    not_ready(safety, replace(manifest, plan=replace(manifest.plan, purge_seconds=1)), "SPLIT_OR_HOLDOUT")
    not_ready(safety, replace(manifest, plan=replace(manifest.plan, embargo_seconds=999999)), "SPLIT_OR_HOLDOUT")


@pytest.mark.parametrize("artifact_id", ["code", "config", "environment", "lineage"])
def test_artifact_mutations(safety, artifact_id):
    manifest = safety[0]
    artifact = next(a for a in manifest.artifacts if a.artifact_id == artifact_id)
    from pathlib import Path
    Path(artifact.path).write_bytes(b"mutated")
    not_ready(safety, manifest, "ARTIFACT_FINGERPRINT_CONFLICT")


def test_missing_artifacts_costs_and_budget(safety):
    manifest = safety[0]
    not_ready(safety, replace(manifest, artifacts=()), "ARTIFACTS")
    # A fabricated missing-costs plan cannot pass the frozen-plan binding, either.
    from copy import copy
    plan = copy(manifest.plan)
    object.__setattr__(plan, "cost_assumptions", ())
    not_ready(safety, replace(manifest, plan=plan), "MISSING_REQUIRED_COSTS")
    not_ready(safety, replace(manifest, search_trials=manifest.search_trials * 2), "SEARCH_BUDGET")
    not_ready(safety, replace(manifest, hyperparameters=(("max_depth", None),)), "UNKNOWN_REQUIRED_CONFIGURATION")


def test_forbidden_register_and_holdout_exposure(safety):
    manifest, validator, register, _, memory = safety
    report = validator.evaluate(manifest, register=replace(register, windows=(("frozen", manifest.rows[0].decision_at,
                                                                              manifest.rows[0].decision_at),)))
    assert report.status is TrainingSafetyStatus.NOT_READY and "FORBIDDEN_EVIDENCE_WINDOW" in report.reasons
    assert validator.evaluate(manifest, register=None).status is TrainingSafetyStatus.NOT_READY
    experiment = memory.get_experiment(manifest.plan.experiment_id)
    memory.save_experiment(replace(experiment, untouched_test_opened_at=experiment.created_at, untouched_candidate_id="exposed"))
    not_ready(safety, manifest, "HOLDOUT_EXPOSURE")


@pytest.mark.parametrize("quality", ["PARTIAL", "INVALID"])
def test_non_complete_source_never_ready(safety, quality):
    manifest, _, _, source, _ = safety
    identity = manifest.rows[0].outcome_id
    with sqlite3.connect(source.path) as db:
        row = json.loads(db.execute("SELECT payload_json FROM position_outcomes WHERE position_outcome_id=?", (identity,)).fetchone()[0])
        row["quality"] = quality
        db.execute("UPDATE position_outcomes SET quality=?,payload_json=? WHERE position_outcome_id=?", (quality, json.dumps(row), identity))
    not_ready(safety, manifest, "NOT_COMPLETE")


def test_excluded_or_missing_receipt_never_ready(safety):
    manifest, validator, _, _, memory = safety
    source_id = validator.plans.research.adapter.source_id
    identity = manifest.rows[0].outcome_id
    with sqlite3.connect(memory.db_path) as db:
        db.execute("INSERT INTO outcome_exclusions VALUES (?,?,?,?,?)", (source_id, identity, manifest.rows[0].outcome_fingerprint,
            "PRE_ACTIVATION", manifest.plan.created_at.isoformat()))
    not_ready(safety, manifest, "PRE_ACTIVATION_EXCLUDED")
    with sqlite3.connect(memory.db_path) as db:
        db.execute("DELETE FROM outcome_receipts WHERE source_outcome_id=?", (identity,))
    not_ready(safety, manifest, "MISSING_COMPLETE_RECEIPT")


def test_actual_cohort_mutation_cannot_be_hidden_by_valid_member_hashes(safety):
    manifest, validator, _, _, memory = safety
    cohort = validator.plans.research.adapter.research.cohort(manifest.plan.cohort_id)
    altered = replace(cohort, cutoff=cohort.cutoff + timedelta(hours=1), fingerprint="")
    with sqlite3.connect(memory.db_path) as db:
        db.execute("UPDATE research_cohorts SET fingerprint=?,payload_json=? WHERE cohort_id=?",
                   (altered.fingerprint, _dumps(altered), cohort.cohort_id))
    not_ready(safety, manifest, "EXACT_PLAN_COHORT_POLICY_GATE_BINDING_CONFLICT")
