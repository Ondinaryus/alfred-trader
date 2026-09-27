from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.domain import Action, MarketSnapshot, TradeIdea
from alfred_trader.phase8.contracts import (
    Availability, ComponentSnapshot, DimensionState, RegimeSnapshot,
    UnifiedIntelligenceSnapshot,
)
from alfred_trader.phase9.contracts import (
    ContextualAction, DecisionContext, DecisionTrace, ShadowTrack,
)
from alfred_trader.phase9.orchestrator import orchestrate_entry, orchestrate_exit
from alfred_trader.phase9.runner import ShadowTradingRunner
from alfred_trader.phase9.store import ShadowStore
from alfred_trader.phase9.research import compare_traces
from alfred_trader.position import PositionAction, PositionDecision, PositionState, apply_position_decision

UTC = timezone.utc
T0 = datetime(2026, 9, 27, 12, tzinfo=UTC)


def context(*, unknowns=(), availability=Availability.AVAILABLE, volatility=DimensionState.LOW, disagreements=()):
    components = []
    for domain in ("market", "derivatives", "news_events", "macro", "on_chain", "narrative", "token_discovery"):
        components.append(ComponentSnapshot(
            domain, T0, availability, 0, T0, T0, (f"{domain}-source",),
            {"price": 100.0, "candle_count": 40, "realized_volatility": 0.01,
             "trend_state": "RANGE", "return_1": 0.0}, tuple(unknowns), "TEST", 1.0,
        ))
    regime = RegimeSnapshot(
        T0, DimensionState.RANGE, volatility, DimensionState.HEALTHY,
        DimensionState.NEUTRAL, DimensionState.NORMAL, "RANGE_LOW_VOL", 1.0,
        "test", ("test evidence",), (), (),
    )
    intelligence = UnifiedIntelligenceSnapshot(
        T0, *components, regime, tuple(disagreements), tuple(unknowns),
        {item.domain: item.availability for item in components},
    )
    market = MarketSnapshot(
        "BTCUSDT", 100.0, 70.0, 50.0, 50.0, 50.0, 0.01,
        timestamp=T0, timeframe="15m", candle_count=40, data_source="TEST",
    )
    return DecisionContext("BTCUSDT", T0, market, intelligence, {"test": "fingerprint"})


def test_context_rejects_future_market_data():
    with pytest.raises(ValueError, match="future"):
        DecisionContext("BTCUSDT", T0, replace(context().market_snapshot, timestamp=T0 + timedelta(seconds=1)), context().intelligence, {})


def test_unknown_inputs_abstain_without_directional_substitution():
    result = orchestrate_entry(context(unknowns=("funding",)), equity=10_000)
    assert result.raw_model_decision.action is Action.LONG
    assert result.contextual_decision is ContextualAction.ABSTAIN
    assert result.final_shadow_decision == Action.WAIT.value


def test_baseline_challenger_isolation_and_contextual_veto():
    baseline = orchestrate_entry(context(unknowns=("funding",)), equity=10_000, track=ShadowTrack.BASELINE)
    challenger = orchestrate_entry(context(unknowns=("funding",)), equity=10_000, track=ShadowTrack.CHALLENGER)
    assert baseline.contextual_decision is ContextualAction.ALLOW
    assert baseline.final_shadow_decision == Action.LONG.value
    assert challenger.contextual_decision is ContextualAction.ABSTAIN
    assert challenger.final_shadow_decision == Action.WAIT.value
    assert baseline.raw_model_decision == challenger.raw_model_decision


def test_contextual_veto_and_risk_reduce_are_explicit():
    veto = orchestrate_entry(context(volatility=DimensionState.EXTREME), equity=10_000)
    reduced = orchestrate_entry(context(disagreements=("price/flow conflict",)), equity=10_000)
    assert veto.contextual_decision is ContextualAction.CONTEXT_VETO
    assert veto.final_shadow_decision == Action.WAIT.value
    assert reduced.contextual_decision is ContextualAction.RISK_REDUCE
    assert reduced.risk_decision.account_risk_pct == pytest.approx(.0025)


def _position() -> PositionState:
    return PositionState(
        "p1", "BTCUSDT", Action.LONG, T0 - timedelta(minutes=1), 100, 99,
        95, 95, (105, 110), .8, .8, 10, 10, 3, 0, 0, 0, 0, 0, 0, (), (),
        PositionAction.HOLD, T0 - timedelta(minutes=1),
    )


def test_hard_stop_precedes_exit_brain_and_risk():
    state = replace(_position(), current_price=94)
    result = orchestrate_exit(context(), state)
    assert result.final_shadow_action is PositionAction.EMERGENCY_EXIT
    assert result.raw_exit_decision.reason_codes == ("HARD_STOP",)


def test_trace_is_immutable_and_store_is_restart_idempotent(tmp_path):
    trace = DecisionTrace(
        "trace-1", T0, "BTCUSDT", ShadowTrack.CHALLENGER, "ctx", {"action": "WAIT"},
        "ABSTAIN", ("unknown",), "RANGE_LOW_VOL", (), ("funding",),
        {"approved": True}, "WAIT", ("unknown",), {"entry": "v1"}, {"source": "f"},
    )
    store = ShadowStore(tmp_path / "shadow.sqlite3")
    assert store.save_trace(trace)
    assert not store.save_trace(trace)
    assert store.trace_count() == 1
    with pytest.raises(ValueError, match="immutable"):
        store.save_trace(replace(trace, final_shadow_action="LONG"))


def test_runner_generates_both_tracks_and_replay_does_not_duplicate(monkeypatch, tmp_path):
    ctx = context(unknowns=("funding",))
    monkeypatch.setattr("alfred_trader.phase9.runner.build_decision_context", lambda symbol, as_of: ctx)
    store = ShadowStore(tmp_path / "shadow.sqlite3")
    runner = ShadowTradingRunner(store)
    first = runner.run_once(as_of=T0, symbols=("BTCUSDT",))
    second = runner.run_once(as_of=T0, symbols=("BTCUSDT",))
    assert first["generated"] == 2 and first["inserted"] == 2
    assert second["inserted"] == 0
    assert store.trace_count() == 2
    assert first["authenticated_orders"] is False


def test_partial_exit_reduces_exposure_and_applies_fee_cost():
    state = replace(_position(), current_price=104, last_evaluation_time=T0)
    decision = PositionDecision(
        PositionAction.TAKE_PARTIAL_PROFIT, .8, .5, None, ("TP1",),
        ("Take half at TP1.",), T0 + timedelta(seconds=1), "exit-test-v1",
    )
    applied = apply_position_decision(state, decision, execution_price=104, fee_rate=.001)
    assert applied.state.remaining_position_size == pytest.approx(5)
    assert applied.fee > 0
    assert applied.net_pnl < applied.gross_pnl


def test_comparison_metrics_are_separate_and_descriptive():
    traces = [
        {"track": "BASELINE", "final_shadow_action": "LONG", "contextual_decision": "ALLOW", "regime": "RANGE_LOW_VOL", "risk_decision": {"approved": True}},
        {"track": "CHALLENGER", "final_shadow_action": "WAIT", "contextual_decision": "ABSTAIN", "regime": "RANGE_LOW_VOL", "risk_decision": {"approved": True}},
    ]
    metrics = compare_traces(traces)
    assert metrics[0].trades == 1
    assert metrics[1].abstentions == 1
    assert "statistical significance" in metrics[0].note


def test_phase9_runner_has_no_authenticated_order_or_wallet_path():
    from pathlib import Path
    source = Path("alfred_trader/phase9/runner.py").read_text(encoding="utf-8").lower()
    assert "create_order" not in source
    assert "api_key" not in source
    assert "withdraw" not in source
