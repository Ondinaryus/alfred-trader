"""Append-once safety records in Evolution only; legacy jobs/results untouched."""
from __future__ import annotations

from .memory import EvolutionMemory, _dumps, _loads
from .training_contracts import TrainingSafetyManifest, TrainingReadinessReport


class TrainingSafetyMemory:
    def __init__(self, memory: EvolutionMemory) -> None:
        self.memory = memory

    def _save(self, table: str, identity: str, value: object, fingerprint: str) -> bool:
        with self.memory.transaction() as db:
            previous = db.execute(f"SELECT fingerprint,payload_json FROM {table} WHERE record_id=?", (identity,)).fetchone()
            payload = _dumps(value)
            if previous:
                if tuple(previous) != (fingerprint, payload):
                    raise ValueError("Immutable training safety identity conflict.")
                return False
            db.execute(f"INSERT INTO {table} VALUES (?,?,?)", (identity, fingerprint, payload))
            return True

    def save_manifest(self, manifest: TrainingSafetyManifest) -> bool:
        return self._save("training_safety_manifests", manifest.manifest_id, manifest, manifest.fingerprint)

    def save_report(self, report: TrainingReadinessReport) -> bool:
        with self.memory.transaction() as db:
            row = db.execute("SELECT fingerprint FROM training_safety_manifests WHERE record_id=?", (report.manifest_id,)).fetchone()
            if row is None or row[0] != report.manifest_fingerprint:
                raise ValueError("Readiness report requires the exact persisted safety manifest.")
        return self._save("training_readiness_reports", report.report_id, report, report.fingerprint)

    def get_manifest(self, identity: str) -> TrainingSafetyManifest | None:
        with self.memory.transaction() as db:
            row = db.execute("SELECT fingerprint,payload_json FROM training_safety_manifests WHERE record_id=?", (identity,)).fetchone()
            if row is None:
                return None
            value = _loads(row[1])
            if value.fingerprint != row[0]:
                raise ValueError("Persisted safety manifest fingerprint conflict.")
            return value
