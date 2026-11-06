"""Evolution-only append-once evidence persistence; no source database writes."""

from __future__ import annotations

from .memory import EvolutionMemory, _dumps, _loads
from .outcome_contracts import FrozenResearchCohort, OutcomeEligibilityPolicy, OutcomeReceipt


class OutcomeResearchMemory:
    def __init__(self, memory: EvolutionMemory) -> None:
        self.memory = memory

    def policy(self, source_id: str, *, connection=None) -> OutcomeEligibilityPolicy | None:
        if connection is None:
            with self.memory.transaction() as db:
                return self.policy(source_id, connection=db)
        row = connection.execute("SELECT payload_json FROM outcome_activations WHERE source_id=?",
                                 (source_id,)).fetchone()
        return _loads(row[0]) if row else None

    def receipts(self, source_id: str, *, connection=None) -> tuple[OutcomeReceipt, ...]:
        if connection is None:
            with self.memory.transaction() as db:
                return self.receipts(source_id, connection=db)
        rows = connection.execute("SELECT payload_json FROM outcome_receipts WHERE source_id=? ORDER BY source_outcome_id",
                                  (source_id,)).fetchall()
        return tuple(_loads(row[0]) for row in rows)

    def cohort(self, cohort_id: str) -> FrozenResearchCohort | None:
        with self.memory.transaction() as db:
            row = db.execute("SELECT payload_json FROM research_cohorts WHERE cohort_id=?", (cohort_id,)).fetchone()
            return _loads(row[0]) if row else None

    def freeze(self, cohort: FrozenResearchCohort) -> bool:
        """Validate every reference in one transaction; never update a frozen row."""
        with self.memory.transaction() as db:
            policy = self.policy(cohort.source_id, connection=db)
            if policy is None or (policy.policy_id, policy.version) != (cohort.policy_id, cohort.policy_version):
                raise ValueError("Cohort requires the activated policy.")
            if cohort.cutoff < policy.activation_watermark:
                raise ValueError("Cohort cutoff precedes activation.")
            receipts = {row.source_outcome_id: row for row in self.receipts(cohort.source_id, connection=db)}
            for identity, fingerprint in cohort.members:
                row = receipts.get(identity)
                if row is None or row.source_fingerprint != fingerprint:
                    raise ValueError("Cohort requires eligible immutable receipts.")
                if row.track != cohort.track or row.model_versions != cohort.model_versions:
                    raise ValueError("Cohort track/model scope mismatch.")
                if row.first_observed_at > cohort.cutoff or row.close_time > cohort.cutoff:
                    raise ValueError("Cohort contains evidence unavailable at cutoff.")
            existing = db.execute("SELECT payload_json FROM research_cohorts WHERE cohort_id=?", (cohort.cohort_id,)).fetchone()
            if existing:
                if existing[0] != _dumps(cohort):
                    raise ValueError("Frozen cohort is immutable.")
                return False
            db.execute("INSERT INTO research_cohorts VALUES (?,?,?)",
                       (cohort.cohort_id, cohort.fingerprint, _dumps(cohort)))
            return True
