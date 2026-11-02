"""Manually requested, factual frozen-cohort reports. No research lifecycle actions."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
import sqlite3

from alfred_trader.phase10.performance import _metrics, _breakdown
from .memory import EvolutionMemory, _dumps
from .models import AuditActor, AuditEvent, AuditEventType, Observation, Severity, utc_now
from .outcome_contracts import OutcomeReadiness, digest
from .phase10 import CompleteOutcomeAdapter
from .readiness import ForbiddenEvidenceRegister, cohort_readiness


@dataclass(frozen=True)
class ManualResearchResult:
    readiness: OutcomeReadiness
    observation: Observation | None = None
    diagnosis: Observation | None = None
    created: bool = False


def _distribution(rows: tuple, field: str) -> dict[str, int]:
    return dict(sorted(Counter(getattr(row, field) or "UNAVAILABLE" for row in rows).items()))


def _runs(rows: tuple) -> dict[str, int]:
    longest = {"WIN": 0, "LOSS": 0, "BREAKEVEN": 0}
    previous = None
    length = 0
    for row in rows:
        label = "WIN" if row.net_pnl > 0 else "LOSS" if row.net_pnl < 0 else "BREAKEVEN"
        length = length + 1 if label == previous else 1
        longest[label] = max(longest[label], length)
        previous = label
    return longest


class ManualCohortResearch:
    def __init__(self, database: str, memory: EvolutionMemory) -> None:
        self.adapter = CompleteOutcomeAdapter(database, memory)
        self.memory = memory

    def report(self, cohort_id: str, *, register: ForbiddenEvidenceRegister | None,
               bucket: tuple[str, str] | None = None) -> ManualResearchResult:
        """Only READY evidence can append reports; repeated payloads must match exactly."""
        cohort = self.adapter.research.cohort(cohort_id)
        policy = self.adapter.research.policy(self.adapter.source_id)
        receipts = self.adapter.research.receipts(self.adapter.source_id)
        with self.memory.transaction() as db:
            exclusions = db.execute("SELECT source_outcome_id,reason,first_observed_at FROM outcome_exclusions WHERE source_id=?",
                                    (self.adapter.source_id,)).fetchall()
        try:
            snapshot = self.adapter._snapshot()
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            return ManualResearchResult(OutcomeReadiness("NOT_READY", ("UNAVAILABLE_OR_CONFLICTING_SOURCE_EVIDENCE",), None, False))
        if cohort is not None and cohort.source_id != self.adapter.source_id:
            return ManualResearchResult(OutcomeReadiness("NOT_READY", ("MIXED_SOURCE_SCOPE",), None, False))
        readiness = cohort_readiness(cohort, policy, receipts, snapshot, register,
                                     excluded_ids=tuple(row[0] for row in exclusions), bucket=bucket)
        if readiness.status != "READY":
            return ManualResearchResult(readiness)
        identities = {identity for identity, _ in cohort.members}
        rows = tuple(sorted((row for row in snapshot if row.position_outcome_id in identities),
                            key=lambda row: (row.close_time, row.position_id)))
        quality = dict(sorted(Counter(reason for _, reason, observed in exclusions
                                      if observed <= cohort.cutoff.isoformat()).items()))
        evidence = {"cohort_id": cohort.cohort_id, "cohort_fingerprint": cohort.fingerprint,
            "policy_id": policy.policy_id, "policy_version": policy.version,
            "register_fingerprint": register.fingerprint, "track": cohort.track,
            "model_versions": cohort.model_versions, "cutoff": cohort.cutoff.isoformat(),
            "complete_count": len(rows), "close_date_range": (rows[0].close_time.isoformat(), rows[-1].close_time.isoformat()),
            "symbol_distribution": _distribution(rows, "symbol"),
            "direction_distribution": _distribution(rows, "direction"),
            "regime_distribution": _distribution(rows, "regime_at_entry"),
            "performance": _metrics(rows), "quality_counts": {"COMPLETE": len(rows), "PARTIAL": 0, "INVALID": 0},
            "source_exclusion_counts_at_cutoff": quality,
            "bucket_request": bucket, "meaning": "DESCRIPTIVE_RESEARCH_ONLY_NOT_TRAINING_OR_PROMOTION"}
        diagnostic = {"cohort_fingerprint": cohort.fingerprint, "register_fingerprint": register.fingerprint,
            "concentration": {field: _distribution(rows, field) for field in ("symbol", "direction", "regime_at_entry")},
            "performance_by_symbol": _breakdown(rows, lambda row: row.symbol),
            "performance_by_regime": _breakdown(rows, lambda row: row.regime_at_entry or "UNAVAILABLE"),
            "performance_by_direction": _breakdown(rows, lambda row: row.direction),
            "longest_close_order_runs": _runs(rows),
            "cost_patterns": {field: None if any(getattr(row, field) is None for row in rows)
                              else math.fsum(getattr(row, field) for row in rows)
                              for field in ("entry_fee", "exit_fees", "total_fees", "estimated_slippage")},
            "drawdown": None, "drawdown_status": "UNAVAILABLE_NO_PHASE9_EQUITY_LEDGER",
            "limitations": ("Close-order runs are descriptive, not independent statistical trials.",
                            "Unknown costs remain unavailable; slippage is attribution, not an additional deduction.",
                            "No causal claims, tuning or parameter recommendations.")}
        identity = digest([cohort.cohort_id, cohort.fingerprint])
        def observation(kind: str, metrics: dict) -> Observation:
            return Observation(f"EV2-{kind}-{identity}", cohort.cutoff, "manual-complete-cohort-v1",
                "COMPLETE_OUTCOME_RESEARCH", kind, Severity.INFO,
                f"Descriptive {kind.lower()} of {len(rows)} COMPLETE closed-position outcomes.",
                metrics, tuple(sorted({row.symbol for row in rows})),
                tuple(sorted({row.regime_at_entry or "UNAVAILABLE" for row in rows})),
                (cohort.cohort_id, cohort.fingerprint))
        factual = observation("OBSERVATION", evidence)
        diagnosis = observation("DIAGNOSIS", diagnostic)
        created = False
        with self.memory.transaction() as db:
            # Validate both before inserting either, so conflicts cannot leave half a report.
            for item in (factual, diagnosis):
                previous = db.execute("SELECT payload_json FROM observations WHERE observation_id=?", (item.observation_id,)).fetchone()
                if previous and previous[0] != _dumps(item):
                    raise ValueError("Immutable research observation/diagnosis conflict.")
            for item in (factual, diagnosis):
                inserted = self.memory.save_observation(item, if_absent=True, connection=db)
                if inserted:
                    self.memory.save_audit_event(AuditEvent(
                        audit_id=self.memory.next_id("A", "audit_events", connection=db), timestamp=utc_now(),
                        event_type=AuditEventType.OBSERVATION_CREATED, entity_id=item.observation_id,
                        actor=AuditActor.HUMAN, reason="Manual READY cohort descriptive report.",
                        metadata={"cohort_fingerprint": cohort.fingerprint}), connection=db)
                    created = True
        return ManualResearchResult(readiness, factual, diagnosis, created)
