"""Dedicated SQLite research memory for the Evolution Engine.

This database is intentionally separate from both the paper journal and the
historical candle cache.  Records are retained; normal APIs never delete failed
or rejected research.  This module is trusted administrative persistence, not
an authorization boundary.  Governed lifecycle changes must flow through the
Evolution services and active-champion changes through ComponentRegistry.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import fields, is_dataclass, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Iterator, Mapping, TypeVar

from . import models as _models
from .counterfactual import CounterfactualResult
from .models import (
    AuditEvent,
    CandidateArtifact,
    ChampionHistory,
    ComponentRegistration,
    DriftEvent,
    EvolutionCycle,
    Experiment,
    ExperimentResult,
    Hypothesis,
    Observation,
    PromotionDecision,
    PromotionGateSet,
    ResearchItem,
    ShadowComparison,
    TrainingJob,
    TrainingResult,
)


class EvolutionStorageError(RuntimeError):
    pass


T = TypeVar("T")


def _type_maps() -> tuple[dict[str, type[Any]], dict[str, type[Enum]]]:
    dataclasses: dict[str, type[Any]] = {}
    enums: dict[str, type[Enum]] = {}
    for module in (_models, __import__("alfred_trader.evolution.counterfactual", fromlist=["*"]),
                   __import__("alfred_trader.evolution.outcome_contracts", fromlist=["*"]),
                   __import__("alfred_trader.evolution.plan_contracts", fromlist=["*"]),
                   __import__("alfred_trader.evolution.training_contracts", fromlist=["*"])):
        for name in dir(module):
            value = getattr(module, name)
            if isinstance(value, type) and is_dataclass(value):
                dataclasses[name] = value
            if isinstance(value, type) and issubclass(value, Enum):
                enums[name] = value
    return dataclasses, enums


_DATACLASS_TYPES, _ENUM_TYPES = _type_maps()


def _encode(value: object) -> object:
    if isinstance(value, datetime):
        return {"__datetime__": value.isoformat()}
    if isinstance(value, Enum):
        return {"__enum__": type(value).__name__, "value": value.value}
    if is_dataclass(value):
        return {
            "__dataclass__": type(value).__name__,
            "fields": {item.name: _encode(getattr(value, item.name)) for item in fields(value)},
        }
    if isinstance(value, tuple):
        return {"__tuple__": [_encode(item) for item in value]}
    if isinstance(value, Mapping):
        return {str(key): _encode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_encode(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"Unsupported Evolution memory value: {type(value).__name__}.")


def _decode(value: object) -> object:
    if isinstance(value, list):
        return [_decode(item) for item in value]
    if not isinstance(value, dict):
        return value
    if "__datetime__" in value:
        return datetime.fromisoformat(str(value["__datetime__"]))
    if "__enum__" in value:
        enum_type = _ENUM_TYPES[str(value["__enum__"])]
        return enum_type(value["value"])
    if "__tuple__" in value:
        return tuple(_decode(item) for item in value["__tuple__"])
    if "__dataclass__" in value:
        data_type = _DATACLASS_TYPES[str(value["__dataclass__"])]
        payload = value.get("fields", {})
        return data_type(**{key: _decode(item) for key, item in payload.items()})
    return {str(key): _decode(item) for key, item in value.items()}


def _dumps(value: object) -> str:
    return json.dumps(_encode(value), sort_keys=True, separators=(",", ":"))


def _loads(value: str) -> object:
    return _decode(json.loads(value))


_TABLE_PRIMARY_KEYS: Mapping[str, str] = {
    "observations": "observation_id",
    "research_items": "research_id",
    "hypotheses": "hypothesis_id",
    "experiments": "experiment_id",
    "experiment_results": "result_id",
    "candidate_artifacts": "candidate_id",
    "component_registry": "registration_id",
    "champion_history": "history_id",
    "promotion_gate_sets": "gate_set_id",
    "promotion_decisions": "decision_id",
    "drift_events": "drift_id",
    "audit_events": "audit_id",
    "evolution_cycles": "cycle_id",
    "counterfactual_results": "result_id",
    "shadow_comparisons": "comparison_id",
    "training_jobs": "job_id",
    "training_results": "job_id",
}


class EvolutionMemory:
    """Append-oriented Evolution memory with explicit immutable-field guards."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        try:
            if self.db_path.exists() and self.db_path.is_dir():
                raise EvolutionStorageError(
                    f"Evolution database path is a directory: {self.db_path}"
                )
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._create_schema()
        except (OSError, sqlite3.Error) as exc:
            raise EvolutionStorageError(
                f"Evolution memory is unavailable; trading/reference state was not changed: {exc}"
            ) from exc

    def _connect(self) -> sqlite3.Connection:
        try:
            connection = sqlite3.connect(self.db_path, timeout=10.0)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            return connection
        except sqlite3.Error as exc:
            raise EvolutionStorageError(f"Evolution memory connection failed: {exc}") from exc

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        """Commit/rollback and always close the SQLite handle."""

        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _create_schema(self) -> None:
        schemas = {
            "training_safety_manifests": "record_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, payload_json TEXT NOT NULL",
            "training_readiness_reports": "record_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, payload_json TEXT NOT NULL",
            "manual_hypothesis_bindings": "hypothesis_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, payload_json TEXT NOT NULL",
            "manual_experiment_bindings": "experiment_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, payload_json TEXT NOT NULL",
            "outcome_activations": "source_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL",
            "outcome_exclusions": "source_id TEXT NOT NULL, source_outcome_id TEXT NOT NULL, source_fingerprint TEXT NOT NULL, reason TEXT NOT NULL, first_observed_at TEXT NOT NULL, PRIMARY KEY(source_id, source_outcome_id)",
            "outcome_receipts": "source_id TEXT NOT NULL, source_outcome_id TEXT NOT NULL, source_fingerprint TEXT NOT NULL, payload_json TEXT NOT NULL, PRIMARY KEY(source_id, source_outcome_id)",
            "research_cohorts": "cohort_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, payload_json TEXT NOT NULL",
            "observations": "observation_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, component TEXT NOT NULL, status TEXT NOT NULL, payload_json TEXT NOT NULL",
            "research_items": "research_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, topic TEXT NOT NULL, status TEXT NOT NULL, payload_json TEXT NOT NULL",
            "hypotheses": "hypothesis_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, target_component TEXT NOT NULL, status TEXT NOT NULL, normalized_statement TEXT NOT NULL, payload_json TEXT NOT NULL",
            "experiments": "experiment_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, hypothesis_id TEXT NOT NULL, target_component TEXT NOT NULL, status TEXT NOT NULL, manifest_hash TEXT, manifest_frozen_at TEXT, untouched_test_opened_at TEXT, demonstration_only INTEGER NOT NULL, payload_json TEXT NOT NULL",
            "experiment_results": "result_id TEXT PRIMARY KEY, experiment_id TEXT NOT NULL, created_at TEXT NOT NULL, test_status TEXT NOT NULL, payload_json TEXT NOT NULL",
            "candidate_artifacts": "candidate_id TEXT PRIMARY KEY, experiment_id TEXT NOT NULL, component_type TEXT NOT NULL, status TEXT NOT NULL, demonstration_only INTEGER NOT NULL, payload_json TEXT NOT NULL",
            "component_registry": "registration_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, component_type TEXT NOT NULL, status TEXT NOT NULL, active INTEGER NOT NULL, updated_at TEXT NOT NULL, payload_json TEXT NOT NULL",
            "champion_history": "history_id TEXT PRIMARY KEY, component_type TEXT NOT NULL, old_champion_id TEXT, new_champion_id TEXT NOT NULL, experiment_id TEXT NOT NULL, timestamp TEXT NOT NULL, payload_json TEXT NOT NULL",
            "promotion_gate_sets": "gate_set_id TEXT PRIMARY KEY, experiment_id TEXT NOT NULL, created_at TEXT NOT NULL, frozen_at TEXT, untouched_test_opened_at TEXT, gates_hash TEXT NOT NULL, payload_json TEXT NOT NULL",
            "promotion_decisions": "decision_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, experiment_id TEXT NOT NULL, evaluated_at TEXT NOT NULL, eligible INTEGER NOT NULL, decision TEXT NOT NULL, payload_json TEXT NOT NULL",
            "drift_events": "drift_id TEXT PRIMARY KEY, detected_at TEXT NOT NULL, component TEXT NOT NULL, drift_type TEXT NOT NULL, status TEXT NOT NULL, payload_json TEXT NOT NULL",
            "audit_events": "audit_id TEXT PRIMARY KEY, timestamp TEXT NOT NULL, event_type TEXT NOT NULL, entity_id TEXT NOT NULL, actor TEXT NOT NULL, payload_json TEXT NOT NULL",
            "evolution_cycles": "cycle_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, status TEXT NOT NULL, payload_json TEXT NOT NULL",
            "counterfactual_results": "result_id TEXT PRIMARY KEY, trade_id TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL, payload_json TEXT NOT NULL",
            "shadow_comparisons": "comparison_id TEXT PRIMARY KEY, component_type TEXT NOT NULL, timestamp TEXT NOT NULL, payload_json TEXT NOT NULL",
            "training_jobs": "job_id TEXT PRIMARY KEY, component_type TEXT NOT NULL, created_at TEXT NOT NULL, payload_json TEXT NOT NULL",
            "training_results": "job_id TEXT PRIMARY KEY, completed_at TEXT NOT NULL, succeeded INTEGER NOT NULL, payload_json TEXT NOT NULL",
        }
        with self._session() as connection:
            for table, columns in schemas.items():
                connection.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns})")
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_events(entity_id, timestamp)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_experiment_status ON experiments(status, created_at)"
            )

    @staticmethod
    def _normalize_statement(statement: str) -> str:
        return " ".join(
            token for token in "".join(
                character.lower() if character.isalnum() else " " for character in statement
            ).split()
            if token
        )

    def next_id(
        self,
        prefix: str,
        table: str,
        *,
        connection: sqlite3.Connection | None = None,
    ) -> str:
        if table not in _TABLE_PRIMARY_KEYS:
            raise ValueError(f"Unknown Evolution table {table!r}.")
        key = _TABLE_PRIMARY_KEYS[table]
        if connection is not None:
            rows = connection.execute(
                f"SELECT {key} FROM {table} WHERE {key} LIKE ?", (f"{prefix}-%",)
            ).fetchall()
        else:
            with self._session() as owned:
                rows = owned.execute(
                    f"SELECT {key} FROM {table} WHERE {key} LIKE ?", (f"{prefix}-%",)
                ).fetchall()
        numbers: list[int] = []
        for row in rows:
            try:
                numbers.append(int(str(row[0]).rsplit("-", 1)[1]))
            except (ValueError, IndexError):
                continue
        return f"{prefix}-{max(numbers, default=0) + 1:04d}"

    def _insert(
        self,
        table: str,
        values: Mapping[str, object],
        *,
        if_absent: bool = False,
        connection: sqlite3.Connection | None = None,
    ) -> bool:
        if table not in _TABLE_PRIMARY_KEYS:
            raise ValueError(f"Unknown Evolution table {table!r}.")
        columns = tuple(values)
        verb = "INSERT OR IGNORE" if if_absent else "INSERT"
        sql = f"{verb} INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})"
        if connection is not None:
            cursor = connection.execute(sql, tuple(values[column] for column in columns))
            return cursor.rowcount > 0
        try:
            with self._session() as owned:
                cursor = owned.execute(sql, tuple(values[column] for column in columns))
                return cursor.rowcount > 0
        except sqlite3.IntegrityError as exc:
            raise FileExistsError(f"{table} record already exists.") from exc
        except sqlite3.Error as exc:
            raise EvolutionStorageError(f"Could not persist {table}: {exc}") from exc

    def _upsert(self, table: str, values: Mapping[str, object], *, connection: sqlite3.Connection | None = None) -> None:
        key = _TABLE_PRIMARY_KEYS[table]
        columns = tuple(values)
        updates = ", ".join(f"{column}=excluded.{column}" for column in columns if column != key)
        sql = (
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)}) "
            f"ON CONFLICT({key}) DO UPDATE SET {updates}"
        )
        if connection is not None:
            connection.execute(sql, tuple(values[column] for column in columns))
            return
        try:
            with self._session() as owned:
                owned.execute(sql, tuple(values[column] for column in columns))
        except sqlite3.Error as exc:
            raise EvolutionStorageError(f"Could not update {table}: {exc}") from exc

    def _get(
        self,
        table: str,
        identifier: str,
        *,
        connection: sqlite3.Connection | None = None,
    ) -> object:
        key = _TABLE_PRIMARY_KEYS[table]
        if connection is not None:
            row = connection.execute(
                f"SELECT payload_json FROM {table} WHERE {key} = ?", (identifier,)
            ).fetchone()
        else:
            with self._session() as owned:
                row = owned.execute(
                    f"SELECT payload_json FROM {table} WHERE {key} = ?", (identifier,)
                ).fetchone()
        if row is None:
            raise KeyError(f"{table} record {identifier!r} was not found.")
        return _loads(str(row[0]))

    def _list(self, table: str, *, order_by: str) -> tuple[object, ...]:
        with self._session() as connection:
            rows = connection.execute(
                f"SELECT payload_json FROM {table} ORDER BY {order_by}"
            ).fetchall()
        return tuple(_loads(str(row[0])) for row in rows)

    def save_observation(
        self,
        value: Observation,
        *,
        if_absent: bool = False,
        connection: sqlite3.Connection | None = None,
    ) -> bool:
        return self._insert(
            "observations",
            {"observation_id": value.observation_id, "created_at": value.created_at.isoformat(), "component": value.component, "status": value.status.value, "payload_json": _dumps(value)},
            if_absent=if_absent,
            connection=connection,
        )

    def get_observation(self, identifier: str) -> Observation:
        return self._get("observations", identifier)  # type: ignore[return-value]

    def list_observations(self) -> tuple[Observation, ...]:
        return self._list("observations", order_by="created_at, observation_id")  # type: ignore[return-value]

    def save_research_item(self, value: ResearchItem, *, if_absent: bool = False) -> bool:
        return self._insert("research_items", {"research_id": value.research_id, "created_at": value.created_at.isoformat(), "topic": value.topic, "status": value.status.value, "payload_json": _dumps(value)}, if_absent=if_absent)

    def get_research_item(self, identifier: str) -> ResearchItem:
        return self._get("research_items", identifier)  # type: ignore[return-value]

    def list_research_items(self) -> tuple[ResearchItem, ...]:
        return self._list("research_items", order_by="created_at, research_id")  # type: ignore[return-value]

    def save_hypothesis(self, value: Hypothesis, *, if_absent: bool = False, connection: sqlite3.Connection | None = None) -> bool:
        return self._insert("hypotheses", {"hypothesis_id": value.hypothesis_id, "created_at": value.created_at.isoformat(), "target_component": value.target_component, "status": value.status.value, "normalized_statement": self._normalize_statement(value.statement), "payload_json": _dumps(value)}, if_absent=if_absent, connection=connection)

    def get_hypothesis(self, identifier: str) -> Hypothesis:
        return self._get("hypotheses", identifier)  # type: ignore[return-value]

    def list_hypotheses(self) -> tuple[Hypothesis, ...]:
        return self._list("hypotheses", order_by="created_at, hypothesis_id")  # type: ignore[return-value]

    @staticmethod
    def _experiment_contract(value: Experiment) -> str:
        """Hash every field that can influence evaluation, excluding lifecycle state."""

        import hashlib

        payload = {
            "created_at": value.created_at,
            "hypothesis_id": value.hypothesis_id,
            "target_component": value.target_component,
            "baseline_version": value.baseline_version,
            "candidate_version": value.candidate_version,
            "symbols": value.symbols,
            "timeframes": value.timeframes,
            "train_period": value.train_period,
            "calibration_period": value.calibration_period,
            "validation_period": value.validation_period,
            "untouched_test_period": value.untouched_test_period,
            "feature_version": value.feature_version,
            "label_version": value.label_version,
            "model_version": value.model_version,
            "configuration": value.configuration,
            "primary_metrics": value.primary_metrics,
            "secondary_metrics": value.secondary_metrics,
            "promotion_gate_set_id": value.promotion_gate_set_id,
            "created_by": value.created_by,
            "change_level": value.change_level,
            "manifest": value.manifest,
            "demonstration_only": value.demonstration_only,
        }
        return hashlib.sha256(_dumps(payload).encode("utf-8")).hexdigest()

    def save_experiment(
        self,
        value: Experiment,
        *,
        if_absent: bool = False,
        connection: sqlite3.Connection | None = None,
    ) -> bool:
        try:
            existing = self._get(
                "experiments", value.experiment_id, connection=connection
            )
        except KeyError:
            existing = None
        if existing is not None:
            assert isinstance(existing, Experiment)
            old_hash = existing.manifest.fingerprint if existing.manifest else None
            new_hash = value.manifest.fingerprint if value.manifest else None
            if existing.manifest_frozen_at is not None and old_hash != new_hash:
                raise ValueError("A frozen experiment manifest cannot be silently changed.")
            if existing.untouched_test_opened_at is not None and old_hash != new_hash:
                raise ValueError("Opened untouched-test evidence requires a new experiment ID.")
            if existing.manifest_frozen_at is not None:
                if value.manifest_frozen_at != existing.manifest_frozen_at:
                    raise ValueError("A frozen experiment cannot be thawed or re-frozen.")
                if self._experiment_contract(existing) != self._experiment_contract(value):
                    raise ValueError(
                        "A frozen experiment evaluation contract cannot be changed. "
                        "Create a new experiment ID."
                    )
            if existing.untouched_test_opened_at is not None and (
                value.untouched_test_opened_at != existing.untouched_test_opened_at
            ):
                raise ValueError("An opened untouched test cannot be cleared or reopened.")
            if existing.untouched_test_opened_at is not None and (
                value.untouched_candidate_id != existing.untouched_candidate_id
            ):
                raise ValueError(
                    "Untouched evidence cannot be rebound to another candidate."
                )
        values = {"experiment_id": value.experiment_id, "created_at": value.created_at.isoformat(), "hypothesis_id": value.hypothesis_id, "target_component": value.target_component, "status": value.status.value, "manifest_hash": value.manifest.fingerprint if value.manifest else None, "manifest_frozen_at": value.manifest_frozen_at.isoformat() if value.manifest_frozen_at else None, "untouched_test_opened_at": value.untouched_test_opened_at.isoformat() if value.untouched_test_opened_at else None, "demonstration_only": int(value.demonstration_only), "payload_json": _dumps(value)}
        if existing is None:
            return self._insert(
                "experiments", values, if_absent=if_absent, connection=connection
            )
        self._upsert("experiments", values, connection=connection)
        return True

    def get_experiment(self, identifier: str) -> Experiment:
        return self._get("experiments", identifier)  # type: ignore[return-value]

    def list_experiments(self) -> tuple[Experiment, ...]:
        return self._list("experiments", order_by="created_at, experiment_id")  # type: ignore[return-value]

    def save_experiment_result(
        self,
        value: ExperimentResult,
        *,
        if_absent: bool = False,
        connection: sqlite3.Connection | None = None,
    ) -> bool:
        return self._insert(
            "experiment_results",
            {"result_id": value.result_id, "experiment_id": value.experiment_id, "created_at": value.created_at.isoformat(), "test_status": value.test_status, "payload_json": _dumps(value)},
            if_absent=if_absent,
            connection=connection,
        )

    def list_experiment_results(self) -> tuple[ExperimentResult, ...]:
        return self._list("experiment_results", order_by="created_at, result_id")  # type: ignore[return-value]

    def get_experiment_result(self, identifier: str) -> ExperimentResult:
        return self._get("experiment_results", identifier)  # type: ignore[return-value]

    def save_candidate(
        self,
        value: CandidateArtifact,
        *,
        if_absent: bool = False,
        connection: sqlite3.Connection | None = None,
    ) -> bool:
        values = {"candidate_id": value.candidate_id, "experiment_id": value.experiment_id, "component_type": value.component_type.value, "status": value.status.value, "demonstration_only": int(value.demonstration_only), "payload_json": _dumps(value)}
        try:
            existing = self._get(
                "candidate_artifacts", value.candidate_id, connection=connection
            )
        except KeyError:
            existing = None
        if existing is None:
            return self._insert(
                "candidate_artifacts", values, if_absent=if_absent, connection=connection
            )
        assert isinstance(existing, CandidateArtifact)
        if (
            existing.component_type != value.component_type
            or existing.version != value.version
            or existing.experiment_id != value.experiment_id
            or existing.artifact_location != value.artifact_location
            or dict(existing.configuration) != dict(value.configuration)
        ):
            raise ValueError("Candidate identity and artifact configuration are immutable.")
        self._upsert("candidate_artifacts", values, connection=connection)
        return True

    def get_candidate(self, identifier: str) -> CandidateArtifact:
        return self._get("candidate_artifacts", identifier)  # type: ignore[return-value]

    def list_candidates(self) -> tuple[CandidateArtifact, ...]:
        return self._list("candidate_artifacts", order_by="candidate_id")  # type: ignore[return-value]

    def save_component_registration(self, value: ComponentRegistration, *, connection: sqlite3.Connection | None = None) -> None:
        identifier = f"{value.component_type.value}|{value.candidate_id}"
        self._upsert("component_registry", {"registration_id": identifier, "candidate_id": value.candidate_id, "component_type": value.component_type.value, "status": value.status.value, "active": int(value.active), "updated_at": value.updated_at.isoformat(), "payload_json": _dumps(value)}, connection=connection)

    def list_component_registrations(self) -> tuple[ComponentRegistration, ...]:
        return self._list("component_registry", order_by="component_type, updated_at, candidate_id")  # type: ignore[return-value]

    def save_champion_history(self, value: ChampionHistory, *, connection: sqlite3.Connection | None = None) -> None:
        self._insert("champion_history", {"history_id": value.history_id, "component_type": value.component_type.value, "old_champion_id": value.old_champion_id, "new_champion_id": value.new_champion_id, "experiment_id": value.experiment_id, "timestamp": value.timestamp.isoformat(), "payload_json": _dumps(value)}, connection=connection)

    def list_champion_history(self) -> tuple[ChampionHistory, ...]:
        return self._list("champion_history", order_by="timestamp, history_id")  # type: ignore[return-value]

    @staticmethod
    def _gates_hash(value: PromotionGateSet) -> str:
        import hashlib
        return hashlib.sha256(_dumps(value.gates).encode("utf-8")).hexdigest()

    def save_gate_set(
        self,
        value: PromotionGateSet,
        *,
        if_absent: bool = False,
        connection: sqlite3.Connection | None = None,
    ) -> bool:
        try:
            existing = self._get(
                "promotion_gate_sets", value.gate_set_id, connection=connection
            )
        except KeyError:
            existing = None
        if existing is not None:
            assert isinstance(existing, PromotionGateSet)
            if (
                existing.experiment_id != value.experiment_id
                or existing.created_at != value.created_at
            ):
                raise ValueError(
                    "Promotion gate-set identity and creation timestamp are immutable."
                )
            changed = self._gates_hash(existing) != self._gates_hash(value)
            if changed and (existing.frozen_at is not None or existing.untouched_test_opened_at is not None):
                raise ValueError("Frozen or opened promotion gates cannot be modified.")
            if existing.frozen_at is not None and value.frozen_at != existing.frozen_at:
                raise ValueError("A frozen gate set cannot be thawed or re-frozen.")
            if existing.untouched_test_opened_at is not None and (
                value.untouched_test_opened_at != existing.untouched_test_opened_at
            ):
                raise ValueError("Opened gate evidence cannot be cleared or reopened.")
        values = {"gate_set_id": value.gate_set_id, "experiment_id": value.experiment_id, "created_at": value.created_at.isoformat(), "frozen_at": value.frozen_at.isoformat() if value.frozen_at else None, "untouched_test_opened_at": value.untouched_test_opened_at.isoformat() if value.untouched_test_opened_at else None, "gates_hash": self._gates_hash(value), "payload_json": _dumps(value)}
        if existing is None:
            return self._insert(
                "promotion_gate_sets", values, if_absent=if_absent, connection=connection
            )
        self._upsert("promotion_gate_sets", values, connection=connection)
        return True

    def get_gate_set(self, identifier: str) -> PromotionGateSet:
        return self._get("promotion_gate_sets", identifier)  # type: ignore[return-value]

    def list_gate_sets(self) -> tuple[PromotionGateSet, ...]:
        return self._list("promotion_gate_sets", order_by="created_at, gate_set_id")  # type: ignore[return-value]

    def save_promotion_decision(
        self,
        value: PromotionDecision,
        *,
        if_absent: bool = False,
        connection: sqlite3.Connection | None = None,
    ) -> bool:
        return self._insert(
            "promotion_decisions",
            {"decision_id": value.decision_id, "candidate_id": value.candidate_id, "experiment_id": value.experiment_id, "evaluated_at": value.evaluated_at.isoformat(), "eligible": int(value.eligible), "decision": value.decision.value, "payload_json": _dumps(value)},
            if_absent=if_absent,
            connection=connection,
        )

    def get_promotion_decision(self, identifier: str) -> PromotionDecision:
        return self._get("promotion_decisions", identifier)  # type: ignore[return-value]

    def list_promotion_decisions(self) -> tuple[PromotionDecision, ...]:
        return self._list("promotion_decisions", order_by="evaluated_at, decision_id")  # type: ignore[return-value]

    def save_drift_event(self, value: DriftEvent, *, if_absent: bool = False) -> bool:
        return self._insert("drift_events", {"drift_id": value.drift_id, "detected_at": value.detected_at.isoformat(), "component": value.component, "drift_type": value.drift_type.value, "status": value.status.value, "payload_json": _dumps(value)}, if_absent=if_absent)

    def get_drift_event(self, identifier: str) -> DriftEvent:
        return self._get("drift_events", identifier)  # type: ignore[return-value]

    def list_drift_events(self) -> tuple[DriftEvent, ...]:
        return self._list("drift_events", order_by="detected_at, drift_id")  # type: ignore[return-value]

    def save_audit_event(self, value: AuditEvent, *, if_absent: bool = False, connection: sqlite3.Connection | None = None) -> bool:
        return self._insert("audit_events", {"audit_id": value.audit_id, "timestamp": value.timestamp.isoformat(), "event_type": value.event_type.value, "entity_id": value.entity_id, "actor": value.actor.value, "payload_json": _dumps(value)}, if_absent=if_absent, connection=connection)

    def list_audit_events(self) -> tuple[AuditEvent, ...]:
        return self._list("audit_events", order_by="timestamp, audit_id")  # type: ignore[return-value]

    def save_cycle(self, value: EvolutionCycle, *, if_absent: bool = False) -> bool:
        try:
            self._get("evolution_cycles", value.cycle_id)
            exists = True
        except KeyError:
            exists = False
        values = {"cycle_id": value.cycle_id, "started_at": value.started_at.isoformat(), "status": value.status.value, "payload_json": _dumps(value)}
        if exists:
            self._upsert("evolution_cycles", values)
            return True
        return self._insert("evolution_cycles", values, if_absent=if_absent)

    def get_cycle(self, identifier: str) -> EvolutionCycle:
        return self._get("evolution_cycles", identifier)  # type: ignore[return-value]

    def list_cycles(self) -> tuple[EvolutionCycle, ...]:
        return self._list("evolution_cycles", order_by="started_at, cycle_id")  # type: ignore[return-value]

    def save_counterfactual(self, value: CounterfactualResult, *, if_absent: bool = False) -> bool:
        return self._insert("counterfactual_results", {"result_id": value.result_id, "trade_id": value.trade_id, "created_at": value.created_at.isoformat(), "status": value.status.value, "payload_json": _dumps(value)}, if_absent=if_absent)

    def get_counterfactual(self, identifier: str) -> CounterfactualResult:
        return self._get("counterfactual_results", identifier)  # type: ignore[return-value]

    def list_counterfactuals(self) -> tuple[CounterfactualResult, ...]:
        return self._list("counterfactual_results", order_by="created_at, result_id")  # type: ignore[return-value]

    def save_shadow_comparison(self, value: ShadowComparison, *, if_absent: bool = False) -> bool:
        values = {
            "comparison_id": value.comparison_id,
            "component_type": value.component.value,
            "timestamp": value.timestamp.isoformat(),
            "payload_json": _dumps(value),
        }
        try:
            existing = self._get("shadow_comparisons", value.comparison_id)
        except KeyError:
            existing = None
        if existing is None:
            return self._insert(
                "shadow_comparisons", values, if_absent=if_absent
            )
        assert isinstance(existing, ShadowComparison)
        immutable_existing = replace(existing, actual_later_outcome=None)
        immutable_new = replace(value, actual_later_outcome=None)
        if immutable_existing != immutable_new:
            raise ValueError(
                "Shadow prediction identity and point-in-time inputs are immutable."
            )
        if existing.actual_later_outcome is not None:
            if value.actual_later_outcome != existing.actual_later_outcome:
                raise ValueError("A recorded shadow outcome cannot be changed or cleared.")
            return False
        if value.actual_later_outcome is None:
            return False
        self._upsert("shadow_comparisons", values)
        return True

    def get_shadow_comparison(self, identifier: str) -> ShadowComparison:
        return self._get("shadow_comparisons", identifier)  # type: ignore[return-value]

    def list_shadow_comparisons(self) -> tuple[ShadowComparison, ...]:
        return self._list("shadow_comparisons", order_by="timestamp, comparison_id")  # type: ignore[return-value]

    def save_training_job(self, value: TrainingJob, *, if_absent: bool = False) -> bool:
        return self._insert("training_jobs", {"job_id": value.job_id, "component_type": value.component.value, "created_at": value.created_at.isoformat(), "payload_json": _dumps(value)}, if_absent=if_absent)

    def save_training_result(self, value: TrainingResult, *, if_absent: bool = False) -> bool:
        return self._insert("training_results", {"job_id": value.job_id, "completed_at": value.completed_at.isoformat(), "succeeded": int(value.succeeded), "payload_json": _dumps(value)}, if_absent=if_absent)

    def count(self, table: str, *, where: str = "", parameters: tuple[object, ...] = ()) -> int:
        if table not in _TABLE_PRIMARY_KEYS:
            raise ValueError(f"Unknown Evolution table {table!r}.")
        query = f"SELECT COUNT(*) FROM {table}" + (f" WHERE {where}" if where else "")
        with self._session() as connection:
            return int(connection.execute(query, parameters).fetchone()[0])
