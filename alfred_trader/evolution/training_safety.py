"""Read-only proof evaluation. No fitting, authorization, imports of model binaries."""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import math
import sqlite3
from pathlib import Path

from .config import validate_experiment_configuration
from .manual_plans import ManualResearchPlans
from .memory import EvolutionMemory, _dumps, _loads
from .outcome_contracts import digest
from .readiness import ForbiddenEvidenceRegister, cohort_readiness
from .training_contracts import (TrainingSafetyManifest, TrainingSafetyStatus, TrainingReadinessReport,
                                 TrainingProofRow, dataset_fingerprint)
from .training_memory import TrainingSafetyMemory


def _known(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.strip().upper() not in {"UNKNOWN", "UNAVAILABLE"}


def _finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _lineage(row: TrainingProofRow, names: tuple[str, ...], cutoff, artifacts: dict, documents: dict) -> set[str]:
    reasons: set[str] = set()
    nodes = {node.node_id: node for node in row.feature_nodes}
    if not nodes or len(nodes) != len(row.feature_nodes) or tuple(name for name, _ in row.features) != names:
        reasons.add("MISSING_OR_CONFLICTING_FEATURE_LINEAGE")
    visited: set[str] = set()

    def visit(identity: str, active: frozenset[str]) -> None:
        node = nodes.get(identity)
        if node is None or identity in active:
            reasons.add("MISSING_OR_CYCLIC_FEATURE_LINEAGE")
            return
        if identity in visited:
            return
        visited.add(identity)
        if node.origin not in {"MARKET", "TRANSFORM"}:
            reasons.add("LABEL_OUTCOME_DERIVED_FEATURE")
        if not _known(node.transform_version) or not _finite(node.value):
            reasons.add("UNAVAILABLE_FEATURE_PROOF")
        if not node.event_time <= node.available_at <= row.decision_at or node.available_at > cutoff:
            reasons.add("FUTURE_OR_UNAVAILABLE_FEATURE")
        artifact = artifacts.get(node.artifact_id)
        document = documents.get(node.artifact_id, {})
        proof = document.get("nodes", {}).get(identity, {}) if isinstance(document.get("nodes"), dict) else {}
        if (artifact is None or artifact.kind != "LINEAGE" or document.get("schema") != "point-in-time-lineage-v1"
                or proof.get("fingerprint") != node.fingerprint or proof.get("origin") != node.origin
                or proof.get("data_use") != "DECISION_TIME_DATA"):
            reasons.add("UNAVAILABLE_SOURCE_LINEAGE_PROOF")
        if node.origin == "MARKET" and (node.dependencies or node.transform_artifact_id is not None):
            reasons.add("INVALID_MARKET_ORIGIN")
        if node.origin == "MARKET":
            source_id = proof.get("source_artifact_id")
            source = artifacts.get(source_id)
            source_document = documents.get(source_id, {})
            record_id, field = proof.get("source_record_id"), proof.get("source_field")
            records = source_document.get("records", {})
            record = records.get(record_id, {}) if isinstance(records, dict) else {}
            if (source is None or source.kind != "MARKET_SNAPSHOT"
                or source_document.get("schema") != "public-market-snapshot-v1"
                or source_document.get("data_use") != "DECISION_TIME_DATA"
                or field not in {"open", "high", "low", "close", "volume", "bid", "ask"}
                or record.get(field) != node.value or record.get("event_time") != node.event_time.isoformat()
                or record.get("available_at") != node.available_at.isoformat()):
                reasons.add("UNAVAILABLE_OR_NONMARKET_SOURCE_PROOF")
        if node.origin == "TRANSFORM":
            transform = artifacts.get(node.transform_artifact_id)
            spec = documents.get(node.transform_artifact_id, {})
            if (transform is None or transform.kind != "TRANSFORM" or spec.get("version") != node.transform_version
                    or spec.get("fit_scope") != "NONE" or spec.get("operation") not in {"identity", "sum", "difference"}
                    or not node.dependencies):
                reasons.add("UNAVAILABLE_TRANSFORM_PROOF")
            for dependency in node.dependencies:
                visit(dependency, active | {identity})
            dependencies = [nodes.get(key) for key in node.dependencies]
            if all(parent is not None and _finite(parent.value) for parent in dependencies):
                if any(parent.available_at > node.available_at or parent.event_time > node.event_time for parent in dependencies):
                    reasons.add("TRANSFORM_AVAILABILITY_CONFLICT")
                values = [parent.value for parent in dependencies]
                operation = spec.get("operation")
                expected = values[0] if operation == "identity" and len(values) == 1 else (
                    math.fsum(values) if operation == "sum" else values[0] - values[1]
                    if operation == "difference" and len(values) == 2 else None)
                if expected is None or not _finite(node.value) or not math.isclose(node.value, expected, rel_tol=1e-12, abs_tol=1e-12):
                    reasons.add("TRANSFORM_VALUE_CONFLICT")
            else:
                reasons.add("UNAVAILABLE_TRANSFORM_INPUT")

    for _, identity in row.features:
        visit(identity, frozenset())
    if visited != set(nodes):
        reasons.add("UNDECLARED_LINEAGE_NODES")
    return reasons


class TrainingSafetyValidator:
    def __init__(self, database: str | Path, memory: EvolutionMemory) -> None:
        self.plans = ManualResearchPlans(str(database), memory)
        self.memory = memory
        self.store = TrainingSafetyMemory(memory)

    def evaluate(self, manifest: TrainingSafetyManifest, *,
                 register: ForbiddenEvidenceRegister | None) -> TrainingReadinessReport:
        """Evaluate only; persistence is separate and no legacy job is registered."""
        reasons: set[str] = set()
        evidence: dict = {"artifacts": []}
        if manifest.version != "training-safety-manifest-v1":
            reasons.add("UNAVAILABLE_MANIFEST_VERSION")
        artifacts = {a.artifact_id: a for a in manifest.artifacts}
        documents = {}
        if len(artifacts) != len(manifest.artifacts) or not artifacts:
            reasons.add("UNAVAILABLE_OR_DUPLICATE_ARTIFACTS")
        for artifact in manifest.artifacts:
            actual = None
            try:
                content = Path(artifact.path).read_bytes()
                if not content:
                    raise ValueError("Empty artifact is not proof.")
                actual = hashlib.sha256(content).hexdigest()
                if artifact.sha256 != actual:
                    reasons.add("ARTIFACT_FINGERPRINT_CONFLICT")
                else:
                    if artifact.kind != "CODE":
                        document = json.loads(content)
                        if not isinstance(document, dict):
                            raise ValueError("Artifact proof must be an object.")
                        documents[artifact.artifact_id] = document
            except (OSError, ValueError, UnicodeError):
                reasons.add("UNAVAILABLE_ARTIFACT_PROOF")
            evidence["artifacts"].append((artifact.artifact_id, actual))
        for identity, kind in ((manifest.code_artifact_id, "CODE"), (manifest.config_artifact_id, "CONFIG"),
                               (manifest.environment_artifact_id, "ENVIRONMENT"), (manifest.label_definition_artifact_id, "LABEL_SPEC")):
            if identity not in artifacts or artifacts[identity].kind != kind:
                reasons.add("MISSING_CODE_CONFIG_ENVIRONMENT_OR_LABEL_HASH")
        environment = documents.get(manifest.environment_artifact_id, {})
        if not _known(environment.get("python")) or not isinstance(environment.get("dependencies"), dict) or not environment["dependencies"] or any(
                not _known(name) or not _known(version) for name, version in environment.get("dependencies", {}).items()):
            reasons.add("UNAVAILABLE_ENVIRONMENT_PROOF")
        plan, hypothesis = manifest.plan, manifest.hypothesis
        if manifest.feature_schema_version != plan.feature_version or not manifest.feature_names or len(set(manifest.feature_names)) != len(manifest.feature_names) or any(not _known(name) for name in manifest.feature_names):
            reasons.add("UNAVAILABLE_FEATURE_SCHEMA")
        label = documents.get(manifest.label_definition_artifact_id, {})
        if (manifest.label_field not in {"net_pnl", "r_multiple"} or label != {
            "version": plan.label_version, "field": manifest.label_field,
            "definition": f"persisted COMPLETE {manifest.label_field}", "availability_rule": "receipt_first_observed"}):
            reasons.add("UNAVAILABLE_LABEL_DEFINITION")
        if not plan.cost_assumptions or any(not _known(key) or not _finite(value) or value < 0 for key, value in plan.cost_assumptions):
            reasons.add("MISSING_REQUIRED_COSTS")
        if (not manifest.hyperparameters or len(dict(manifest.hyperparameters)) != len(manifest.hyperparameters)
                or not manifest.search_trials or len(manifest.search_trials) > plan.trial_budget
                or manifest.search_trials[0] != manifest.hyperparameters):
            reasons.add("SEARCH_BUDGET_OR_CONFIGURATION_CONFLICT")
        for trial in (manifest.hyperparameters, *manifest.search_trials):
            if not trial or len(dict(trial)) != len(trial) or any(not _known(key) or not (
                type(value) is bool or _finite(value) or _known(value)) for key, value in trial):
                reasons.add("UNKNOWN_REQUIRED_CONFIGURATION")
        config = {"plan_fingerprint": plan.fingerprint, "seed": plan.seed,
                  "hyperparameters": dict(manifest.hyperparameters),
                  "search_trials": [dict(trial) for trial in manifest.search_trials],
                  "feature_names": list(manifest.feature_names), "component_version": plan.component_version}
        if documents.get(manifest.config_artifact_id) != config:
            reasons.add("CONFIG_FINGERPRINT_CONFLICT")
        try:
            validate_experiment_configuration(config)
        except ValueError:
            reasons.add("PROTECTED_CONFIGURATION_OVERRIDE")
        try:
            experiment = self.memory.get_experiment(plan.experiment_id)
            base_hypothesis = self.memory.get_hypothesis(hypothesis.hypothesis_id)
            gates = self.memory.get_gate_set(experiment.promotion_gate_set_id)
            cohort = self.plans.research.adapter.research.cohort(plan.cohort_id)
            policy = self.plans.research.adapter.research.policy(self.plans.research.adapter.source_id)
            receipts = self.plans.research.adapter.research.receipts(self.plans.research.adapter.source_id)
            outcomes = self.plans.research.adapter._snapshot()
            exposures = tuple(sorted((e.experiment_id, digest(_dumps(e))) for e in self.memory.list_experiments() if e.untouched_test_opened_at is not None))
            with self.memory.transaction() as db:
                p = db.execute("SELECT fingerprint,payload_json FROM manual_experiment_bindings WHERE experiment_id=?", (plan.experiment_id,)).fetchone()
                h = db.execute("SELECT fingerprint,payload_json FROM manual_hypothesis_bindings WHERE hypothesis_id=?", (hypothesis.hypothesis_id,)).fetchone()
                exclusions = tuple(row[0] for row in db.execute("SELECT source_outcome_id FROM outcome_exclusions WHERE source_id=?", (self.plans.research.adapter.source_id,)).fetchall())
            evidence.update(experiment=digest(_dumps(experiment)), gates=digest(_dumps(gates)), policy=digest(_dumps(policy)),
                outcomes=tuple((r.position_outcome_id, r.fingerprint) for r in outcomes),
                receipts=tuple(digest(_dumps(r)) for r in receipts), exposures=exposures, exclusions=exclusions)
            if (not p or p[0] != plan.fingerprint or _loads(p[1]) != plan
                or not h or h[0] != hypothesis.fingerprint or _loads(h[1]) != hypothesis
                or plan.hypothesis_fingerprint != hypothesis.fingerprint or plan.hypothesis_id != hypothesis.hypothesis_id
                or (plan.cohort_id, plan.cohort_fingerprint) != (hypothesis.cohort_id, hypothesis.cohort_fingerprint)
                or cohort is None or cohort.fingerprint != plan.cohort_fingerprint
                or cohort.source_id != self.plans.research.adapter.source_id
                or experiment.manifest is None or manifest.experiment_manifest_fingerprint != experiment.manifest.fingerprint
                or manifest.hypothesis_record_fingerprint != digest(_dumps(base_hypothesis))
                or base_hypothesis.statement != hypothesis.claim or base_hypothesis.target_component != hypothesis.target_component
                or base_hypothesis.primary_metrics != (hypothesis.primary_metric,)
                or base_hypothesis.expected_effect != hypothesis.expected_direction or base_hypothesis.risk != hypothesis.rejection_criteria
                or manifest.gate_fingerprint != digest(_dumps(gates)) or manifest.policy_fingerprint != digest(_dumps(policy))
                or experiment.manifest_frozen_at is None or gates.frozen_at is None or gates.gates != plan.gates
                or experiment.manifest.random_seed != plan.seed or experiment.manifest.execution_cost_assumptions != dict(plan.cost_assumptions)
                or experiment.configuration != experiment.manifest.model_configuration
                or experiment.configuration.get("training_permitted") is not False
                or experiment.configuration.get("manual_plan_fingerprint") != plan.fingerprint
                or manifest.component != hypothesis.target_component):
                reasons.add("EXACT_PLAN_COHORT_POLICY_GATE_BINDING_CONFLICT")
            if manifest.holdout_exposure_references != exposures:
                reasons.add("HOLDOUT_EXPOSURE_REFERENCE_CONFLICT")
            readiness = cohort_readiness(cohort, policy, receipts, outcomes, register, excluded_ids=exclusions)
            reasons.update(readiness.reasons)
            if register is None or register.fingerprint != plan.forbidden_register_fingerprint:
                reasons.add("FORBIDDEN_REGISTER_BINDING_CONFLICT")
            else:
                try:
                    self.plans._split_proof(plan, cohort, register)
                except (ValueError, TypeError, KeyError, AttributeError) as exc:
                    reasons.add("SPLIT_OR_HOLDOUT_PROOF_UNAVAILABLE:" + str(exc))
            ids = [row.outcome_id for row in manifest.rows]
            expected_ids = {identity for split in plan.splits[:2] for identity in split.outcome_ids}
            if len(ids) != len(set(ids)) or set(ids) != expected_ids:
                reasons.add("EXACT_MEMBERSHIP_OR_ROLE_OVERLAP")
            outcome_map = {row.position_outcome_id: row for row in outcomes}
            receipt_map = {row.source_outcome_id: row for row in receipts}
            for row in manifest.rows:
                split = next((split for split in plan.splits[:2] if row.outcome_id in split.outcome_ids), None)
                outcome, receipt = outcome_map.get(row.outcome_id), receipt_map.get(row.outcome_id)
                if (split is None or row.role != split.role or outcome is None or receipt is None
                    or row.outcome_fingerprint != outcome.fingerprint or row.receipt_fingerprint != digest(_dumps(receipt))
                    or row.decision_at != outcome.decision_time):
                    reasons.add("MISSING_COMPLETE_RECEIPT_OR_ROW_BINDING")
                    continue
                if (row.label_available_at != receipt.first_observed_at or row.label_available_at > split.availability_cutoff
                    or not _finite(row.label_value) or row.label_value != getattr(outcome, manifest.label_field, None)):
                    reasons.add("LABEL_VALUE_OR_AVAILABILITY_CONFLICT")
                reasons.update(_lineage(row, manifest.feature_names, split.availability_cutoff, artifacts, documents))
            if dict(manifest.dataset_fingerprints) != {role: dataset_fingerprint(manifest.rows, role) for role in ("TRAIN", "VALIDATION")} or len(manifest.dataset_fingerprints) != 2:
                reasons.add("DATASET_FINGERPRINT_CONFLICT")
        except (KeyError, ValueError, TypeError, AttributeError, OSError, OverflowError, sqlite3.Error):
            reasons.add("UNAVAILABLE_BINDING_OR_LINEAGE_PROOF")
        evidence_fingerprint = digest(evidence)
        reasons_tuple = tuple(sorted(reasons))
        status = TrainingSafetyStatus.NOT_READY if reasons else TrainingSafetyStatus.READY_FOR_AUTHORIZATION
        report_id = "TSR-" + digest([manifest.fingerprint, evidence_fingerprint, reasons_tuple])
        return TrainingReadinessReport(report_id, manifest.manifest_id, manifest.fingerprint, status, reasons_tuple, evidence_fingerprint)
