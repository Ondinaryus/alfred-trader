"""Explicit, manually invoked COMPLETE V2 bridge. No synchronization/execution."""

from __future__ import annotations

from dataclasses import dataclass, replace
from contextlib import closing
from datetime import datetime
import json
import math
from pathlib import Path

from alfred_trader.phase10.position_contracts import OutcomeQuality, PositionOutcome
from alfred_trader.phase10.position_store import PositionOutcomeStore, _decode_outcome
from .memory import EvolutionMemory, _dumps
from .outcome_contracts import ADAPTER_VERSION, OutcomeEligibilityPolicy, OutcomeReceipt, utc
from .outcome_memory import OutcomeResearchMemory


@dataclass(frozen=True)
class IngestionResult:
    admitted: int
    duplicates: int
    excluded: int
    rejected: tuple[tuple[str, str], ...]


class CompleteOutcomeAdapter:
    def __init__(self, database: str | Path, memory: EvolutionMemory) -> None:
        path = Path(database).resolve()
        if path == memory.db_path.resolve() or (path.exists() and path.samefile(memory.db_path)):
            raise ValueError("Evolution and V2 databases must be separate.")
        self.source_id = str(path)
        self.source = PositionOutcomeStore(path, read_only=True)
        self.research = OutcomeResearchMemory(memory)

    def _snapshot(self) -> tuple[PositionOutcome, ...]:
        """One read-only snapshot; indexed identity/quality must match payload."""
        with closing(self.source._connect()) as db:
            rows = db.execute("SELECT position_outcome_id,position_id,track,symbol,close_time,quality,fingerprint,payload_json FROM position_outcomes ORDER BY position_outcome_id").fetchall()
        outcomes = []
        for identity, position, track, symbol, closed, quality, fingerprint, payload in rows:
            row = _decode_outcome(json.loads(payload))
            if (identity, position, track, symbol, closed, quality, fingerprint) != (
                row.position_outcome_id, row.position_id, row.track.value, row.symbol,
                row.close_time.isoformat(), row.quality.value, row.fingerprint
            ):
                raise ValueError("Source indexed evidence/payload conflict.")
            outcomes.append(row)
        return tuple(outcomes)

    def activate(self, policy: OutcomeEligibilityPolicy, *, observed_at: datetime) -> bool:
        """Freeze policy once and exclude all existing identities regardless of quality."""
        observed_at = utc(observed_at)
        if observed_at != policy.activation_watermark:
            raise ValueError("Activation snapshot must be observed at its watermark.")
        with self.research.memory.transaction() as db:
            existing = self.research.policy(self.source_id, connection=db)
            if existing is not None:
                if existing != policy:
                    raise ValueError("Activation policy is immutable; cannot reset watermark.")
                return False
            outcomes = self._snapshot()
            db.execute("INSERT INTO outcome_activations VALUES (?,?)", (self.source_id, _dumps(policy)))
            db.executemany("INSERT INTO outcome_exclusions VALUES (?,?,?,?,?)",
                           [(self.source_id, row.position_outcome_id, row.fingerprint,
                             "PRE_ACTIVATION", observed_at.isoformat()) for row in outcomes])
            return True

    @staticmethod
    def _rejection(row: PositionOutcome) -> str | None:
        if row.quality is not OutcomeQuality.COMPLETE:
            return "NOT_COMPLETE"
        if replace(row, fingerprint="").fingerprint != row.fingerprint:
            return "FINGERPRINT_MISMATCH"
        versions = (row.entry_model_version, row.exit_model_version, row.risk_engine_version)
        provenance = (row.opening_trace_id, row.source_fingerprint, *versions,
                      *row.data_fingerprints.keys(), *row.data_fingerprints.values(), *row.evaluation_ids)
        if not row.data_fingerprints or not row.evaluation_ids or any(
            not isinstance(value, str) or not value.strip() or value.strip().upper() in {"UNKNOWN", "UNAVAILABLE"}
            for value in provenance
        ):
            return "MISSING_PROVENANCE"
        if not math.isfinite(row.net_pnl) or row.decision_time > row.entry_time:
            return "INVALID_FINAL_EVIDENCE"
        return None

    def ingest(self, *, observed_at: datetime) -> IngestionResult:
        """Atomic batch: conflicting existing identity aborts every receipt insert."""
        observed_at = utc(observed_at)
        admitted = duplicates = excluded = 0
        rejected = []
        with self.research.memory.transaction() as db:
            policy = self.research.policy(self.source_id, connection=db)
            if policy is None:
                raise ValueError("NOT_READY: source has not been activated.")
            if observed_at < policy.activation_watermark:
                raise ValueError("Observation precedes activation.")
            existing = {row.source_outcome_id: row for row in self.research.receipts(self.source_id, connection=db)}
            exclusions = dict(db.execute("SELECT source_outcome_id,source_fingerprint FROM outcome_exclusions WHERE source_id=?",
                                         (self.source_id,)).fetchall())
            for row in self._snapshot():
                identity = row.position_outcome_id
                previous = existing.get(identity)
                known = previous.source_fingerprint if previous else exclusions.get(identity)
                if known is not None and known != row.fingerprint:
                    raise ValueError("Source identity fingerprint conflict; ingestion aborted.")
                if identity in exclusions:
                    excluded += 1
                    continue
                if previous and replace(row, fingerprint="").fingerprint != previous.source_fingerprint:
                    raise ValueError("Source payload conflict; ingestion aborted.")
                reason = self._rejection(row)
                if reason:
                    rejected.append((identity, reason))
                    db.execute("INSERT INTO outcome_exclusions VALUES (?,?,?,?,?)",
                               (self.source_id, identity, row.fingerprint, reason, observed_at.isoformat()))
                    continue
                if previous:
                    duplicates += 1
                    continue
                if row.close_time <= policy.activation_watermark:
                    excluded += 1
                    db.execute("INSERT INTO outcome_exclusions VALUES (?,?,?,?,?)",
                               (self.source_id, identity, row.fingerprint, "PRE_ACTIVATION_CLOSURE", observed_at.isoformat()))
                    continue
                if row.close_time > observed_at:
                    rejected.append((identity, "FUTURE_CLOSURE"))
                    continue
                receipt = OutcomeReceipt(self.source_id, identity, row.fingerprint, row.track.value,
                    row.symbol, (row.entry_model_version, row.exit_model_version, row.risk_engine_version),
                    row.close_time, observed_at, ADAPTER_VERSION, policy.policy_id, policy.version)
                db.execute("INSERT INTO outcome_receipts VALUES (?,?,?,?)",
                           (self.source_id, identity, row.fingerprint, _dumps(receipt)))
                admitted += 1
        return IngestionResult(admitted, duplicates, excluded, tuple(rejected))
