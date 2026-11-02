"""Offline shadow lifecycle and migration; never touches repository data files."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from alfred_trader.backtest.models import CostAssumptions
from alfred_trader.domain import Action, Candle, MarketData, MarketSnapshot
from alfred_trader.phase8.contracts import Availability, ComponentSnapshot, DimensionState, RegimeSnapshot, UnifiedIntelligenceSnapshot
from alfred_trader.phase9.contracts import DecisionContext, ShadowPosition, ShadowTrack
from alfred_trader.phase9.market import closed_market_data
from alfred_trader.phase9.performance import performance
from alfred_trader.phase9.runner import ShadowTradingRunner
from alfred_trader.phase9.store import ShadowStore, _jsonable
from alfred_trader.position import PositionAction, PositionDecision, PositionState


T = datetime(2026, 10, 5, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize("direction", [Action.LONG, Action.SHORT])
@pytest.mark.parametrize("path,action", [
    ("emergency", PositionAction.EMERGENCY_EXIT),
    ("immediate", PositionAction.TAKE_PARTIAL_PROFIT),
    ("immediate", PositionAction.EXIT_FULL),
    ("deferred", PositionAction.REDUCE_POSITION),
    ("deferred", PositionAction.EXIT_FULL),
])
@pytest.mark.parametrize("zero_cost", [False, True])
def test_new_fill_evidence_exact_application_round_trip(monkeypatch, tmp_path, direction, path, action, zero_cost):
    from alfred_trader.phase9.contracts import EVIDENCE_FORMAT_VERSION
    from alfred_trader.position import apply_position_decision as real_apply

    class EvidenceBrain(Brain):
        def __call__(self, state, data, snapshot):
            fraction = .5 if action is PositionAction.REDUCE_POSITION or action is PositionAction.TAKE_PARTIAL_PROFIT else 1.0
            return PositionDecision(action, .8, fraction, None, ("TEST_FILL",),
                                    ("Offline evidence",), state.last_evaluation_time, self.model_version)

    at = T + timedelta(minutes=15)
    later = T + timedelta(minutes=30)
    costs = CostAssumptions(taker_fee_rate=0.0, maker_fee_rate=0.0, slippage_bps=0.0, spread_bps=0.0) if zero_cost else CostAssumptions()
    store = ShadowStore(tmp_path / "evidence.sqlite3")
    brain = EvidenceBrain()
    runner = ShadowTradingRunner(store, costs=costs, exit_brain=brain,
        exit_model_version=brain.model_version if path == "deferred" else "different-loaded-version",
        market_data_provider=lambda symbol, point: market(point, 100, low=99.9, high=100.1))
    state = PositionState("evidence-position", "BTCUSDT", direction, T, 100, 100,
        95 if direction is Action.LONG else 105, 95 if direction is Action.LONG else 105,
        (110,) if direction is Action.LONG else (90,), .8, .8, 2, 2, 1,
        0, -.1, 0, 0, 0, 0, ("test",), ("test",), PositionAction.HOLD, T)
    position = ShadowPosition(state.trade_id, ShadowTrack.BASELINE, state, "context", "RANGE_LOW_VOL",
        opening_trace_id="entry", entry_fee=.1, exit_fees=0.0, estimated_slippage=0.0, estimated_spread=0.0)
    applications = []
    def capture(*args, **kwargs):
        result = real_apply(*args, **kwargs)
        applications.append((result, kwargs["execution_price"]))
        return result
    monkeypatch.setattr("alfred_trader.phase9.runner.apply_position_decision", capture)
    next_position, traces, records, _ = runner._manage(context(at, 100), position,
                                                     kill_switch_active=path == "emergency")
    if path == "deferred":
        assert records[0]["applied_action"] == "PENDING_NEXT_BAR"
        assert records[0]["closed_quantity"] == records[0]["realized_pnl_delta"] == 0.0
        assert records[0]["fill_price"] is None
        next_position, new_traces, new_records, _ = runner._manage(context(later, 100), next_position)
        traces += new_traces
        records += new_records
    fills = [record for record in records if record["closed_quantity"] > 0]
    assert fills and len(fills) == len(applications)
    for record, (application, execution_price) in zip(fills, applications):
        assert record["evidence_format_version"] == EVIDENCE_FORMAT_VERSION
        assert record["closed_quantity"] == application.closed_quantity
        assert record["realized_pnl_delta"] == application.net_pnl
        assert record["fill_price"] == execution_price
        snapshot = context(later if path == "deferred" else at, 100).intelligence.regime
        assert record["regime"] == snapshot.overall
        assert record["regime_as_of"] == snapshot.as_of.isoformat()
        assert datetime.fromisoformat(record["regime_as_of"]).utcoffset() is not None
        if path == "deferred":
            assert record["regime_as_of"] != record["evaluated_at"]
        if zero_cost:
            assert record["fee"] == record["estimated_slippage"] == 0.0
            assert record["fill_price"] == 100.0
    with store.transaction() as db:
        store.save_position(next_position, db=db)
        for record in records:
            store.save_evaluation(record, db=db)
    persisted = ShadowStore(store.path, read_only=True).evaluations_for_position(state.trade_id)
    for record in persisted:
        original = next(item for item in records if item["evaluation_id"] == record["evaluation_id"])
        for field in ("evidence_format_version", "closed_quantity", "realized_pnl_delta", "regime", "regime_as_of", "fill_price"):
            assert record[field] == original[field]
    assert next_position.state.realized_pnl == pytest.approx(state.realized_pnl + sum(r["realized_pnl_delta"] for r in records))


@pytest.mark.parametrize("action,rejected", [(PositionAction.HOLD, False), (PositionAction.MOVE_STOP, False),
                                            (PositionAction.MOVE_STOP, True)])
def test_new_nonfill_evidence_zero_not_fabricated_fill(monkeypatch, tmp_path, action, rejected):
    class NonfillBrain(Brain):
        def __call__(self, state, data, snapshot):
            stop = state.initial_stop - 1 if rejected else state.initial_stop + .1
            return PositionDecision(action, .8, 0, stop if action is PositionAction.MOVE_STOP else None,
                                    ("TEST",), ("test",), state.last_evaluation_time, self.model_version)
    at = T + timedelta(minutes=15)
    runner, store = setup(monkeypatch, tmp_path, NonfillBrain(), prices={T: 100, at: 100.2},
        markets=lambda symbol, point: market(point, 100 if point == T else 100.2, low=100, high=100.25))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    runner.run_once(as_of=at, symbols=("BTCUSDT",))
    for position in store.positions():
        record = position.last_exit_evaluation
        assert record["closed_quantity"] == record["realized_pnl_delta"] == 0.0
        assert record["fill_price"] is None
        assert record["applied_action"] in ("HOLD", "MOVE_STOP")
    before = hashlib.sha256(store.path.read_bytes()).hexdigest()
    restarted = ShadowTradingRunner(store, exit_brain=runner.exit_brain, exit_model_version=runner.exit_version,
                                    market_data_provider=runner.market_data_provider)
    assert restarted.run_once(as_of=at, symbols=("BTCUSDT",))["inserted"] == 0
    assert hashlib.sha256(store.path.read_bytes()).hexdigest() == before


def test_legacy_evaluation_missing_evidence_remains_missing(tmp_path):
    store = ShadowStore(tmp_path / "legacy-evaluation.sqlite3")
    legacy = dict(evaluation_id="legacy", position_id="legacy-position", track="BASELINE",
                  evaluated_at=T.isoformat(), trace_id="legacy-trace", applied_action="HOLD")
    with store.transaction() as db:
        store.save_evaluation(legacy, db=db)
    reopened = ShadowStore(store.path, read_only=True)
    assert reopened.evaluations_for_position("legacy-position") == (legacy,)


def context(point: datetime, price: float = 100, *, available: bool = True,
            observed: datetime | None = None, symbol: str = "BTCUSDT") -> DecisionContext:
    observed = observed or point
    components = [ComponentSnapshot(name, point, Availability.AVAILABLE if available else Availability.STALE,
        0, observed, observed, ("fixture",), {"price": price} if name == "market" else {},
        (), "TEST", 1.0) for name in
        ("market", "derivatives", "news_events", "macro", "on_chain", "narrative", "token_discovery")]
    regime = RegimeSnapshot(point, DimensionState.RANGE, DimensionState.LOW, DimensionState.HEALTHY,
        DimensionState.NEUTRAL, DimensionState.NORMAL, "RANGE_LOW_VOL", 1.0, "test", ("test",), (), ())
    intelligence = UnifiedIntelligenceSnapshot(point, *components, regime, (), (),
                                                {item.domain: item.availability for item in components})
    market = MarketSnapshot(symbol, price, 70, 50, 50, 50, .001, "range", observed, "15m",
                            1000, 0, atr=None, candle_count=40, data_source="OFFLINE")
    return DecisionContext(symbol, point, market, intelligence, {"test": str(price)})


def market(point: datetime, price: float, *, low: float | None = None, high: float | None = None,
           future: bool = False) -> MarketData:
    end = point + timedelta(minutes=15) if future else point
    candles = []
    for index in range(31):
        close_time = end - timedelta(minutes=15 * (30 - index))
        last = index == 30
        candles.append(Candle("BTCUSDT", "15m", close_time - timedelta(minutes=15) + timedelta(milliseconds=1), close_time,
                              100 if not last else price, 100 if not last else high or price + 1,
                              100 if not last else low or price - 1, 100 if not last else price, 1))
    return MarketData("BTCUSDT", "15m", tuple(candles), price, 96, "OFFLINE", end)


class Brain:
    model_version = "fake-exit-v1"

    def __init__(self, actions: dict[datetime, PositionAction] | None = None, *, broken: bool = False):
        self.actions = actions or {}
        self.broken = broken
        self.calls = []

    def __call__(self, state, data, snapshot):
        self.calls.append((state.last_evaluation_time, data.fetched_at, data.candles[-1].close_time))
        if self.broken:
            raise RuntimeError("offline model failure")
        action = self.actions.get(state.last_evaluation_time, PositionAction.HOLD)
        fraction = .5 if action in (PositionAction.REDUCE_POSITION, PositionAction.TAKE_PARTIAL_PROFIT) else (
            1.0 if action is PositionAction.EXIT_FULL else 0.0)
        return PositionDecision(action, .8, fraction,
            state.entry_price + .2 if action is PositionAction.MOVE_STOP else None,
            (action.value,), ("Offline deterministic evaluation.",), state.last_evaluation_time,
            self.model_version, "exit-features-v1", .6, .4, .01)


def setup(monkeypatch, tmp_path, brain: Brain | None = None, *, costs=CostAssumptions(),
          prices: dict[datetime, float] | None = None, markets=None):
    prices = prices or {T: 100}
    monkeypatch.setattr("alfred_trader.phase9.runner.build_decision_context",
        lambda symbol, point: context(point, prices[point], symbol=symbol))
    store = ShadowStore(tmp_path / "shadow.sqlite3")
    provider = markets or (lambda symbol, point: market(point, prices[point]))
    runner = ShadowTradingRunner(store, costs=costs, exit_brain=brain,
        exit_model_version=brain.model_version if brain else None, market_data_provider=provider)
    return runner, store


def test_entry_hold_partial_move_full_exit_accounting_and_restart(monkeypatch, tmp_path):
    points = [T + timedelta(minutes=15 * x) for x in range(6)]
    prices = dict(zip(points, (100, 100.2, 100.4, 100.6, 100.8, 101.0)))
    brain = Brain({points[2]: PositionAction.TAKE_PARTIAL_PROFIT,
                   points[3]: PositionAction.MOVE_STOP, points[4]: PositionAction.EXIT_FULL})
    runner, store = setup(monkeypatch, tmp_path, brain, prices=prices,
        markets=lambda symbol, point: market(point, prices[point], low=prices[point] - .05,
                                              high=prices[point] + .05))
    runner.run_once(as_of=points[0], symbols=("BTCUSDT",))
    first = store.positions(track=ShadowTrack.BASELINE)[0]
    assert first.opening_trace_id and first.position_id.endswith(first.opening_trace_id)
    assert first.state.entry_price > 100
    assert first.state.position_size * first.state.entry_price <= first.position_notional + 1e-9
    assert first.dollar_risk <= 50 + 1e-8 and first.entry_fee > 0 and first.estimated_slippage > 0
    assert first.state.current_r < 0 and first.state.unrealized_pnl < 0
    assert len(store.equity()) == 2
    replay = ShadowTradingRunner(store, exit_brain=brain, exit_model_version=brain.model_version,
        market_data_provider=runner.market_data_provider)
    assert replay.run_once(as_of=points[0], symbols=("BTCUSDT",))["inserted"] == 0
    assert len(store.positions()) == 2
    for point in points[1:]:
        replay.run_once(as_of=point, symbols=("BTCUSDT",))
        if point == points[1]:
            held = store.positions(track=ShadowTrack.BASELINE)[0]
            assert held.state.is_open and held.state.last_position_action is PositionAction.HOLD
            assert held.state.mfe > 0 and held.state.mae <= 0 and held.state.current_r > 0
        if point == points[2]:
            partial = store.positions(track=ShadowTrack.BASELINE)[0]
            assert partial.pending_exit is not None
            assert partial.last_exit_evaluation["applied_action"] == "PENDING_NEXT_BAR"
            assert partial.state.remaining_position_size == pytest.approx(first.state.position_size)
        if point == points[3]:
            partial = store.positions(track=ShadowTrack.BASELINE)[0]
            assert partial.state.remaining_position_size == pytest.approx(first.state.position_size * .5)
            assert partial.exit_fees > 0 and partial.state.realized_pnl > 0
            moved = store.positions(track=ShadowTrack.BASELINE)[0]
            assert moved.state.current_stop > moved.state.initial_stop
            assert moved.state.current_stop == pytest.approx(first.state.entry_price + .2)
        if point == points[4]:
            assert store.positions(track=ShadowTrack.BASELINE)[0].pending_exit is not None
    rows = store.positions()
    assert len(rows) == 2 and all(not p.state.is_open and p.close_time == points[-2] + timedelta(milliseconds=1) for p in rows)
    assert all(p.close_reason == "EXIT_FULL" and p.state.remaining_position_size == 0 for p in rows)
    assert all(p.last_exit_evaluation["model_version"] == "fake-exit-v1" for p in rows)
    assert all(p.state.realized_pnl > 0 and p.exit_fees > 0 for p in rows)
    assert all(p.state.bars_in_trade == 4 for p in rows)
    assert brain.calls and all(left == middle == right for left, middle, right in brain.calls)
    assert len(store.equity()) == 12
    stats = performance(ShadowStore(store.path, read_only=True))["tracks"]
    assert stats["BASELINE"]["closed_positions"] == stats["CHALLENGER"]["closed_positions"] == 1
    assert stats["BASELINE"]["net_pnl"] == pytest.approx(rows[0].state.realized_pnl)
    assert stats["BASELINE"]["fees"] > 0 and stats["BASELINE"]["slippage"] > 0
    assert stats["BASELINE"]["gross_pnl"] > stats["BASELINE"]["net_pnl"]
    assert stats["BASELINE"]["exit_reason_breakdown"]["EXIT_FULL"]["closed"] == 1
    assert stats["BASELINE"]["health"]["exit_brain"]["status"] == "ACTIVE"


def test_unavailable_brain_and_failed_model_still_hard_stop(monkeypatch, tmp_path):
    points = (T, T + timedelta(minutes=15), T + timedelta(minutes=30))
    prices = dict(zip(points, (100, 100.2, 90)))
    monkeypatch.delenv("ALFRED_PHASE9_EXIT_BUNDLE_ID", raising=False)
    runner, store = setup(monkeypatch, tmp_path, prices=prices,
        markets=lambda symbol, point: market(point, prices[point], low=prices[point] - .05,
                                             high=prices[point] + .05))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    runner.run_once(as_of=points[1], symbols=("BTCUSDT",))
    health = store.runtime_health()["BASELINE"]
    assert health["exit_brain"]["status"] == "UNAVAILABLE"
    assert store.positions()[0].last_exit_evaluation["requested_action"] == "HOLD"
    bad = Brain(broken=True)
    runner = ShadowTradingRunner(store, exit_brain=bad, exit_model_version=bad.model_version,
        market_data_provider=lambda symbol, point: market(point, prices[point], low=90 if point == points[2] else 100))
    runner.run_once(as_of=points[2], symbols=("BTCUSDT",))
    assert all(p.close_reason == "HARD_STOP" for p in store.positions())
    assert all(p.state.realized_pnl < 0 and p.exit_fees > 0 for p in store.positions())
    assert store.runtime_health()["BASELINE"]["exit_brain"]["status"] == "LOADED_NOT_EVALUATED"


def test_exit_model_failure_isolated_with_record_and_no_fake_prediction(monkeypatch, tmp_path):
    t1 = T + timedelta(minutes=15)
    prices = {T: 100, t1: 100.2}
    bad = Brain(broken=True)
    runner, store = setup(monkeypatch, tmp_path, bad, prices=prices,
        markets=lambda symbol, point: market(point, prices[point], low=prices[point] - .05,
                                             high=prices[point] + .05))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    runner.run_once(as_of=t1, symbols=("BTCUSDT",))
    assert len(store.positions()) == 2 and all(p.state.is_open for p in store.positions())
    assert all(p.last_exit_evaluation["model_version"] == "exit-brain-unavailable-v1" for p in store.positions())
    assert all(p.last_exit_evaluation["continuation_probability"] is None for p in store.positions())
    assert "RuntimeError" in store.runtime_health()["BASELINE"]["exit_brain"]["last_error"]
    assert store.runtime_health()["BASELINE"]["exit_brain"]["status"] == "UNAVAILABLE"


def test_original_targets_apply_without_exit_brain_and_stop_wins_ambiguous_bar(monkeypatch, tmp_path):
    points = (T, T + timedelta(minutes=15), T + timedelta(minutes=30))
    prices = dict(zip(points, (100, 101, 105)))
    monkeypatch.delenv("ALFRED_PHASE9_EXIT_BUNDLE_ID", raising=False)
    runner, store = setup(monkeypatch, tmp_path, prices=prices,
        markets=lambda symbol, point: market(point, prices[point],
            high=101.1 if point == points[1] else prices[point] + .05,
            low=100 if point != points[2] else 90))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    runner.run_once(as_of=points[1], symbols=("BTCUSDT",))
    partial = store.positions()[0]
    assert partial.state.is_open and partial.state.next_target_index == 1
    assert partial.last_exit_evaluation["requested_action"] == "TAKE_PARTIAL_PROFIT"
    assert partial.last_exit_evaluation["model_version"] == "original-tp-plan-v1"
    assert partial.exit_fees > 0
    runner.run_once(as_of=points[2], symbols=("BTCUSDT",))
    assert all(p.close_reason == "HARD_STOP" for p in store.positions())


def test_kill_switch_preempts_brain_and_entry_without_new_price(monkeypatch, tmp_path):
    t1 = T + timedelta(minutes=1)
    brain = Brain({t1: PositionAction.HOLD})
    prices = {T: 100, t1: 100}
    monkeypatch.setattr("alfred_trader.phase9.runner.build_decision_context",
        lambda symbol, point: context(point, 100, observed=T))
    store = ShadowStore(tmp_path / "kill.sqlite3")
    runner = ShadowTradingRunner(store, exit_brain=brain, exit_model_version=brain.model_version,
                                 market_data_provider=lambda symbol, point: market(point, prices[point]))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    runner.run_once(as_of=t1, symbols=("BTCUSDT",), kill_switch_active=True)
    assert not brain.calls
    assert all(not p.state.is_open and p.close_reason == "KILL_SWITCH" for p in store.positions())
    assert all(p.last_exit_evaluation["observation_at"] == T.isoformat() for p in store.positions())
    assert all(p.last_exit_evaluation["evaluated_at"] == t1.isoformat() for p in store.positions())
    assert store.runtime_health()["BASELINE"]["accounting"] == "DEGRADED"


def test_same_bar_stop_first_model_never_called_and_no_future_mfe(monkeypatch, tmp_path):
    t1 = T + timedelta(minutes=15)
    prices = {T: 100, t1: 105}
    brain = Brain({t1: PositionAction.HOLD})
    runner, store = setup(monkeypatch, tmp_path, brain, prices=prices,
        markets=lambda symbol, point: market(point, prices[point], low=90 if point == t1 else 100,
                                             high=120 if point == t1 else 101))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    runner.run_once(as_of=t1, symbols=("BTCUSDT",))
    assert not brain.calls
    assert all(not p.state.is_open and p.close_reason == "HARD_STOP" for p in store.positions())
    assert all(p.state.mfe <= max(0, (105 - p.state.entry_price) * p.state.position_size) + 1e-9
               for p in store.positions())  # opening price is known; 120 high may be after the stop
    assert all(p.state.mae < 0 for p in store.positions())


def test_deferred_reduce_fee_and_restart_with_pending_exit(monkeypatch, tmp_path):
    t1, t2 = T + timedelta(minutes=15), T + timedelta(minutes=30)
    prices = {T: 100, t1: 100.2, t2: 100.4}
    brain = Brain({t1: PositionAction.REDUCE_POSITION})
    runner, store = setup(monkeypatch, tmp_path, brain, prices=prices,
        markets=lambda symbol, point: market(point, prices[point], low=prices[point] - .05,
                                             high=prices[point] + .05))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    first = store.positions(track=ShadowTrack.BASELINE)[0]
    runner.run_once(as_of=t1, symbols=("BTCUSDT",))
    pending = store.positions(track=ShadowTrack.BASELINE)[0]
    assert pending.pending_exit is not None and pending.exit_fees == 0
    assert pending.state.remaining_position_size == first.state.position_size
    restarted = ShadowTradingRunner(store, exit_brain=brain, exit_model_version=brain.model_version,
                                    market_data_provider=runner.market_data_provider)
    restarted.run_once(as_of=t2, symbols=("BTCUSDT",))
    reduced = store.positions(track=ShadowTrack.BASELINE)[0]
    assert reduced.pending_exit is None
    assert reduced.state.remaining_position_size == pytest.approx(first.state.position_size / 2)
    assert reduced.exit_fees > 0 and reduced.estimated_slippage > first.estimated_slippage
    with sqlite3.connect(store.path) as db:
        actions = [json.loads(row[0])["applied_action"] for row in db.execute(
            "SELECT payload_json FROM position_evaluations WHERE track='BASELINE'")]
    assert "PENDING_NEXT_BAR" in actions and "REDUCE_POSITION" in actions


def test_gap_through_stop_cancels_queued_model_exit(monkeypatch, tmp_path):
    t1, t2 = T + timedelta(minutes=15), T + timedelta(minutes=30)
    prices = {T: 100, t1: 100.2, t2: 90}
    brain = Brain({t1: PositionAction.EXIT_FULL})
    runner, store = setup(monkeypatch, tmp_path, brain, prices=prices,
        markets=lambda symbol, point: market(point, prices[point], low=prices[point] - .05,
                                             high=prices[point] + .05))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    runner.run_once(as_of=t1, symbols=("BTCUSDT",))
    runner.run_once(as_of=t2, symbols=("BTCUSDT",))
    assert all(p.close_reason == "HARD_STOP" and not p.pending_exit for p in store.positions())
    assert all(p.state.current_price < 91 for p in store.positions())
    with sqlite3.connect(store.path) as db:
        actions = [json.loads(row[0])["applied_action"] for row in db.execute(
            "SELECT payload_json FROM position_evaluations WHERE track='BASELINE'")]
    assert "PENDING_NEXT_BAR" in actions and "EMERGENCY_EXIT" in actions
    assert "EXIT_FULL" not in actions


def test_missing_next_bar_keeps_pending_exit_and_reports_unavailable(monkeypatch, tmp_path):
    t1, t2 = T + timedelta(minutes=15), T + timedelta(minutes=30)
    prices = {T: 100, t1: 100.2, t2: 100.4}
    brain = Brain({t1: PositionAction.EXIT_FULL})
    runner, store = setup(monkeypatch, tmp_path, brain, prices=prices,
        markets=lambda symbol, point: market(point, prices[point], low=prices[point] - .05,
                                             high=prices[point] + .05))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    runner.run_once(as_of=t1, symbols=("BTCUSDT",))
    missing = ShadowTradingRunner(store, exit_brain=brain, exit_model_version=brain.model_version,
        market_data_provider=lambda symbol, point: (_ for _ in ()).throw(OSError("offline gap")))
    missing.run_once(as_of=t2, symbols=("BTCUSDT",))
    assert all(p.state.is_open and p.pending_exit for p in store.positions())
    assert store.runtime_health()["BASELINE"]["exit_brain"]["status"] == "UNAVAILABLE"
    assert store.equity(track=ShadowTrack.BASELINE)[-1]["open_position_count"] == 1


def test_stale_next_bar_cannot_fill_pending_model_action(monkeypatch, tmp_path):
    t1, t2 = T + timedelta(minutes=15), T + timedelta(minutes=30)
    prices = {T: 100, t1: 100.2, t2: 100.4}
    brain = Brain({t1: PositionAction.EXIT_FULL})
    runner, store = setup(monkeypatch, tmp_path, brain, prices=prices,
        markets=lambda symbol, point: market(point, prices[point], low=prices[point] - .05,
                                             high=prices[point] + .05))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    runner.run_once(as_of=t1, symbols=("BTCUSDT",))
    monkeypatch.setattr("alfred_trader.phase9.runner.build_decision_context",
        lambda symbol, point: context(point, prices[point], available=False, symbol=symbol))
    runner.run_once(as_of=t2, symbols=("BTCUSDT",))
    assert all(p.state.is_open and p.pending_exit for p in store.positions())
    assert store.runtime_health()["BASELINE"]["exit_brain"]["status"] == "UNAVAILABLE"


def test_short_entry_margin_and_adverse_stop_costs(monkeypatch, tmp_path):
    t1 = T + timedelta(minutes=15)
    def bearish(symbol, point):
        ctx = context(point, 100 if point == T else 101, symbol=symbol)
        return replace(ctx, market_snapshot=replace(ctx.market_snapshot, technical_score=30))
    monkeypatch.setattr("alfred_trader.phase9.runner.build_decision_context", bearish)
    store = ShadowStore(tmp_path / "short.sqlite3")
    runner = ShadowTradingRunner(store, exit_brain=Brain(), exit_model_version=Brain.model_version,
        market_data_provider=lambda symbol, point: market(point, 100 if point == T else 101,
                                                            low=100 if point == T else 100.9,
                                                            high=101 if point == T else 102))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    entry = store.positions(track=ShadowTrack.BASELINE)[0]
    assert entry.state.direction is Action.SHORT and entry.state.entry_price < 100
    assert store.equity(track=ShadowTrack.BASELINE)[-1]["net_exposure"] < 0
    runner.run_once(as_of=t1, symbols=("BTCUSDT",))
    closed = store.positions(track=ShadowTrack.BASELINE)[0]
    assert closed.close_reason == "HARD_STOP" and closed.state.realized_pnl < 0
    assert closed.entry_fee > 0 and closed.exit_fees > 0 and closed.estimated_slippage > 0
    assert store.equity(track=ShadowTrack.BASELINE)[-1]["equity"] < 10000


def test_risk_veto_blocks_widened_stop_without_blocking_other_tracks(monkeypatch, tmp_path):
    t1 = T + timedelta(minutes=15)
    class Widen(Brain):
        def __call__(self, state, data, snapshot):
            return PositionDecision(PositionAction.MOVE_STOP, .8, 0, state.initial_stop - 1,
                ("WIDEN",), ("Unsafe stop.",), state.last_evaluation_time, self.model_version)
    runner, store = setup(monkeypatch, tmp_path, Widen(), prices={T: 100, t1: 100.2},
        markets=lambda symbol, point: market(point, 100 if point == T else 100.2,
                                             low=100 if point == T else 100.15,
                                             high=100.1 if point == T else 100.25))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    runner.run_once(as_of=t1, symbols=("BTCUSDT",))
    assert all(p.state.current_stop == p.state.initial_stop for p in store.positions())
    assert all(p.last_exit_evaluation["requested_action"] == "MOVE_STOP" and
               p.last_exit_evaluation["applied_action"] == "HOLD" for p in store.positions())


def test_costs_drawdown_restart_and_two_track_separation(monkeypatch, tmp_path):
    t1, t2 = T + timedelta(minutes=15), T + timedelta(minutes=30)
    prices = {T: 100, t1: 100.3, t2: 102}
    runner, store = setup(monkeypatch, tmp_path, Brain(), prices=prices,
        markets=lambda symbol, point: market(point, prices[point], low=100 if point == T else prices[point] - .05,
                                             high=prices[point] + .05))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    opened = {p.track: p for p in store.positions()}
    assert opened[ShadowTrack.BASELINE].position_id != opened[ShadowTrack.CHALLENGER].position_id
    assert opened[ShadowTrack.BASELINE].state is not opened[ShadowTrack.CHALLENGER].state
    runner.run_once(as_of=t1, symbols=("BTCUSDT",))
    at1 = store.equity(track=ShadowTrack.BASELINE)[-1]
    assert at1["equity"] == pytest.approx(at1["cash_balance"] + at1["unrealized_pnl"])
    assert at1["available_balance"] == pytest.approx(at1["cash_balance"] - at1["margin_used"])
    assert at1["gross_exposure"] > 0 and at1["net_exposure"] > 0
    assert at1["peak_equity"] >= 10000
    runner.run_once(as_of=t2, symbols=("BTCUSDT",))
    at2 = store.equity(track=ShadowTrack.BASELINE)[-1]
    assert at2["peak_equity"] == max(10000, at1["equity"], at2["equity"])
    assert at2["drawdown"] == pytest.approx((at2["peak_equity"] - at2["equity"]) / at2["peak_equity"])
    assert store.equity(track=ShadowTrack.CHALLENGER)[-1]["track"] == "CHALLENGER"
    before = store.trace_count()
    with pytest.raises(ValueError, match="Out-of-order"):
        runner.run_once(as_of=t1, symbols=("BTCUSDT",))
    assert store.trace_count() == before


def test_receipt_time_future_data_and_missing_history_do_not_infer(monkeypatch, tmp_path):
    t1 = T + timedelta(minutes=15)
    prices = {T: 100, t1: 100.2}
    brain = Brain({t1: PositionAction.EXIT_FULL})
    runner, store = setup(monkeypatch, tmp_path, brain, prices=prices,
        markets=lambda symbol, point: market(point, prices[point], future=True))
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    runner.run_once(as_of=t1, symbols=("BTCUSDT",))
    assert not brain.calls
    assert all(p.state.is_open and p.last_exit_evaluation["requested_action"] == "HOLD" for p in store.positions())
    assert store.runtime_health()["BASELINE"]["exit_brain"]["status"] == "UNAVAILABLE"


def test_read_only_performance_and_old_schema_migration(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("""CREATE TABLE decision_traces(trace_id TEXT PRIMARY KEY,timestamp TEXT NOT NULL,
            symbol TEXT NOT NULL,track TEXT NOT NULL,fingerprint TEXT NOT NULL,payload_json TEXT NOT NULL);
            CREATE TABLE shadow_positions(position_id TEXT PRIMARY KEY,track TEXT NOT NULL,symbol TEXT NOT NULL,
            state_json TEXT NOT NULL,payload_json TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE TABLE shadow_equity(track TEXT NOT NULL,as_of TEXT NOT NULL,equity REAL NOT NULL,
            realized_pnl REAL NOT NULL,drawdown REAL NOT NULL,PRIMARY KEY(track,as_of));""")
        db.execute("INSERT INTO decision_traces VALUES (?,?,?,?,?,?)", ("legacy", T.isoformat(), "BTCUSDT",
                   "BASELINE", "old", '{"trace_id":"legacy","track":"BASELINE"}'))
        db.execute("INSERT INTO shadow_equity VALUES (?,?,?,?,?)", ("BASELINE", T.isoformat(), 9990, -10, .001))
        for index, (symbol, loss, track) in enumerate((("SOLUSDT", -59.066889173061085, "BASELINE"),
                ("BTCUSDT", -52.44717247930156, "CHALLENGER"),
                ("SOLUSDT", -75.87910292164712, "BASELINE"))):
            state = PositionState(trade_id=f"legacy-{index}", symbol=symbol, direction=Action.LONG,
                entry_time=T - timedelta(minutes=30), entry_price=100, current_price=95,
                initial_stop=95, current_stop=95, targets=(110,), initial_confidence=.7,
                current_confidence=.7, position_size=10, remaining_position_size=0,
                approved_leverage=3, unrealized_pnl=0, realized_pnl=loss,
                current_r=loss / 50, mfe=1, mae=-50, bars_in_trade=2,
                original_reasons=("legacy",), current_reasons=("HARD_STOP",),
                last_position_action=PositionAction.EMERGENCY_EXIT, last_evaluation_time=T)
            position = ShadowPosition(state.trade_id, ShadowTrack(track), state, "legacy-context", "UNKNOWN")
            db.execute("INSERT INTO shadow_positions VALUES (?,?,?,?,?,?)",
                (position.position_id, track, symbol, json.dumps(_jsonable(asdict(state))),
                 json.dumps(_jsonable(asdict(position))), T.isoformat()))
    original = path.read_bytes()
    report = performance(ShadowStore(path, read_only=True))
    assert path.read_bytes() == original
    assert report["tracks"]["BASELINE"]["current_equity"] == 9990
    assert report["tracks"]["BASELINE"]["peak_equity"] is None
    assert report["tracks"]["BASELINE"]["closed_positions"] == 2
    assert report["tracks"]["CHALLENGER"]["closed_positions"] == 1
    assert report["tracks"]["BASELINE"]["fees"] is None
    ShadowStore(path)
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA quick_check').fetchone()[0] == "ok"
        assert db.execute("SELECT COUNT(*) FROM decision_traces").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM shadow_positions").fetchone()[0] == 3
        assert db.execute("SELECT equity FROM shadow_equity").fetchone()[0] == 9990
        assert db.execute("SELECT peak_equity FROM shadow_equity").fetchone()[0] is None
        assert db.execute("SELECT COUNT(*) FROM position_evaluations").fetchone()[0] == 0
    after = path.read_bytes()
    run = subprocess.run([sys.executable, "-m", "alfred_trader.phase9.performance", "--database", str(path)],
        check=True, capture_output=True, text=True)
    assert json.loads(run.stdout)["tracks"]["BASELINE"]["peak_equity"] is None
    assert path.read_bytes() == after


def test_legacy_equity_writer_keeps_its_five_column_contract_after_migration(tmp_path):
    store = ShadowStore(tmp_path / "legacy-writer.sqlite3")
    assert store.save_equity(track=ShadowTrack.BASELINE, as_of=T,
                             equity=9990, realized_pnl=-10, drawdown=.001)
    assert not store.save_equity(track=ShadowTrack.BASELINE, as_of=T,
                                 equity=9990, realized_pnl=-10, drawdown=.001)
    row, = store.equity(track=ShadowTrack.BASELINE)
    assert row["equity"] == 9990 and row["peak_equity"] is None


def test_closed_restart_same_candle_never_reopens_and_conflict_is_atomic(monkeypatch, tmp_path):
    t1, t2, t3 = T + timedelta(minutes=15), T + timedelta(minutes=30), T + timedelta(minutes=31)
    prices = {T: 100, t1: 100.2, t2: 100.4, t3: 100.4}
    monkeypatch.setattr("alfred_trader.phase9.runner.build_decision_context",
        lambda symbol, point: context(point, prices[point], observed=t2 if point == t3 else point))
    brain = Brain({t1: PositionAction.EXIT_FULL})
    store = ShadowStore(tmp_path / "restart.sqlite3")
    def runner():
        return ShadowTradingRunner(store, exit_brain=brain, exit_model_version=brain.model_version,
            market_data_provider=lambda symbol, point: market(t2 if point == t3 else point, prices[point],
                low=prices[point] - .05, high=prices[point] + .05))
    runner().run_once(as_of=T, symbols=("BTCUSDT",))
    runner().run_once(as_of=t1, symbols=("BTCUSDT",))
    assert all(p.state.is_open and p.pending_exit is not None for p in store.positions())
    runner().run_once(as_of=t2, symbols=("BTCUSDT",))
    assert all(not p.state.is_open for p in store.positions())
    before = store.trace_count()
    runner().run_once(as_of=t3, symbols=("BTCUSDT",))
    assert store.trace_count() == before
    assert len(store.positions()) == 2
    assert len(store.equity()) == 8
    monkeypatch.setattr("alfred_trader.phase9.runner.build_decision_context",
        lambda symbol, point: context(point, 999, observed=t2))
    with pytest.raises(ValueError, match="conflicting"):
        runner().run_once(as_of=t3, symbols=("BTCUSDT",))
    assert store.trace_count() == before and len(store.equity()) == 8


def test_explicit_bundle_dependency_only(monkeypatch, tmp_path):
    from alfred_trader.phase9.dependencies import configured_exit_brain
    monkeypatch.delenv("ALFRED_PHASE9_EXIT_BUNDLE_ID", raising=False)
    assert configured_exit_brain()[1] == "UNAVAILABLE"
    monkeypatch.setenv("ALFRED_PHASE9_EXIT_BUNDLE_ID", "missing-research-bundle")
    monkeypatch.setenv("ALFRED_PHASE9_ARTIFACTS", str(tmp_path))
    brain, version, error = configured_exit_brain()
    assert brain is None and version == "UNAVAILABLE" and "missing" in error
    monkeypatch.setenv("ALFRED_PHASE9_EXIT_BUNDLE_ID", "../unsafe")
    assert configured_exit_brain()[0] is None


def test_production_style_constructor_loads_exact_phase3_exit_and_evaluates(monkeypatch, tmp_path):
    from alfred_trader.ml.registry import ModelRegistry
    root = Path(__file__).resolve().parents[1] / "artifacts" / "phase3"
    bundle_id = ModelRegistry(root / "registry.json").latest("phase3_entry_exit_bundle").model_id
    monkeypatch.setenv("ALFRED_PHASE9_EXIT_BUNDLE_ID", bundle_id)
    monkeypatch.setenv("ALFRED_PHASE9_ARTIFACTS", str(root))
    t1 = T + timedelta(minutes=15)
    prices = {T: 100, t1: 100.2}
    runner, store = setup(monkeypatch, tmp_path, prices=prices,
        markets=lambda symbol, point: market(point, prices[point], low=prices[point] - .05,
                                             high=prices[point] + .05))
    assert runner.exit_brain is not None and runner.exit_version.startswith("exit-xgb-v1-")
    runner.run_once(as_of=T, symbols=("BTCUSDT",))
    assert store.runtime_health()["BASELINE"]["exit_brain"]["status"] == "LOADED_NOT_EVALUATED"
    runner.run_once(as_of=t1, symbols=("BTCUSDT",))
    assert store.runtime_health()["BASELINE"]["exit_brain"]["status"] == "ACTIVE"
    assert all(p.last_exit_evaluation["model_version"] == runner.exit_version for p in store.positions())
    assert all(p.last_exit_evaluation["continuation_probability"] is not None for p in store.positions())


def test_read_only_closed_candle_adapter_never_reads_future(tmp_path):
    path = tmp_path / "historical.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE historical_candles(source TEXT,symbol TEXT,timeframe TEXT,open_time_ms INTEGER,
            close_time_ms INTEGER,open REAL,high REAL,low REAL,close REAL,volume REAL)""")
        for n in range(33):
            at = T + timedelta(minutes=15 * n)
            db.execute("INSERT INTO historical_candles VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("binance_public_spot", "BTCUSDT", "15m", int((at - timedelta(minutes=15)).timestamp() * 1000),
                 int(at.timestamp() * 1000), 100, 101, 99, 100 + n / 10, 10))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    at = T + timedelta(minutes=15 * 31)
    result = closed_market_data(path, "BTCUSDT", at)
    assert len(result.candles) == 32 and result.fetched_at == at
    assert all(candle.close_time <= at for candle in result.candles)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
