"""Explicit hypothesis/plan registration only; no lifecycle advancement or execution."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .memory import EvolutionMemory, _dumps, _loads
from .models import (AuditActor, AuditEvent, AuditEventType, CandidateArtifactType, Experiment,
                     ExperimentManifest, ExperimentStatus, Hypothesis, PromotionGateSet, utc_now)
from .outcome_contracts import digest
from .plan_contracts import HypothesisBinding, ManualExperimentPlan
from .readiness import ForbiddenEvidenceRegister
from .research_v2 import ManualCohortResearch
from .config import validate_experiment_configuration


class ManualResearchPlans:
    def __init__(self, database: str, memory: EvolutionMemory) -> None:
        self.research = ManualCohortResearch(database, memory)
        self.memory = memory

    @staticmethod
    def _human(actor: AuditActor) -> None:
        if actor is not AuditActor.HUMAN:
            raise ValueError("Explicit HUMAN invocation required.")

    def _evidence(self, binding: HypothesisBinding, register: ForbiddenEvidenceRegister):
        cohort = self.research.adapter.research.cohort(binding.cohort_id)
        if cohort is None or cohort.fingerprint != binding.cohort_fingerprint:
            raise ValueError("NOT_READY: cohort fingerprint binding unavailable/conflicting.")
        identity = digest([cohort.cohort_id, cohort.fingerprint])
        try:
            diagnosis = self.memory.get_observation(f"EV2-DIAGNOSIS-{identity}")
            observation = self.memory.get_observation(f"EV2-OBSERVATION-{identity}")
        except KeyError as exc:
            raise ValueError("Existing deterministic diagnosis required; no automatic diagnosis creation.") from exc
        if diagnosis.observation_id != binding.diagnosis_id or digest(_dumps(diagnosis)) != binding.diagnosis_fingerprint:
            raise ValueError("Diagnosis fingerprint binding conflict.")
        result = self.research.report(cohort.cohort_id, register=register,
                                      bucket=observation.metrics.get("bucket_request"))
        if result.readiness.status != "READY":
            raise ValueError("NOT_READY: " + ",".join(result.readiness.reasons))
        if (cohort.track, cohort.model_versions) != (binding.track, binding.model_versions):
            raise ValueError("Hypothesis track/model scope mismatch.")
        if binding.created_at < cohort.cutoff:
            raise ValueError("Hypothesis cannot predate evidence availability.")
        metric = observation.metrics["performance"].get(binding.primary_metric)
        if metric is None or not isinstance(metric, (float, int)) or isinstance(metric, bool):
            raise ValueError("UNKNOWN metric cannot become a claim.")
        for labels, field in ((binding.symbols, "symbol_distribution"), (binding.regimes, "regime_distribution")):
            if labels and set(labels) != set(observation.metrics[field]):
                raise ValueError("Explicit subset scope requires its own frozen cohort.")
            for label in labels:
                if observation.metrics[field].get(label, 0) < self.research.adapter.research.policy(cohort.source_id).bucket_floor:
                    raise ValueError("NOT_READY: unknown/insufficient hypothesis bucket evidence.")
        CandidateArtifactType(binding.target_component)  # No protected-risk component exists.
        return cohort, observation, diagnosis

    def _audit(self, db, event_type: AuditEventType, identity: str, fingerprint: str) -> None:
        self.memory.save_audit_event(AuditEvent(self.memory.next_id("A", "audit_events", connection=db),
            utc_now(), event_type, identity, AuditActor.HUMAN, "Explicit manual cohort-bound research registration.",
            {"binding_fingerprint": fingerprint}), connection=db)

    def create_hypothesis(self, binding: HypothesisBinding, *, register: ForbiddenEvidenceRegister,
                          actor: AuditActor) -> bool:
        self._human(actor)
        cohort, observation, diagnosis = self._evidence(binding, register)
        hypothesis = Hypothesis(binding.hypothesis_id, binding.created_at, binding.claim,
            f"Manual falsifiable claim from cohort {cohort.cohort_id}; descriptive evidence, not causality.",
            (observation.observation_id, diagnosis.observation_id), (), binding.target_component,
            binding.expected_direction, binding.rejection_criteria, (binding.primary_metric,))
        with self.memory.transaction() as db:
            previous = db.execute("SELECT payload_json FROM manual_hypothesis_bindings WHERE hypothesis_id=?",
                                  (binding.hypothesis_id,)).fetchone()
            existing = db.execute("SELECT payload_json FROM hypotheses WHERE hypothesis_id=?", (binding.hypothesis_id,)).fetchone()
            if previous or existing:
                if not previous or not existing or previous[0] != _dumps(binding) or existing[0] != _dumps(hypothesis):
                    raise ValueError("Immutable hypothesis identity conflict.")
                return False
            self.memory.save_hypothesis(hypothesis, connection=db)
            db.execute("INSERT INTO manual_hypothesis_bindings VALUES (?,?,?)",
                       (binding.hypothesis_id, binding.fingerprint, _dumps(binding)))
            self._audit(db, AuditEventType.HYPOTHESIS_CREATED, binding.hypothesis_id, binding.fingerprint)
        return True

    def _split_proof(self, plan: ManualExperimentPlan, cohort, register: ForbiddenEvidenceRegister) -> None:
        rows = {row.position_outcome_id: row for row in self.research.adapter._snapshot()}
        receipts = {row.source_outcome_id: row for row in self.research.adapter.research.receipts(cohort.source_id)}
        train, validation, untouched = plan.splits
        gap = timedelta(seconds=plan.purge_seconds + plan.embargo_seconds)
        if any(earlier.end + gap > later.start for earlier, later in zip(plan.splits, plan.splits[1:])):
            raise ValueError("NOT_READY: chronological purge/embargo separation unavailable.")
        if not train.outcome_ids or not validation.outcome_ids:
            raise ValueError("NOT_READY: exact TRAIN and VALIDATION membership required.")
        if untouched.outcome_ids or untouched.start <= plan.created_at or untouched.start <= cohort.cutoff:
            raise ValueError("Exposed cohort evidence cannot become untouched; test must be prospective.")
        if any(row.decision_time <= untouched.end and row.close_time >= untouched.start for row in rows.values()):
            raise ValueError("Already observed source evidence cannot become untouched.")
        ids = train.outcome_ids + validation.outcome_ids
        if len(set(ids)) != len(ids) or set(ids) != {identity for identity, _ in cohort.members}:
            raise ValueError("Split membership must cover the exact cohort once.")
        for split in (train, validation):
            for identity in split.outcome_ids:
                row, receipt = rows.get(identity), receipts.get(identity)
                if row is None or receipt is None or not split.start <= row.decision_time <= row.close_time <= split.end:
                    raise ValueError("NOT_READY: exact label-horizon split proof unavailable.")
                if (row.fingerprint != dict(cohort.members)[identity] or receipt.source_fingerprint != row.fingerprint
                        or self.research.adapter._rejection(row) is not None):
                    raise ValueError("NOT_READY: split source fingerprint/provenance conflict.")
                if row.close_time > split.availability_cutoff or receipt.first_observed_at > split.availability_cutoff:
                    raise ValueError("NOT_READY: outcome availability after split cutoff.")
                if row.close_time - row.decision_time > timedelta(seconds=plan.purge_seconds):
                    raise ValueError("NOT_READY: purge shorter than observed outcome horizon.")
        for split in plan.splits:
            if any(split.start <= end and split.end >= start for _, start, end in register.windows):
                raise ValueError("Forbidden frozen/opened window in split.")
            january = datetime(2024, 1, 1, tzinfo=timezone.utc)
            if split.start < january + timedelta(days=31) and split.end >= january:
                raise ValueError("Forbidden January 2024 split.")
        # Independent check of recorded openings, in addition to the supplied full inventory.
        for experiment in self.memory.list_experiments():
            if experiment.untouched_test_opened_at is None:
                continue
            text = experiment.untouched_test_period
            parts = text.split("/") if "/" in text else text.split("..")
            try:
                start, end = (datetime.fromisoformat(part) for part in parts)
                start = start.replace(tzinfo=timezone.utc) if start.tzinfo is None else start
                end = end.replace(tzinfo=timezone.utc) if end.tzinfo is None else end
                if len(parts[1]) == 10:  # Date-only historical periods include their entire final day.
                    end += timedelta(days=1)
                if start >= end:
                    raise ValueError("Invalid opened holdout interval.")
            except (ValueError, TypeError):
                raise ValueError("NOT_READY: recorded opened holdout interval is unavailable.") from None
            if any(split.start <= end and split.end >= start for split in plan.splits):
                raise ValueError("Previously exposed holdout cannot become untouched again.")

    def create_experiment(self, plan: ManualExperimentPlan, *, register: ForbiddenEvidenceRegister,
                          actor: AuditActor) -> bool:
        self._human(actor)
        with self.memory.transaction() as db:
            row = db.execute("SELECT payload_json FROM manual_hypothesis_bindings WHERE hypothesis_id=?", (plan.hypothesis_id,)).fetchone()
        if row is None:
            raise ValueError("Existing cohort-bound manual hypothesis required.")
        binding = _loads(row[0])
        if binding.fingerprint != plan.hypothesis_fingerprint or (binding.cohort_id, binding.cohort_fingerprint) != (plan.cohort_id, plan.cohort_fingerprint):
            raise ValueError("Hypothesis/cohort fingerprint binding conflict.")
        self.create_hypothesis(binding, register=register, actor=actor)  # Identical validation-only retry.
        cohort, observation, _ = self._evidence(binding, register)
        if plan.created_at < binding.created_at or plan.forbidden_register_fingerprint != register.fingerprint:
            raise ValueError("Plan creation/register binding conflict.")
        if binding.primary_metric not in dict(plan.metric_definitions):
            raise ValueError("Primary hypothesis metric definition required.")
        if not any(gate.metric == binding.primary_metric and gate.gate_type.value != "INFORMATIONAL" for gate in plan.gates):
            raise ValueError("Primary metric requires a mandatory gate.")
        self._split_proof(plan, cohort, register)
        policy = self.research.adapter.research.policy(cohort.source_id)
        gate_id = f"{plan.experiment_id}-gates"
        periods = {split.role: f"{split.start.isoformat()}/{split.end.isoformat()}" for split in plan.splits}
        configuration = {"training_permitted": False, "manual_plan_fingerprint": plan.fingerprint,
            "hypothesis_fingerprint": binding.fingerprint, "cohort_id": cohort.cohort_id,
            "cohort_fingerprint": cohort.fingerprint, "policy_id": policy.policy_id, "policy_version": policy.version,
            "splits": tuple((s.role, s.start.isoformat(), s.end.isoformat(), s.availability_cutoff.isoformat(), s.outcome_ids) for s in plan.splits),
            "purge_seconds": plan.purge_seconds, "embargo_seconds": plan.embargo_seconds,
            "trial_budget": plan.trial_budget, "metric_definitions": plan.metric_definitions,
            "forbidden_windows": tuple((key, start.isoformat(), end.isoformat()) for key, start, end in register.windows),
            "forbidden_outcome_ids": register.outcome_ids, "forbidden_register_version": register.version,
            "forbidden_inventory_complete": register.inventory_complete,
            "forbidden_register_fingerprint": register.fingerprint}
        validate_experiment_configuration(configuration)
        validate_experiment_configuration(dict(plan.cost_assumptions))
        manifest = ExperimentManifest(binding.hypothesis_id, binding.claim, cohort.model_versions[0], periods,
            binding.symbols or tuple(sorted(observation.metrics["symbol_distribution"])),
            (plan.timeframe,), plan.feature_version, plan.label_version, configuration,
            dict(plan.cost_assumptions), cohort.model_versions[2], (binding.primary_metric,), gate_id, plan.seed,
            {"cohort": cohort.fingerprint, "hypothesis": binding.fingerprint, "plan": plan.fingerprint},
            code_version="manual-plan-v1-no-execution", created_at=plan.created_at)
        experiment = Experiment(plan.experiment_id, binding.hypothesis_id, plan.created_at, binding.target_component,
            manifest.baseline_version, plan.component_version, ExperimentStatus.PLANNED, manifest.symbols, manifest.timeframes,
            periods["TRAIN"], "NOT_APPLICABLE_NO_CALIBRATION_PLANNED", periods["VALIDATION"], periods["UNTOUCHED_TEST"],
            plan.feature_version, plan.label_version, plan.component_version, configuration, (binding.primary_metric,), (), gate_id,
            plan.created_by, manifest=manifest, manifest_frozen_at=plan.created_at)
        gates = PromotionGateSet(gate_id, plan.experiment_id, plan.created_at, plan.gates, frozen_at=plan.created_at)
        with self.memory.transaction() as db:
            old = db.execute("SELECT payload_json FROM manual_experiment_bindings WHERE experiment_id=?", (plan.experiment_id,)).fetchone()
            previous = db.execute("SELECT payload_json FROM experiments WHERE experiment_id=?", (plan.experiment_id,)).fetchone()
            gate = db.execute("SELECT payload_json FROM promotion_gate_sets WHERE gate_set_id=?", (gate_id,)).fetchone()
            if old or previous:
                if not old or not previous or not gate or old[0] != _dumps(plan) or previous[0] != _dumps(experiment) or gate[0] != _dumps(gates):
                    raise ValueError("Immutable experiment plan identity conflict.")
                return False
            if gate or db.execute("SELECT 1 FROM experiment_results WHERE experiment_id=?", (plan.experiment_id,)).fetchone() or db.execute("SELECT 1 FROM candidate_artifacts WHERE experiment_id=?", (plan.experiment_id,)).fetchone():
                raise ValueError("Plan must freeze before any result/candidate evidence exists.")
            self.memory.save_experiment(experiment, connection=db)
            self.memory.save_gate_set(gates, connection=db)
            db.execute("INSERT INTO manual_experiment_bindings VALUES (?,?,?)", (plan.experiment_id, plan.fingerprint, _dumps(plan)))
            for event in (AuditEventType.EXPERIMENT_CREATED, AuditEventType.MANIFEST_FROZEN, AuditEventType.GATES_FROZEN):
                self._audit(db, event, plan.experiment_id, plan.fingerprint)
        return True
