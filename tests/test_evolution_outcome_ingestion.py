"""COMPLETE ingestion uses temporary sources and Evolution stores exclusively."""

from dataclasses import replace
from datetime import timedelta
import hashlib
import json
import sqlite3

import pytest

from alfred_trader.evolution.memory import EvolutionMemory
from alfred_trader.evolution.outcome_contracts import (
    FrozenResearchCohort, OutcomeEligibilityPolicy, OutcomeReceipt, ADAPTER_VERSION,
)
from alfred_trader.evolution.outcome_memory import OutcomeResearchMemory
from alfred_trader.evolution.phase10 import CompleteOutcomeAdapter
from alfred_trader.evolution.readiness import outcome_readiness
from alfred_trader.phase10.position_contracts import OutcomeQuality, ShadowTrack
from alfred_trader.phase10.position_store import PositionOutcomeStore
from test_phase10_position_outcomes import _make_outcome, T0


@pytest.fixture
def stores(tmp_path):
    source = PositionOutcomeStore(tmp_path / "v2.db")
    memory = EvolutionMemory(tmp_path / "evolution.db")
    adapter = CompleteOutcomeAdapter(source.path, memory)
    policy = OutcomeEligibilityPolicy("complete-research", "v1", T0)
    return source, memory, adapter, policy


def add(source, identity="new", **kwargs):
    row = _make_outcome(position_id=identity, position_outcome_id=identity, **kwargs)
    source.save_position_outcome(row)
    return row


def activate(stores):
    _, _, adapter, policy = stores
    assert adapter.activate(policy, observed_at=T0)


def test_complete_receipt_restart_and_source_read_only(stores):
    source, memory, adapter, policy = stores
    activate(stores)
    row = add(source)
    before = hashlib.sha256(source.path.read_bytes()).hexdigest()
    result = adapter.ingest(observed_at=T0 + timedelta(days=1))
    assert result.admitted == 1 and not result.rejected
    receipt, = adapter.research.receipts(adapter.source_id)
    assert receipt.source_fingerprint == row.fingerprint
    assert receipt.policy_version == policy.version and receipt.adapter_version == ADAPTER_VERSION
    restarted = CompleteOutcomeAdapter(source.path, EvolutionMemory(memory.db_path))
    assert not restarted.activate(policy, observed_at=T0)
    assert restarted.ingest(observed_at=T0 + timedelta(days=2)).duplicates == 1
    assert restarted.research.receipts(adapter.source_id) == (receipt,)
    assert hashlib.sha256(source.path.read_bytes()).hexdigest() == before
    with pytest.raises(PermissionError):
        adapter.source.save_position_outcome(row)
    for table in ("training_jobs", "candidate_artifacts", "shadow_comparisons", "promotion_decisions", "evolution_cycles"):
        assert memory.count(table) == 0


@pytest.mark.parametrize("quality", [OutcomeQuality.PARTIAL, OutcomeQuality.INVALID])
def test_non_complete_rejected_and_never_upgraded(stores, quality):
    source, _, adapter, _ = stores
    activate(stores)
    add(source, quality=quality)
    assert adapter.ingest(observed_at=T0 + timedelta(days=1)).rejected == (("new", "NOT_COMPLETE"),)
    assert not adapter.research.receipts(adapter.source_id)
    assert adapter.ingest(observed_at=T0 + timedelta(days=2)).excluded == 1


def test_activation_excludes_all_existing_even_future_closures(stores):
    source, _, adapter, policy = stores
    add(source, "complete")
    add(source, "partial", quality=OutcomeQuality.PARTIAL)
    activate(stores)
    add(source, "later")
    result = adapter.ingest(observed_at=T0 + timedelta(days=1))
    assert (result.admitted, result.excluded) == (1, 2)
    with pytest.raises(ValueError, match="immutable"):
        adapter.activate(replace(policy, version="v2"), observed_at=T0)


def test_late_arrival_at_watermark_is_not_backfilled(stores):
    source, _, adapter, _ = stores
    activate(stores)
    add(source, close_time=T0, entry_time=T0, decision_time=T0)
    assert adapter.ingest(observed_at=T0 + timedelta(days=1)).excluded == 1
    assert not adapter.research.receipts(adapter.source_id)


@pytest.mark.parametrize("field,value", [("source_fingerprint", None), ("entry_model_version", "UNKNOWN"),
    ("exit_model_version", None), ("risk_engine_version", None), ("data_fingerprints", {}),
    ("evaluation_ids", ()), ("opening_trace_id", None)])
def test_missing_provenance_rejected(stores, field, value):
    source, _, adapter, _ = stores
    activate(stores)
    add(source, **{field: value})
    assert adapter.ingest(observed_at=T0 + timedelta(days=1)).rejected == (("new", "MISSING_PROVENANCE"),)
    assert not adapter.research.receipts(adapter.source_id)


def test_unactivated_missing_future_and_timezone_fail_closed(stores, tmp_path):
    source, memory, adapter, policy = stores
    with pytest.raises(ValueError, match="NOT_READY"):
        adapter.ingest(observed_at=T0)
    with pytest.raises(ValueError):
        adapter.activate(policy, observed_at=T0 + timedelta(seconds=1))
    with pytest.raises(ValueError):
        replace(policy, activation_watermark=T0.replace(tzinfo=None))
    with pytest.raises(FileNotFoundError):
        CompleteOutcomeAdapter(tmp_path / "absent.db", memory)
    assert not (tmp_path / "absent.db").exists()
    with pytest.raises(ValueError, match="separate"):
        CompleteOutcomeAdapter(memory.db_path, memory)
    activate(stores)
    add(source)
    assert adapter.ingest(observed_at=T0).rejected == (("new", "FUTURE_CLOSURE"),)
    assert adapter.ingest(observed_at=T0 + timedelta(days=1)).admitted == 1


@pytest.mark.parametrize("excluded", [False, True])
def test_fingerprint_conflict_atomic_rollback(stores, excluded):
    source, _, adapter, _ = stores
    if excluded:
        add(source)
    activate(stores)
    if not excluded:
        add(source)
        adapter.ingest(observed_at=T0 + timedelta(days=1))
    add(source, "zz-new")
    with sqlite3.connect(source.path) as db:
        data = json.loads(db.execute("SELECT payload_json FROM position_outcomes WHERE position_id='new'").fetchone()[0])
        data["fingerprint"] = "different"
        db.execute("UPDATE position_outcomes SET fingerprint=?,payload_json=? WHERE position_id='new'",
                   ("different", json.dumps(data)))
    before = adapter.research.receipts(adapter.source_id)
    with pytest.raises(ValueError, match="conflict"):
        adapter.ingest(observed_at=T0 + timedelta(days=2))
    assert adapter.research.receipts(adapter.source_id) == before


def test_same_fingerprint_tampered_payload_fails_closed(stores):
    source, _, adapter, _ = stores
    activate(stores)
    add(source)
    adapter.ingest(observed_at=T0 + timedelta(days=1))
    with sqlite3.connect(source.path) as db:
        data = json.loads(db.execute("SELECT payload_json FROM position_outcomes").fetchone()[0])
        data["net_pnl"] = 999
        db.execute("UPDATE position_outcomes SET payload_json=?", (json.dumps(data),))
    with pytest.raises(ValueError, match="payload conflict"):
        adapter.ingest(observed_at=T0 + timedelta(days=2))


def test_index_fingerprint_tampering_rejected(stores):
    source, _, adapter, _ = stores
    activate(stores)
    add(source)
    with sqlite3.connect(source.path) as db:
        db.execute("UPDATE position_outcomes SET fingerprint='tampered'")
    with pytest.raises(ValueError, match="conflict"):
        adapter.ingest(observed_at=T0 + timedelta(days=1))
    assert not adapter.research.receipts(adapter.source_id)


def test_new_noncanonical_complete_is_rejected(stores):
    source, _, adapter, _ = stores
    activate(stores)
    add(source, fingerprint="noncanonical")
    assert adapter.ingest(observed_at=T0 + timedelta(days=1)).rejected == (("new", "FINGERPRINT_MISMATCH"),)
    assert not adapter.research.receipts(adapter.source_id)


def test_cohort_freeze_scope_cutoff_membership_and_immutability(stores):
    source, _, adapter, policy = stores
    activate(stores)
    row = add(source)
    challenger = add(source, "challenger", track=ShadowTrack.CHALLENGER)
    other_model = add(source, "other-model", entry_model_version="entry-v2")
    adapter.ingest(observed_at=T0 + timedelta(days=1))
    receipt = next(r for r in adapter.research.receipts(adapter.source_id) if r.source_outcome_id == row.position_outcome_id)
    cohort = FrozenResearchCohort("cohort-1", adapter.source_id, policy.policy_id, policy.version,
        T0 + timedelta(days=1), "BASELINE", receipt.model_versions,
        ((row.position_outcome_id, row.fingerprint),), ((row.position_outcome_id, "RESEARCH"),))
    assert adapter.research.freeze(cohort)
    assert not adapter.research.freeze(cohort)
    assert adapter.research.cohort(cohort.cohort_id) == cohort
    with pytest.raises(ValueError, match="immutable"):
        adapter.research.freeze(replace(cohort, cutoff=T0 + timedelta(days=2), fingerprint=""))
    for wrong in (challenger, other_model):
        with pytest.raises(ValueError, match="scope"):
            adapter.research.freeze(replace(cohort, cohort_id=wrong.position_id,
                members=((wrong.position_outcome_id, wrong.fingerprint),),
                split_roles=((wrong.position_outcome_id, "RESEARCH"),), fingerprint=""))
    with pytest.raises(ValueError, match="cutoff"):
        adapter.research.freeze(replace(cohort, cutoff=T0 + timedelta(hours=5), fingerprint=""))
    with pytest.raises(ValueError, match="receipts"):
        adapter.research.freeze(replace(cohort, members=(("absent", "fp"),),
            split_roles=(("absent", "RESEARCH"),), fingerprint=""))
    with pytest.raises(ValueError, match="fingerprint"):
        replace(cohort, fingerprint="wrong")
    with pytest.raises(ValueError, match="split role"):
        replace(cohort, split_roles=(), fingerprint="")


def test_readiness_starting_floors_missing_evidence_and_isolation():
    policy = OutcomeEligibilityPolicy("policy", "v1", T0)
    versions = ("entry", "exit", "risk")
    rows = tuple(OutcomeReceipt("source", str(i), "fp", "BASELINE", "BTCUSDT", versions,
        T0 + timedelta(days=1 + i * 30 / 99), T0 + timedelta(days=32), ADAPTER_VERSION,
        policy.policy_id, policy.version) for i in range(100))
    kwargs = dict(cutoff=T0 + timedelta(days=32), track="BASELINE", model_versions=versions)
    assert outcome_readiness(policy, rows, **kwargs).status == "READY"
    assert outcome_readiness(policy, rows[:-1], **kwargs).status == "NOT_READY"
    assert outcome_readiness(policy, rows, bucket_count=29, **kwargs).status == "NOT_READY"
    assert outcome_readiness(policy, rows, bucket_count=30, **kwargs).bucket_ready
    assert not outcome_readiness(policy, rows, **kwargs).bucket_ready
    assert outcome_readiness(None, rows, **kwargs).status == "NOT_READY"
    assert outcome_readiness(policy, None, **kwargs).status == "NOT_READY"
    assert outcome_readiness(policy, rows + rows, **kwargs).status == "NOT_READY"
    assert outcome_readiness(policy, rows, **{**kwargs, "track": "CHALLENGER"}).eligible_count == 0
    assert outcome_readiness(policy, rows, **{**kwargs, "model_versions": ("v2", "exit", "risk")}).eligible_count == 0
    assert outcome_readiness(policy, rows, **{**kwargs, "cutoff": T0 + timedelta(days=31)}).status == "NOT_READY"
    short_span = tuple(replace(row, close_time=T0 + timedelta(days=1)) for row in rows)
    assert outcome_readiness(policy, short_span, **kwargs).status == "NOT_READY"


def test_additive_schema_reopen_preserves_existing_tables(stores):
    _, memory, _, _ = stores
    with sqlite3.connect(memory.db_path) as db:
        before = db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    EvolutionMemory(memory.db_path)
    with sqlite3.connect(memory.db_path) as db:
        assert db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall() == before
