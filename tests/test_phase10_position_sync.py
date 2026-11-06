"""Lifecycle and persisted fill/cost evidence through temporary SQLite stores."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sqlite3

import pytest

from alfred_trader.domain import Action
from alfred_trader.backtest.costs import apply_execution_costs
from alfred_trader.backtest.models import CostAssumptions
from alfred_trader.phase9.contracts import DecisionTrace, ShadowPosition, ShadowTrack
from alfred_trader.phase9.store import ShadowStore
from alfred_trader.phase10.position_store import PositionOutcomeStore
from alfred_trader.phase10.position_sync import PositionOutcomeSynchronizer
from alfred_trader.phase10.position_contracts import OutcomeQuality
from alfred_trader.position import PositionAction, PositionDecision, PositionState, apply_position_decision


ENTRY = datetime(2026, 10, 5, 12, tzinfo=timezone.utc)
CLOSE = ENTRY + timedelta(hours=1)


@pytest.fixture
def stores(tmp_path):
    source_path = tmp_path / "phase9.sqlite3"
    outcome_path = tmp_path / "outcomes.sqlite3"
    source = ShadowStore(source_path)
    outcomes = PositionOutcomeStore(outcome_path)
    return source, outcomes, source_path, outcome_path


def _position(*, closed: bool = True, remaining: float = 0.0,
              close_time: datetime | None = CLOSE,
              opening_trace_id: str = "opening-trace") -> ShadowPosition:
    state = PositionState(
        trade_id="position-1", symbol="BTCUSDT", direction=Action.LONG,
        entry_time=ENTRY, entry_price=100.0, current_price=110.0,
        initial_stop=95.0, current_stop=95.0, targets=(110.0,),
        initial_confidence=0.7, current_confidence=0.7,
        position_size=2.0, remaining_position_size=remaining,
        approved_leverage=1, unrealized_pnl=0.0, realized_pnl=20.0 if closed else 0.0,
        current_r=2.0, mfe=25.0, mae=-5.0, bars_in_trade=1,
        original_reasons=("test",), current_reasons=("test",),
        last_position_action=PositionAction.EXIT_FULL if closed else PositionAction.HOLD,
        last_evaluation_time=CLOSE,
    )
    return ShadowPosition(
        position_id="position-1", track=ShadowTrack.BASELINE, state=state,
        entry_context_fingerprint="context-1", regime_at_entry="TREND",
        opening_trace_id=opening_trace_id, dollar_risk=10.0,
        entry_fee=0.1, exit_fees=0.2, estimated_slippage=0.3,
        close_time=close_time if closed else None,
    )


def _trace(*, symbol: str = "BTCUSDT",
           track: ShadowTrack = ShadowTrack.BASELINE) -> DecisionTrace:
    return DecisionTrace(
        trace_id="opening-trace", timestamp=ENTRY, symbol=symbol, track=track,
        context_fingerprint="context-1", raw_model_decision={},
        contextual_decision="ALLOW", contextual_evidence=(), regime="TREND",
        conflicts=(), unavailable_inputs=(), risk_decision={},
        final_shadow_action="LONG", reasons=("test",),
        model_versions={"entry": "entry-test-v1"},
        data_fingerprints={"candles": "candles-1"}, position_id="position-1",
    )


def _sync(stores, position: ShadowPosition, *, trace: DecisionTrace | None = None,
          as_of: datetime | None = None):
    source, outcomes, _, _ = stores
    source.save_position(position)
    if trace is not None:
        source.save_trace(trace)
    result = PositionOutcomeSynchronizer(
        ShadowStore(source.path, read_only=True), outcomes
    ).sync_closed_positions(as_of=as_of)
    return result, outcomes


def test_open_position_has_no_outcome(stores):
    result, outcomes = _sync(stores, _position(closed=False, remaining=2.0), trace=_trace())
    assert result.skipped_open == 1
    assert result.created == 0
    assert outcomes.count() == 0


def test_partial_exit_still_open_has_no_outcome(stores):
    position = _position(closed=False, remaining=1.0)
    position = replace(position, state=replace(position.state, realized_pnl=10.0,
                                               last_position_action=PositionAction.TAKE_PARTIAL_PROFIT))
    result, outcomes = _sync(stores, position, trace=_trace())
    assert result.skipped_open == 1
    assert result.created == 0
    assert outcomes.count() == 0


def test_closed_position_creates_exactly_one_outcome(stores):
    result, outcomes = _sync(stores, _position(), trace=_trace())
    assert result.created == 1
    assert outcomes.count() == 1
    outcome = outcomes.position_outcome_for_position("position-1")
    assert outcome is not None
    assert outcome.position_id == "position-1"


def test_duplicate_sync_does_not_duplicate(stores):
    _sync(stores, _position(), trace=_trace())
    source, outcomes, _, _ = stores
    result = PositionOutcomeSynchronizer(source, outcomes).sync_closed_positions()
    assert result.already_present == 1
    assert result.created == 0
    assert outcomes.count() == 1


def test_restart_does_not_duplicate(stores):
    _sync(stores, _position(), trace=_trace())
    _, _, source_path, outcome_path = stores
    reopened = PositionOutcomeStore(outcome_path)
    result = PositionOutcomeSynchronizer(
        ShadowStore(source_path, read_only=True), reopened
    ).sync_closed_positions()
    assert result.already_present == 1
    assert result.created == 0
    assert reopened.count() == 1


def test_missing_opening_trace_is_invalid(stores):
    result, outcomes = _sync(stores, _position())
    assert result.invalid == 1
    assert "opening_trace_not_found" in result.errors
    assert outcomes.count() == 0


def test_opening_trace_symbol_mismatch_is_invalid(stores):
    result, outcomes = _sync(stores, _position(), trace=_trace(symbol="ETHUSDT"))
    assert result.invalid == 1
    assert "opening_trace_symbol_mismatch" in result.errors
    assert outcomes.count() == 0


def test_opening_trace_track_mismatch_is_invalid(stores):
    result, outcomes = _sync(stores, _position(), trace=_trace(track=ShadowTrack.CHALLENGER))
    assert result.invalid == 1
    assert "opening_trace_track_mismatch" in result.errors
    assert outcomes.count() == 0


def test_close_before_entry_is_invalid(stores):
    result, outcomes = _sync(stores, _position(close_time=ENTRY - timedelta(seconds=1)), trace=_trace())
    assert result.invalid == 1
    assert "close_before_entry" in result.errors
    assert outcomes.count() == 0


def test_as_of_excludes_later_close(stores):
    result, outcomes = _sync(stores, _position(), trace=_trace(), as_of=ENTRY)
    assert result.created == 0
    assert result.scanned_closed == 0
    assert outcomes.count() == 0


# Pack 2 fixtures intentionally omit quantities and realized deltas from evaluation
# payloads: runner._manage does not persist them, even though its in-memory
# PositionApplication contains them. Do not make a richer fictional Phase 9 schema.
def _fill_lifecycle(stores, prices=(110.0,), *, versioned=False, direction=Action.LONG):
    costs = CostAssumptions()
    entry = apply_execution_costs(100.0, direction=direction, is_entry=True, assumptions=costs)
    position = _position(closed=False, remaining=2.0)
    entry_fee = entry.execution_price * 2.0 * costs.taker_fee_rate
    position = replace(position,
        state=replace(position.state, entry_price=entry.execution_price,
                      direction=direction, initial_stop=95.0 if direction is Action.LONG else 105.0,
                      current_stop=95.0 if direction is Action.LONG else 105.0,
                      realized_pnl=-entry_fee, last_evaluation_time=ENTRY),
        entry_fee=entry_fee, exit_fees=0.0,
        estimated_slippage=entry.slippage_cost_per_unit * 2.0)
    records = []
    gross = 0.0
    for index, price in enumerate(prices):
        at = ENTRY + (CLOSE - ENTRY) * ((index + 1) / len(prices))
        final = index == len(prices) - 1
        action = (PositionAction.EXIT_FULL if versioned else PositionAction.EMERGENCY_EXIT) if final else PositionAction.TAKE_PARTIAL_PROFIT
        decision = PositionDecision(action, 1.0, 1.0 if final else 0.5, None,
                                    ("KILL_SWITCH" if final else "PARTIAL",),
                                    ("Offline fill fixture",), at, "hard-risk-v1")
        fill = apply_execution_costs(price, direction=direction, is_entry=False, assumptions=costs)
        applied = apply_position_decision(position.state, decision,
            execution_price=fill.execution_price, fee_rate=costs.taker_fee_rate,
            execution_timestamp=at)
        # Field names and units mirror Phase 9 persisted execution records.
        record = dict(evaluation_id=f"fill-{index}", position_id=position.position_id,
            track=position.track.value, evaluated_at=at.isoformat(),
            trace_id=f"exit-trace-{index}", model_version=decision.model_version,
            requested_action=action.value, applied_action=action.value,
            reason_codes=decision.reason_codes, fee=applied.fee,
            estimated_slippage=fill.slippage_cost_per_unit * applied.closed_quantity,
            fill_price=fill.execution_price)
        if versioned:
            from alfred_trader.phase9.contracts import EVIDENCE_FORMAT_VERSION
            record.update(evidence_format_version=EVIDENCE_FORMAT_VERSION,
                          closed_quantity=applied.closed_quantity, realized_pnl_delta=applied.net_pnl,
                          regime="EXIT_TREND", regime_as_of=at.isoformat())
        records.append(record)
        gross += applied.gross_pnl
        position = replace(position, state=applied.state,
            exit_fees=position.exit_fees + applied.fee,
            estimated_slippage=position.estimated_slippage + record["estimated_slippage"],
            last_exit_evaluation=record, close_time=at if final else None,
            close_reason="KILL_SWITCH" if final else None)
    source = stores[0]
    with source.transaction() as db:
        for record in records:
            source.save_evaluation(record, db=db)
    return position, records, gross


def _saved_outcome(stores, position):
    result, outcomes = _sync(stores, position, trace=_trace())
    assert result.created == 1
    outcome = outcomes.position_outcome_for_position(position.position_id)
    assert outcome is not None
    return outcome


@pytest.mark.parametrize("action", ["HOLD", "MOVE_STOP", "PENDING_NEXT_BAR"])
def test_nonfills_do_not_supply_exit_price_or_vwap(stores, action):
    source = stores[0]
    with source.transaction() as db:
        source.save_evaluation(dict(evaluation_id="nonfill", position_id="position-1",
            track="BASELINE", evaluated_at=ENTRY.isoformat(), trace_id="nonfill-trace",
            requested_action="EXIT_FULL" if action == "PENDING_NEXT_BAR" else action,
            applied_action=action, model_version="exit-test-v1", fee=0.0,
            estimated_slippage=0.0, fill_price=None), db=db)
    outcome = _saved_outcome(stores, _position())
    assert outcome.final_exit_price is None
    assert outcome.exit_vwap is None
    assert outcome.quality is OutcomeQuality.PARTIAL


def test_missing_final_fill_is_not_reconstructed_from_pnl(stores):
    position = _position()
    assert position.state.entry_price + position.state.realized_pnl / position.state.position_size == 110.0
    outcome = _saved_outcome(stores, position)
    assert outcome.final_exit_price is None
    assert outcome.exit_vwap is None
    assert "MISSING_FINAL_EXIT_PRICE" in outcome.quality_notes
    assert outcome.quality is OutcomeQuality.PARTIAL


@pytest.mark.parametrize("prices", [(110.0,), (105.0, 110.0), (104.0, 108.0, 112.0)])
def test_actual_evaluations_cannot_prove_quantity_vwap_or_pnl_deltas(stores, prices):
    position, records, _ = _fill_lifecycle(stores, prices)
    persisted = stores[0].evaluations_for_position(position.position_id)
    assert len(persisted) == len(records)
    for record in persisted:
        assert record["fill_price"] > 0
        assert not {"filled_quantity", "closed_quantity", "realized_pnl_delta"}.intersection(record)
    outcome = _saved_outcome(stores, position)
    assert outcome.exit_vwap is None
    assert outcome.quality is OutcomeQuality.PARTIAL
    assert {"MISSING_EXIT_VWAP", "MISSING_QUANTITY_RECONCILIATION",
            "MISSING_PNL_RECONCILIATION"}.issubset(outcome.quality_notes)
    assert outcome.net_pnl == position.state.realized_pnl


@pytest.mark.parametrize("missing_field", ["entry_fee", "exit_fees", "estimated_slippage"])
def test_unknown_costs_stay_none_and_partial(stores, missing_field):
    position, _, _ = _fill_lifecycle(stores)
    position = replace(position, **{missing_field: None})
    outcome = _saved_outcome(stores, position)
    assert getattr(outcome, missing_field) is None
    assert outcome.net_pnl == position.state.realized_pnl
    assert outcome.quality is OutcomeQuality.PARTIAL
    reason = {"entry_fee": "MISSING_ENTRY_FEE", "exit_fees": "MISSING_EXIT_FEES",
              "estimated_slippage": "MISSING_SLIPPAGE"}[missing_field]
    assert reason in outcome.quality_notes
    if missing_field != "estimated_slippage":
        assert outcome.total_fees is None
        assert outcome.gross_pnl is None


def test_cost_accounting_preserves_net_without_double_counting_slippage(stores):
    position, _, gross = _fill_lifecycle(stores, (105.0, 110.0))
    outcome = _saved_outcome(stores, position)
    assert outcome.entry_fee == position.entry_fee
    assert outcome.exit_fees == position.exit_fees
    assert outcome.total_fees == position.entry_fee + position.exit_fees
    assert outcome.estimated_slippage == position.estimated_slippage
    assert outcome.estimated_slippage > 0
    assert outcome.net_pnl == position.state.realized_pnl
    assert outcome.gross_pnl == pytest.approx(gross)
    assert outcome.net_pnl == pytest.approx(gross - outcome.total_fees)
    assert outcome.net_pnl != pytest.approx(gross - outcome.total_fees - outcome.estimated_slippage)
    assert not {"MISSING_ENTRY_FEE", "MISSING_EXIT_FEES", "MISSING_TOTAL_FEES",
                "MISSING_SLIPPAGE"}.intersection(outcome.quality_notes)


def test_missing_final_fill_price_does_not_use_an_earlier_partial(stores):
    position, records, _ = _fill_lifecycle(stores, (105.0, 110.0))
    # Represent an explicit evidence gap in the temp DB, not a guessed final fill.
    import json
    records[-1]["fill_price"] = None
    position = replace(position, last_exit_evaluation=records[-1])
    with stores[0].transaction() as db:
        db.execute("UPDATE position_evaluations SET payload_json=? WHERE evaluation_id=?",
                   (json.dumps(records[-1]), records[-1]["evaluation_id"]))
    outcome = _saved_outcome(stores, position)
    assert outcome.final_exit_price is None
    assert outcome.exit_vwap is None
    assert outcome.quality is OutcomeQuality.PARTIAL


def test_explicit_final_emergency_fill_preserves_price_without_quantity(stores):
    position, records, _ = _fill_lifecycle(stores)
    final = stores[0].evaluations_for_position(position.position_id)[-1]
    assert final == records[-1] | {"reason_codes": list(records[-1]["reason_codes"])}
    assert final["applied_action"] == "EMERGENCY_EXIT"
    assert datetime.fromisoformat(final["evaluated_at"]) == position.close_time
    assert not position.state.is_open
    assert position.last_exit_evaluation["evaluation_id"] == final["evaluation_id"]
    outcome = _saved_outcome(stores, position)
    assert outcome.final_exit_price == final["fill_price"]
    assert "MISSING_FINAL_EXIT_PRICE" not in outcome.quality_notes


def _evaluation(stores, evaluation_id, *, at=ENTRY, track="BASELINE",
                position_id="position-1", model_version="hold-v1"):
    record = dict(evaluation_id=evaluation_id, position_id=position_id, track=track,
                  evaluated_at=at.isoformat(), trace_id=evaluation_id,
                  applied_action="HOLD", requested_action="HOLD",
                  model_version=model_version, fill_price=None, fee=0.0,
                  estimated_slippage=0.0)
    with stores[0].transaction() as db:
        stores[0].save_evaluation(record, db=db)
    return record


def test_r_and_excursions_preserve_quote_currency_evidence(stores):
    position = replace(_position(), dollar_risk=8.0)
    outcome = _saved_outcome(stores, position)
    assert outcome.dollar_risk == 8.0
    assert outcome.r_multiple == position.state.realized_pnl / 8.0
    assert outcome.mfe == position.state.mfe
    assert outcome.mae == position.state.mae
    assert outcome.max_favorable_r == position.state.mfe / 8.0
    assert outcome.max_adverse_r == position.state.mae / 8.0


def test_missing_stored_risk_uses_provable_persisted_initial_risk(stores):
    position = replace(_position(), dollar_risk=None)
    outcome = _saved_outcome(stores, position)
    assert outcome.dollar_risk == abs(position.state.entry_price - position.state.initial_stop) * position.state.position_size
    assert outcome.r_multiple == outcome.net_pnl / outcome.dollar_risk


def test_zero_risk_is_invalid_without_saving_fabricated_r(stores):
    result, outcomes = _sync(stores, replace(_position(), dollar_risk=0.0), trace=_trace())
    assert result.invalid == 1
    assert outcomes.count() == 0


def test_persisted_regime_entry_and_exit_without_transitions(stores):
    outcome = _saved_outcome(stores, replace(_position(), regime_at_entry="ENTRY_ONLY"))
    assert outcome.regime_at_entry == "ENTRY_ONLY"
    assert outcome.regime_at_exit == "ENTRY_ONLY"


def test_unknown_regime_stays_none(stores):
    outcome = _saved_outcome(stores, replace(_position(), regime_at_entry=None))
    assert outcome.regime_at_entry is None
    assert outcome.regime_at_exit is None
    assert outcome.quality is OutcomeQuality.PARTIAL


def test_post_close_evaluation_cannot_enrich_any_outcome(stores):
    _evaluation(stores, "future-regime-model", at=CLOSE + timedelta(seconds=1), model_version="future-v1")
    result, outcomes = _sync(stores, _position(), trace=_trace())
    assert result.invalid == 1
    assert outcomes.count() == 0


def test_opening_model_and_data_use_exact_trace(stores):
    exact = replace(_trace(), model_versions={"entry": "exact-entry-v2"},
                    data_fingerprints={"z": "z-data", "a": "a-data"})
    unrelated = replace(_trace(), trace_id="newer-unrelated", timestamp=CLOSE,
                        model_versions={"entry": "latest-entry-v99"}, fingerprint="")
    stores[0].save_trace(unrelated)
    _, outcomes = _sync(stores, _position(), trace=exact)
    outcome = outcomes.position_outcome_for_position("position-1")
    assert outcome.entry_model_version == "exact-entry-v2"
    assert outcome.data_fingerprints == exact.data_fingerprints
    assert outcome.source_fingerprint == _position().entry_context_fingerprint


def test_no_exit_model_fallback_from_hold(stores):
    _evaluation(stores, "hold-only", model_version="unrelated-hold-model")
    outcome = _saved_outcome(stores, _position())
    assert outcome.exit_model_version is None


def test_exit_model_comes_from_final_closing_evaluation(stores):
    position, records, _ = _fill_lifecycle(stores)
    _evaluation(stores, "earlier-unfilled", model_version="unrelated-v9")
    outcome = _saved_outcome(stores, position)
    assert outcome.exit_model_version == records[-1]["model_version"]


def test_risk_engine_version_not_guessed(stores):
    assert _trace().risk_decision == {}
    outcome = _saved_outcome(stores, _position())
    assert outcome.risk_engine_version is None


def test_evaluation_ids_sorted_by_timestamp_then_identity(stores):
    _evaluation(stores, "z-same-time")
    _evaluation(stores, "a-same-time")
    _evaluation(stores, "other-position", position_id="unrelated")
    outcome = _saved_outcome(stores, _position())
    assert outcome.evaluation_ids == ("a-same-time", "z-same-time")


def test_cross_track_evaluation_is_invalid_not_enriched(stores):
    _evaluation(stores, "wrong-track", track="CHALLENGER")
    result, outcomes = _sync(stores, _position(), trace=_trace())
    assert result.invalid == 1
    assert outcomes.count() == 0


def test_fingerprint_independent_of_path_dict_order_and_sync_time(tmp_path):
    outcomes = []
    for index, data in enumerate(({"a": "one", "b": "two"}, {"b": "two", "a": "one"})):
        source = ShadowStore(tmp_path / str(index) / "source.db")
        target = PositionOutcomeStore(tmp_path / str(index) / "outcome.db")
        stores = (source, target, source.path, target.path)
        trace = replace(_trace(), data_fingerprints=data)
        _sync(stores, _position(), trace=trace, as_of=CLOSE + timedelta(days=index))
        outcomes.append(target.position_outcome_for_position("position-1"))
    assert outcomes[0].fingerprint == outcomes[1].fingerprint
    changed = replace(outcomes[0], source_fingerprint="changed", fingerprint="")
    assert changed.fingerprint != outcomes[0].fingerprint


def test_partial_quality_notes_are_sorted_and_missing_proof_retained(stores):
    outcome = _saved_outcome(stores, _position())
    assert outcome.quality is OutcomeQuality.PARTIAL
    assert outcome.quality_notes == tuple(sorted(set(outcome.quality_notes)))
    assert {"MISSING_QUANTITY_RECONCILIATION", "MISSING_PNL_RECONCILIATION"}.issubset(outcome.quality_notes)
    assert outcome.final_exit_price is None
    assert outcome.exit_vwap is None


def _db_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_repeated_partial_sync_preserves_quality_missing_values_and_fingerprint(stores):
    original = _saved_outcome(stores, replace(_position(), entry_fee=None, estimated_slippage=None))
    before = _db_hash(stores[3])
    result = PositionOutcomeSynchronizer(ShadowStore(stores[2], read_only=True), stores[1]).sync_closed_positions()
    saved = stores[1].position_outcome_for_position("position-1")
    assert result.already_present == 1
    assert saved == original
    assert saved.quality is OutcomeQuality.PARTIAL
    assert saved.quality_notes == tuple(sorted(set(saved.quality_notes)))
    assert saved.entry_fee is saved.total_fees is saved.estimated_slippage is None
    assert _db_hash(stores[3]) == before


def test_invalid_linkage_never_saved_as_partial(stores):
    result, outcomes = _sync(stores, _position(), trace=_trace(track=ShadowTrack.CHALLENGER))
    assert result.invalid == 1
    assert result.created == result.partial == 0
    assert outcomes.count() == 0


def test_same_symbol_tracks_keep_opening_and_evaluation_evidence_separate(stores):
    source, outcomes, _, _ = stores
    for track in (ShadowTrack.BASELINE, ShadowTrack.CHALLENGER):
        identity = track.value.lower()
        position = replace(_position(), position_id=identity, track=track,
            opening_trace_id=f"entry-{identity}", entry_context_fingerprint=f"context-{identity}",
            state=replace(_position().state, trade_id=identity))
        trace = replace(_trace(), trace_id=position.opening_trace_id, track=track,
            position_id=identity, context_fingerprint=position.entry_context_fingerprint,
            model_versions={"entry": f"model-{identity}"}, fingerprint="")
        source.save_position(position)
        source.save_trace(trace)
        _evaluation(stores, f"eval-{identity}", track=track.value, position_id=identity)
    result = PositionOutcomeSynchronizer(ShadowStore(source.path, read_only=True), outcomes).sync_closed_positions()
    assert result.created == 2
    for track in (ShadowTrack.BASELINE, ShadowTrack.CHALLENGER):
        identity = track.value.lower()
        outcome = outcomes.position_outcome_for_position(identity)
        assert outcome.track is track
        assert outcome.symbol == "BTCUSDT"
        assert outcome.opening_trace_id == f"entry-{identity}"
        assert outcome.entry_model_version == f"model-{identity}"
        assert outcome.source_fingerprint == f"context-{identity}"
        assert outcome.evaluation_ids == (f"eval-{identity}",)


def test_store_same_fingerprint_noop_and_conflict_raises_without_overwrite(stores):
    original = _saved_outcome(stores, _position())
    before = _db_hash(stores[3])
    assert stores[1].save_position_outcome(original) is False
    changed = replace(original, net_pnl=original.net_pnl + 1.0, fingerprint="")
    assert changed.fingerprint != original.fingerprint
    with pytest.raises(ValueError, match="immutable.*conflicts"):
        stores[1].save_position_outcome(changed)
    assert stores[1].position_outcome_for_position("position-1") == original
    assert _db_hash(stores[3]) == before


def test_sync_conflicting_lifecycle_reports_conflict_without_updating(stores):
    original = _saved_outcome(stores, _position())
    before = _db_hash(stores[3])
    changed = replace(_position(), state=replace(_position().state, realized_pnl=21.0))
    stores[0].save_position(changed)
    result = PositionOutcomeSynchronizer(ShadowStore(stores[2], read_only=True), stores[1]).sync_closed_positions()
    assert result.invalid == 1
    assert any(reason.startswith("conflict:") for reason in result.errors)
    assert stores[1].position_outcome_for_position("position-1") == original
    assert _db_hash(stores[3]) == before


def test_read_only_source_and_v2_access_never_change_database_bytes(stores):
    original = _saved_outcome(stores, _position())
    source_hash, outcome_hash = _db_hash(stores[2]), _db_hash(stores[3])
    source = ShadowStore(stores[2], read_only=True)
    target = PositionOutcomeStore(stores[3], read_only=True)
    assert source.get_trace("opening-trace")
    assert source.positions()
    assert source.evaluations_for_position("position-1") == ()
    assert target.position_outcome_for_position("position-1") == original
    assert target.position_outcomes() == (original,)
    assert target.count() == 1
    with pytest.raises(PermissionError, match="read-only"):
        target.save_position_outcome(original)
    assert _db_hash(stores[2]) == source_hash
    assert _db_hash(stores[3]) == outcome_hash


def test_sync_reads_source_only_and_has_no_external_runtime_side_effects(stores, monkeypatch):
    import socket
    import sys

    source, target, source_path, target_path = stores
    source.save_position(_position())
    source.save_trace(_trace())
    before = _db_hash(source_path)
    connect = sqlite3.connect
    calls = []
    def guarded_connect(database, *args, **kwargs):
        name = str(database)
        if name.startswith(source_path.resolve().as_uri()):
            assert "mode=ro" in name and kwargs.get("uri") is True
        else:
            assert Path(name).resolve() == target_path.resolve()
        calls.append(name)
        return connect(database, *args, **kwargs)
    def forbidden_network(*args, **kwargs):
        pytest.fail("Synchronization attempted network access")
    forbidden_calls = []
    def profile(frame, event, arg):
        if event == "call":
            module = frame.f_globals.get("__name__", "")
            if module.startswith(("alfred_trader.evolution", "alfred_trader.ml",
                                  "alfred_trader.execution", "alfred_trader.connectors")):
                forbidden_calls.append((module, frame.f_code.co_name))
    monkeypatch.setattr(sqlite3, "connect", guarded_connect)
    monkeypatch.setattr(socket, "create_connection", forbidden_network)
    monkeypatch.setattr(socket.socket, "connect", forbidden_network)
    previous_profile = sys.getprofile()
    try:
        sys.setprofile(profile)
        result = PositionOutcomeSynchronizer(ShadowStore(source_path, read_only=True), target).sync_closed_positions()
    finally:
        sys.setprofile(previous_profile)
    assert result.created == 1
    assert calls
    assert forbidden_calls == []
    assert _db_hash(source_path) == before


def test_v1_frozen_window2_temp_copy_is_byte_identical_after_sync(stores, tmp_path):
    import json
    from alfred_trader.phase10.contracts import EvidenceWindow

    # Read bytes only from the repository. All SQLite access targets a temp copy.
    repository_v1 = Path(__file__).resolve().parents[1] / "data" / "phase10_shadow_evidence.sqlite3"
    if not repository_v1.is_file():
        pytest.skip("Frozen V1 evidence unavailable locally")
    copy = tmp_path / "frozen-v1-copy.sqlite3"
    copy.write_bytes(repository_v1.read_bytes())
    before = _db_hash(copy)
    with sqlite3.connect(copy.resolve().as_uri() + "?mode=ro", uri=True) as db:
        row = db.execute("SELECT payload_json,fingerprint FROM evidence_windows WHERE window_id=?",
                         ("phase10-window-2-27151b245e610009",)).fetchone()
        assert row is not None, "Expected frozen Window 2 is absent"
        outcome_count = db.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0]
    data = json.loads(row[0])
    data["start"] = datetime.fromisoformat(data["start"])
    data["end"] = datetime.fromisoformat(data["end"])
    expected = "7292201090636d632d6cc46a21bde6f70ae73b4c7f0409f45de8381c92b36d2d"
    assert EvidenceWindow(**data).fingerprint == row[1] == expected
    _saved_outcome(stores, _position())
    with sqlite3.connect(copy.resolve().as_uri() + "?mode=ro", uri=True) as db:
        assert db.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0] == outcome_count
        assert db.execute("SELECT fingerprint FROM evidence_windows WHERE window_id=?",
                          (data["window_id"],)).fetchone()[0] == expected
    with sqlite3.connect(stores[3]) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"position_outcomes"}
    assert _db_hash(copy) == before
    assert _db_hash(repository_v1) == before


def _rewrite_temp_evaluation(stores, record):
    import json
    with stores[0].transaction() as db:
        db.execute("UPDATE position_evaluations SET payload_json=? WHERE evaluation_id=?",
                   (json.dumps(record), record["evaluation_id"]))


@pytest.mark.parametrize("direction,prices", [(Action.LONG, (110.0,)), (Action.SHORT, (90.0,)),
                                             (Action.LONG, (105.0, 108.0, 112.0)),
                                             (Action.SHORT, (95.0, 92.0, 88.0))])
def test_versioned_full_lifecycle_complete_vwap_and_restart(stores, direction, prices):
    position, records, _ = _fill_lifecycle(stores, prices, versioned=True, direction=direction)
    outcome = _saved_outcome(stores, position)
    assert outcome.quality is OutcomeQuality.COMPLETE
    assert outcome.quality_notes == ()
    assert outcome.closed_quantity == sum(r["closed_quantity"] for r in records)
    expected_vwap = sum(r["fill_price"] * r["closed_quantity"] for r in records) / outcome.initial_quantity
    assert outcome.exit_vwap == expected_vwap
    assert outcome.final_exit_price == records[-1]["fill_price"]
    assert outcome.net_pnl == position.state.realized_pnl
    assert sum(r["realized_pnl_delta"] for r in records) - position.entry_fee == pytest.approx(outcome.net_pnl)
    assert outcome.regime_at_exit == "EXIT_TREND"
    restarted_target = PositionOutcomeStore(stores[3])
    result = PositionOutcomeSynchronizer(ShadowStore(stores[2], read_only=True), restarted_target).sync_closed_positions()
    assert result.already_present == 1
    assert restarted_target.position_outcome_for_position(position.position_id) == outcome


@pytest.mark.parametrize("field,change,reason", [("closed_quantity", -.5, "QUANTITY_RECONCILIATION_FAILED"),
                                               ("closed_quantity", .5, "QUANTITY_RECONCILIATION_FAILED"),
                                               ("realized_pnl_delta", 1.0, "PNL_RECONCILIATION_FAILED")])
def test_versioned_explicit_reconciliation_contradiction_invalid(stores, field, change, reason):
    position, records, _ = _fill_lifecycle(stores, (105.0, 110.0), versioned=True)
    records[0][field] += change
    _rewrite_temp_evaluation(stores, records[0])
    result, outcomes = _sync(stores, position, trace=_trace())
    assert result.invalid == 1
    assert any(reason in error for error in result.errors)
    assert outcomes.count() == 0


@pytest.mark.parametrize("field", ["closed_quantity", "realized_pnl_delta", "fill_price", "evidence_format_version"])
def test_missing_versioned_fill_evidence_is_partial(stores, field):
    position, records, _ = _fill_lifecycle(stores, (105.0, 110.0), versioned=True)
    records[0].pop(field)
    _rewrite_temp_evaluation(stores, records[0])
    outcome = _saved_outcome(stores, position)
    assert outcome.quality is OutcomeQuality.PARTIAL
    assert outcome.net_pnl == position.state.realized_pnl
    if field in ("closed_quantity", "fill_price", "evidence_format_version"):
        assert outcome.exit_vwap is None


def test_mixed_legacy_and_new_fills_never_complete(stores):
    position, records, _ = _fill_lifecycle(stores, (105.0, 110.0), versioned=True)
    for field in ("evidence_format_version", "closed_quantity", "realized_pnl_delta", "regime", "regime_as_of"):
        records[0].pop(field)
    _rewrite_temp_evaluation(stores, records[0])
    outcome = _saved_outcome(stores, position)
    assert outcome.quality is OutcomeQuality.PARTIAL
    assert outcome.exit_vwap is None
    assert {"MISSING_VERSIONED_LIFECYCLE_COVERAGE", "MISSING_QUANTITY_RECONCILIATION",
            "MISSING_PNL_RECONCILIATION"}.issubset(outcome.quality_notes)


@pytest.mark.parametrize("regime_time", [None, "2026-10-05T13:00:01+00:00", "2026-10-05T12:30:00"])
def test_unprovable_exit_regime_keeps_versioned_lifecycle_partial(stores, regime_time):
    position, records, _ = _fill_lifecycle(stores, versioned=True)
    records[-1]["regime_as_of"] = regime_time
    _rewrite_temp_evaluation(stores, records[-1])
    position = replace(position, last_exit_evaluation=records[-1])
    outcome = _saved_outcome(stores, position)
    assert outcome.regime_at_exit is None
    assert outcome.quality is OutcomeQuality.PARTIAL
    assert "MISSING_EXIT_REGIME_PROOF" in outcome.quality_notes


def test_latest_valid_regime_wins_over_postclose_observation(stores):
    position, records, _ = _fill_lifecycle(stores, (105.0, 110.0), versioned=True)
    records[0]["regime"] = "KNOWN_BEFORE_CLOSE"
    records[-1]["regime"] = "FUTURE_REGIME"
    records[-1]["regime_as_of"] = (CLOSE + timedelta(seconds=1)).isoformat()
    for record in records:
        _rewrite_temp_evaluation(stores, record)
    position = replace(position, last_exit_evaluation=records[-1])
    outcome = _saved_outcome(stores, position)
    assert outcome.regime_at_exit == "KNOWN_BEFORE_CLOSE"
    assert "FUTURE_REGIME" not in outcome.regime_at_exit


def test_versioned_nonfill_nonzero_delta_invalid(stores):
    from alfred_trader.phase9.contracts import EVIDENCE_FORMAT_VERSION
    position, _, _ = _fill_lifecycle(stores, versioned=True)
    record = _evaluation(stores, "hold-before-fill")
    record.update(evidence_format_version=EVIDENCE_FORMAT_VERSION, closed_quantity=0.0,
                  realized_pnl_delta=1.0, regime="ENTRY_TREND", regime_as_of=ENTRY.isoformat())
    _rewrite_temp_evaluation(stores, record)
    result, outcomes = _sync(stores, position, trace=_trace())
    assert result.invalid == 1
    assert outcomes.count() == 0


def test_unknown_evidence_version_never_grants_complete(stores):
    position, records, _ = _fill_lifecycle(stores, versioned=True)
    records[-1]["evidence_format_version"] = "future-unsupported-v99"
    _rewrite_temp_evaluation(stores, records[-1])
    position = replace(position, last_exit_evaluation=records[-1])
    outcome = _saved_outcome(stores, position)
    assert outcome.quality is OutcomeQuality.PARTIAL
    assert outcome.exit_vwap is None


def test_versioned_zero_nonfill_is_complete_compatible(stores):
    from alfred_trader.phase9.contracts import EVIDENCE_FORMAT_VERSION
    position, _, _ = _fill_lifecycle(stores, versioned=True)
    record = _evaluation(stores, "hold-before-fill")
    record.update(evidence_format_version=EVIDENCE_FORMAT_VERSION, closed_quantity=0.0,
                  realized_pnl_delta=0.0, regime="ENTRY_TREND", regime_as_of=ENTRY.isoformat())
    _rewrite_temp_evaluation(stores, record)
    assert _saved_outcome(stores, position).quality is OutcomeQuality.COMPLETE


@pytest.mark.parametrize("reason,prices", [("HARD_STOP", (90.0,)), ("KILL_SWITCH", (100.0,)),
                                         ("EXIT_FULL", (110.0,)), ("FINAL_MODEL_REASON", (105.0, 110.0))])
def test_exit_reason_copied_from_final_persisted_position(stores, reason, prices):
    position, _, _ = _fill_lifecycle(stores, prices, versioned=True)
    position = replace(position, close_reason=reason)
    outcome = _saved_outcome(stores, position)
    assert outcome.exit_reason == reason
    assert outcome.quality is OutcomeQuality.COMPLETE
    result = PositionOutcomeSynchronizer(ShadowStore(stores[2], read_only=True), stores[1]).sync_closed_positions()
    assert result.already_present == 1
    assert stores[1].position_outcome_for_position(position.position_id).fingerprint == outcome.fingerprint


def test_missing_close_reason_never_inferred_from_final_action(stores):
    position, _, _ = _fill_lifecycle(stores, versioned=True)
    outcome = _saved_outcome(stores, replace(position, close_reason=None))
    assert outcome.exit_reason is None
    assert outcome.quality is OutcomeQuality.COMPLETE
