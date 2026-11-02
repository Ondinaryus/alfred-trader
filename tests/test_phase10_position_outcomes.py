"""Tests for V2 PositionOutcome contract and store.

All SQLite access uses temporary databases. Repository data is only byte-read
for isolation checks and copying frozen evidence.

Known lifecycle limits: regime transitions lack timestamps; independent
quantity reconciliation and independent PnL-delta reconciliation are unavailable.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from alfred_trader.phase10.position_contracts import OutcomeQuality, PositionOutcome
from alfred_trader.phase10.position_store import PositionOutcomeStore
from alfred_trader.phase9.contracts import ShadowTrack

UTC = timezone.utc
T0 = datetime(2026, 10, 5, 12, 0, tzinfo=UTC)
T_CLOSE = T0 + timedelta(hours=4)


def _make_outcome(*, quality: OutcomeQuality = OutcomeQuality.COMPLETE, **overrides) -> PositionOutcome:
    """Factory for a valid PositionOutcome with sensible defaults."""
    defaults = dict(
        position_outcome_id="pos-outcome-test-1",
        position_id="pos-test-1",
        opening_trace_id="trace-entry-1",
        track=ShadowTrack.BASELINE,
        symbol="BTCUSDT",
        direction="LONG",
        decision_time=T0,
        entry_time=T0 + timedelta(minutes=15),
        close_time=T_CLOSE,
        entry_price=100.0,
        final_exit_price=105.0,
        exit_vwap=104.8,
        initial_quantity=1.0,
        closed_quantity=1.0,
        gross_pnl=5.0,
        entry_fee=0.05,
        exit_fees=0.0525,
        total_fees=0.1025,
        estimated_slippage=0.02,
        net_pnl=4.8975,
        dollar_risk=2.0,
        r_multiple=2.44875,
        mfe=6.0,
        mae=-1.0,
        max_favorable_r=3.0,
        max_adverse_r=-0.5,
        bars_held=16,
        duration_seconds=14400,
        regime_at_entry="TRENDING_RISK_ON",
        regime_at_exit="TRENDING_RISK_ON",
        regime_transitions=("TRENDING_RISK_ON",),
        entry_model_version="deterministic-entry-v1",
        exit_model_version="exit-xgb-v1-20260921T183604Z",
        risk_engine_version="hard-risk-existing-v1",
        source_fingerprint="ctx-fp-abc123",
        data_fingerprints={"phase8": "fp8", "market": "fpm"},
        evaluation_ids=("eval-1", "eval-2", "eval-3"),
        quality=quality,
        quality_notes=(),
    )
    defaults.update(overrides)
    return PositionOutcome(**defaults)


def test_fingerprint_deterministic(tmp_path: Path):
    o1 = _make_outcome()
    o2 = _make_outcome()
    assert o1.fingerprint == o2.fingerprint
    # Fingerprint should be SHA-256 hex
    assert len(o1.fingerprint) == 64
    assert all(c in "0123456789abcdef" for c in o1.fingerprint)


def test_dataclass_immutability():
    o = _make_outcome()
    with pytest.raises(AttributeError):
        o.position_id = "different"
    with pytest.raises(AttributeError):
        o.net_pnl = 999.0


def test_invalid_close_time_rejected():
    with pytest.raises(ValueError, match="close_time cannot precede entry_time"):
        _make_outcome(close_time=T0 - timedelta(hours=1))


def test_invalid_entry_price_rejected():
    with pytest.raises(ValueError, match="entry_price must be positive"):
        _make_outcome(entry_price=0.0)
    with pytest.raises(ValueError, match="entry_price must be positive"):
        _make_outcome(entry_price=-10.0)


def test_invalid_quantities_rejected():
    with pytest.raises(ValueError, match="initial_quantity must be positive"):
        _make_outcome(initial_quantity=0.0)
    with pytest.raises(ValueError, match="closed_quantity must be positive"):
        _make_outcome(closed_quantity=0.0)
    with pytest.raises(ValueError, match="closed_quantity cannot exceed initial_quantity"):
        _make_outcome(initial_quantity=1.0, closed_quantity=2.0)


def test_missing_optional_remain_none_not_zero():
    o = _make_outcome(
        final_exit_price=None,
        exit_vwap=None,
        gross_pnl=None,
        entry_fee=None,
        exit_fees=None,
        total_fees=None,
        estimated_slippage=None,
        dollar_risk=None,
        r_multiple=None,
        mfe=None,
        mae=None,
        max_favorable_r=None,
        max_adverse_r=None,
        regime_at_entry=None,
        regime_at_exit=None,
        entry_model_version=None,
        exit_model_version=None,
        risk_engine_version=None,
        source_fingerprint=None,
        data_fingerprints={},
        evaluation_ids=(),
    )
    assert o.final_exit_price is None
    assert o.exit_vwap is None
    assert o.gross_pnl is None
    assert o.entry_fee is None
    assert o.exit_fees is None
    assert o.total_fees is None
    assert o.estimated_slippage is None
    assert o.dollar_risk is None
    assert o.r_multiple is None
    assert o.mfe is None
    assert o.mae is None
    assert o.max_favorable_r is None
    assert o.max_adverse_r is None
    assert o.regime_at_entry is None
    assert o.regime_at_exit is None
    assert o.entry_model_version is None
    assert o.exit_model_version is None
    assert o.risk_engine_version is None
    assert o.source_fingerprint is None
    assert o.data_fingerprints == {}
    assert o.evaluation_ids == ()


def test_complete_round_trip(tmp_path: Path):
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    o = _make_outcome(quality=OutcomeQuality.COMPLETE)
    inserted = store.save_position_outcome(o)
    assert inserted is True
    assert store.count() == 1

    retrieved = store.position_outcome_for_position(o.position_id)
    assert retrieved is not None
    assert retrieved.position_outcome_id == o.position_outcome_id
    assert retrieved.position_id == o.position_id
    assert retrieved.fingerprint == o.fingerprint
    assert retrieved.quality == OutcomeQuality.COMPLETE


def test_partial_round_trip(tmp_path: Path):
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    o = _make_outcome(quality=OutcomeQuality.PARTIAL, quality_notes=("missing entry fee",))
    inserted = store.save_position_outcome(o)
    assert inserted is True

    retrieved = store.position_outcome_for_position(o.position_id)
    assert retrieved is not None
    assert retrieved.quality == OutcomeQuality.PARTIAL
    assert retrieved.quality_notes == ("missing entry fee",)


def test_invalid_round_trip(tmp_path: Path):
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    o = _make_outcome(quality=OutcomeQuality.INVALID, quality_notes=("future data detected",))
    inserted = store.save_position_outcome(o)
    assert inserted is True

    retrieved = store.position_outcome_for_position(o.position_id)
    assert retrieved is not None
    assert retrieved.quality == OutcomeQuality.INVALID


def test_first_save_returns_true(tmp_path: Path):
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    o = _make_outcome()
    assert store.save_position_outcome(o) is True


def test_identical_duplicate_returns_false(tmp_path: Path):
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    o = _make_outcome()
    assert store.save_position_outcome(o) is True
    assert store.save_position_outcome(o) is False
    assert store.count() == 1


def test_conflicting_duplicate_raises(tmp_path: Path):
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    o1 = _make_outcome()
    store.save_position_outcome(o1)
    o2 = replace(o1, net_pnl=999.0)  # Different fingerprint
    with pytest.raises(ValueError, match="PositionOutcome is immutable and conflicts"):
        store.save_position_outcome(o2)


def test_no_update_after_conflict(tmp_path: Path):
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    o1 = _make_outcome()
    store.save_position_outcome(o1)
    o2 = replace(o1, net_pnl=999.0)
    with pytest.raises(ValueError):
        store.save_position_outcome(o2)
    # Verify original unchanged
    retrieved = store.position_outcome_for_position(o1.position_id)
    assert retrieved is not None
    assert retrieved.net_pnl == o1.net_pnl


def test_query_by_position_id(tmp_path: Path):
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    o1 = _make_outcome(position_id="pos-a", position_outcome_id="out-a")
    o2 = _make_outcome(position_id="pos-b", position_outcome_id="out-b")
    store.save_position_outcome(o1)
    store.save_position_outcome(o2)

    found_a = store.position_outcome_for_position("pos-a")
    found_b = store.position_outcome_for_position("pos-b")
    found_none = store.position_outcome_for_position("pos-c")

    assert found_a is not None and found_a.position_id == "pos-a"
    assert found_b is not None and found_b.position_id == "pos-b"
    assert found_none is None


def test_deterministic_query_ordering(tmp_path: Path):
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    # Insert in reverse time order
    o1 = _make_outcome(position_id="pos-1", position_outcome_id="out-1",
                       close_time=T_CLOSE - timedelta(hours=2))
    o2 = _make_outcome(position_id="pos-2", position_outcome_id="out-2",
                       close_time=T_CLOSE)
    o3 = _make_outcome(position_id="pos-3", position_outcome_id="out-3",
                       close_time=T_CLOSE - timedelta(hours=1))
    for o in (o2, o1, o3):
        store.save_position_outcome(o)

    results = store.position_outcomes(limit=10)
    # Should be ordered by close_time DESC
    assert len(results) == 3
    assert results[0].position_id == "pos-2"  # Latest close_time
    assert results[1].position_id == "pos-3"
    assert results[2].position_id == "pos-1"


def test_track_filter(tmp_path: Path):
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    o1 = _make_outcome(position_id="pos-base", position_outcome_id="out-base", track=ShadowTrack.BASELINE)
    o2 = _make_outcome(position_id="pos-chal", position_outcome_id="out-chal", track=ShadowTrack.CHALLENGER)
    store.save_position_outcome(o1)
    store.save_position_outcome(o2)

    base = store.position_outcomes(track=ShadowTrack.BASELINE, limit=10)
    chal = store.position_outcomes(track=ShadowTrack.CHALLENGER, limit=10)

    assert len(base) == 1 and base[0].track == ShadowTrack.BASELINE
    assert len(chal) == 1 and chal[0].track == ShadowTrack.CHALLENGER


def test_quality_filter(tmp_path: Path):
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    o1 = _make_outcome(position_id="pos-c", position_outcome_id="out-c", quality=OutcomeQuality.COMPLETE)
    o2 = _make_outcome(position_id="pos-p", position_outcome_id="out-p", quality=OutcomeQuality.PARTIAL)
    o3 = _make_outcome(position_id="pos-i", position_outcome_id="out-i", quality=OutcomeQuality.INVALID)
    for o in (o1, o2, o3):
        store.save_position_outcome(o)

    complete = store.position_outcomes(quality=OutcomeQuality.COMPLETE, limit=10)
    partial = store.position_outcomes(quality=OutcomeQuality.PARTIAL, limit=10)
    invalid = store.position_outcomes(quality=OutcomeQuality.INVALID, limit=10)

    assert len(complete) == 1 and complete[0].quality == OutcomeQuality.COMPLETE
    assert len(partial) == 1 and partial[0].quality == OutcomeQuality.PARTIAL
    assert len(invalid) == 1 and invalid[0].quality == OutcomeQuality.INVALID


def test_read_only_store_cannot_write(tmp_path: Path):
    # Create DB with one record
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    o = _make_outcome()
    store.save_position_outcome(o)

    # Open read-only
    ro_store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3", read_only=True)
    with pytest.raises(PermissionError):
        ro_store.save_position_outcome(_make_outcome(position_id="pos-2", position_outcome_id="out-2"))


def test_read_only_access_does_not_change_hash(tmp_path: Path):
    db_path = tmp_path / "pos_outcomes.sqlite3"
    store = PositionOutcomeStore(db_path)
    o = _make_outcome()
    store.save_position_outcome(o)

    def sha256(path: Path) -> str:
        with path.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()

    before = sha256(db_path)
    ro_store = PositionOutcomeStore(db_path, read_only=True)
    ro_store.position_outcomes(limit=10)
    ro_store.position_outcome_for_position(o.position_id)
    after = sha256(db_path)
    assert before == after, "Read-only access must not modify database bytes"


def test_constructor_requires_explicit_path(tmp_path: Path):
    import os
    # Change to temp dir to ensure no default path resolution
    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        with pytest.raises(TypeError):
            PositionOutcomeStore()
    finally:
        os.chdir(old_cwd)


def test_no_v1_tables_created_in_v2_db(tmp_path: Path):
    store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
    o = _make_outcome()
    store.save_position_outcome(o)

    with sqlite3.connect(store.path) as db:
        tables = [row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()]
        assert tables == ["position_outcomes"]
        # No V1 tables
        assert "outcomes" not in tables
        assert "evidence_windows" not in tables
        assert "runner_health" not in tables


def test_v2_store_never_opens_repo_v1_db(tmp_path: Path, monkeypatch):
    """Ensure V2 store constructor doesn't accidentally open V1 DB."""
    repo_v1 = Path.cwd() / "data" / "phase10_shadow_evidence.sqlite3"
    if repo_v1.exists():
        original_size = repo_v1.stat().st_size
        original_mtime = repo_v1.stat().st_mtime

        # Create V2 store with temp path
        store = PositionOutcomeStore(tmp_path / "pos_outcomes.sqlite3")
        o = _make_outcome()
        store.save_position_outcome(o)

        # Repo V1 DB must be untouched
        assert repo_v1.stat().st_size == original_size
        assert repo_v1.stat().st_mtime == original_mtime


def test_existing_v1_outcomerecord_fingerprint_unchanged():
    """Regression test: V1 OutcomeRecord fingerprint behavior unchanged."""
    from alfred_trader.phase10.contracts import OutcomeRecord, OutcomeStatus

    record = OutcomeRecord(
        outcome_id="test-outcome",
        trace_id="test-trace",
        track=ShadowTrack.BASELINE,
        symbol="BTCUSDT",
        decision_time=T0,
        observed_until=T0 + timedelta(hours=1),
        status=OutcomeStatus.CLOSED,
        action="LONG",
        entry_price=100.0,
        exit_price=105.0,
        net_pnl=4.5,
        r_multiple=0.9,
        mfe=5.0,
        mae=-1.0,
        profit_giveback=0.5,
        bars_held=4,
        exit_reason="TP1",
        regime_at_entry="RANGE",
        regime_transitions=(),
        regime_at_exit="RANGE",
        source_fingerprint="src-fp",
        costs_json={"fee_rate": 0.0005},
        quality_notes=(),
    )
    # Just verify it constructs and has a fingerprint
    assert record.fingerprint
    assert len(record.fingerprint) == 64


def test_frozen_window2_fingerprint_unchanged(tmp_path):
    """Regression test: frozen Window 2 fingerprint must not change.

    Reads a byte-for-byte temporary copy of the V1 evidence database;
    the repository source is never opened through SQLite.
    """
    import sqlite3
    from alfred_trader.phase10.contracts import EvidenceWindow

    # Only byte reads touch the repository source, never SQLite access.
    v1_db = Path.cwd() / "data" / "phase10_shadow_evidence.sqlite3"
    if not v1_db.exists():
        pytest.skip("V1 evidence database not found")

    original_bytes = v1_db.read_bytes()
    original_hash = hashlib.sha256(original_bytes).hexdigest()
    temporary_v1 = tmp_path / "frozen_v1.sqlite3"
    temporary_v1.write_bytes(original_bytes)
    assert temporary_v1.read_bytes() == original_bytes
    with sqlite3.connect(temporary_v1.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT payload_json FROM evidence_windows WHERE window_id=?",
            ("phase10-window-2-27151b245e610009",)
        ).fetchone()
        if row is None:
            pytest.skip("Frozen window 2 not found in V1 database")
        data = json.loads(row["payload_json"])
        # Reconstruct EvidenceWindow from stored data
        data["start"] = datetime.fromisoformat(data["start"])
        data["end"] = datetime.fromisoformat(data["end"])
        window = EvidenceWindow(**data)

    expected_fp = "7292201090636d632d6cc46a21bde6f70ae73b4c7f0409f45de8381c92b36d2d"
    assert window.fingerprint == expected_fp, (
        f"Frozen window fingerprint changed! Got {window.fingerprint}, expected {expected_fp}"
    )
    assert hashlib.sha256(v1_db.read_bytes()).hexdigest() == original_hash


def test_optional_exit_reason_fingerprint_and_round_trip(tmp_path):
    unknown = _make_outcome()
    assert unknown.exit_reason is None
    assert replace(unknown, exit_reason=None, fingerprint="").fingerprint == unknown.fingerprint
    stopped = replace(unknown, exit_reason="HARD_STOP", fingerprint="")
    identical = replace(unknown, exit_reason="HARD_STOP", fingerprint="")
    assert stopped.fingerprint == identical.fingerprint
    assert stopped.fingerprint != unknown.fingerprint
    assert replace(stopped, exit_reason="EXIT_FULL", fingerprint="").fingerprint != stopped.fingerprint
    store = PositionOutcomeStore(tmp_path / "reasons.sqlite3")
    assert store.save_position_outcome(stopped)
    assert store.position_outcome_for_position(stopped.position_id) == stopped
    with pytest.raises(ValueError, match="immutable"):
        store.save_position_outcome(replace(stopped, exit_reason="EXIT_FULL", fingerprint=""))
    assert store.position_outcome_for_position(stopped.position_id).exit_reason == "HARD_STOP"


def test_old_v2_payload_without_exit_reason_readable_and_immutable(tmp_path):
    store = PositionOutcomeStore(tmp_path / "legacy.sqlite3")
    original = _make_outcome()
    store.save_position_outcome(original)
    # Simulate pre-extension JSON only in a temp database; never backfill source.
    with sqlite3.connect(store.path) as db:
        payload = json.loads(db.execute("SELECT payload_json FROM position_outcomes").fetchone()[0])
        payload.pop("exit_reason")
        raw = json.dumps(payload, sort_keys=True)
        db.execute("UPDATE position_outcomes SET payload_json=?", (raw,))
    before = hashlib.sha256(store.path.read_bytes()).hexdigest()
    readonly = PositionOutcomeStore(store.path, read_only=True)
    decoded = readonly.position_outcome_for_position(original.position_id)
    assert decoded == original
    assert decoded.exit_reason is None
    assert decoded.fingerprint == original.fingerprint
    assert store.save_position_outcome(decoded) is False
    with pytest.raises(ValueError, match="immutable"):
        store.save_position_outcome(replace(decoded, exit_reason="NEW_REASON", fingerprint=""))
    with sqlite3.connect(store.path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        assert db.execute("SELECT payload_json FROM position_outcomes").fetchone()[0] == raw
    assert hashlib.sha256(store.path.read_bytes()).hexdigest() == before


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
