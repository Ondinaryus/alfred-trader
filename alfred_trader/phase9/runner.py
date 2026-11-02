"""Restart-safe public-data shadow runner; it has no exchange execution path."""

from __future__ import annotations

import hashlib
import argparse
import math
import os
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from alfred_trader.backtest.costs import apply_execution_costs, calculate_fee
from alfred_trader.backtest.models import CostAssumptions
from alfred_trader.domain import Action, MarketData, MarketSnapshot
from alfred_trader.phase8.inputs import build_unified_snapshot
from alfred_trader.phase8.refresh import refresh_derivatives_features, refresh_market_candles
from alfred_trader.position import PositionAction, PositionState, apply_position_decision, update_position_state
from alfred_trader.position import PositionDecision
from alfred_trader.risk import assess_position_management

from .accounting import cycle_fingerprint, equity_snapshot
from .contracts import (
    DecisionContext, DecisionTrace, ShadowPosition, ShadowTrack, EVIDENCE_FORMAT_VERSION,
)
from .dependencies import configured_exit_brain
from .market import closed_market_data
from .orchestrator import orchestrate_entry, orchestrate_exit
from .store import ShadowStore, _jsonable


def _snapshot_market(intelligence, symbol: str, as_of: datetime) -> MarketSnapshot:
    values = intelligence.market.values
    return MarketSnapshot(
        symbol=symbol,
        price=float(values.get("price") or 0.0),
        technical_score=(65.0 if values.get("trend_state") == "TREND_UP" else
                         35.0 if values.get("trend_state") == "TREND_DOWN" else 50.0),
        derivatives_score=50.0,
        news_score=50.0,
        social_score=50.0,
        volatility=float(values.get("realized_volatility") or 0.0),
        regime=intelligence.regime.overall,
        timestamp=min(intelligence.market.observed_at or as_of, as_of),
        timeframe="15m",
        volume_24h=float(values.get("volume_24h") or 0.0),
        return_1=float(values.get("return_1") or 0.0),
        ema_fast=values.get("ema_fast"), ema_slow=values.get("ema_slow"),
        atr=values.get("atr"), volume_change=float(values.get("volume_state") or 0.0),
        data_source="binance_public_spot",
        candle_count=int(values.get("candle_count") or 0),
        feature_signals=tuple(intelligence.regime.evidence),
    )


def build_decision_context(symbol: str, as_of: datetime) -> DecisionContext:
    point = as_of.astimezone(timezone.utc)
    intelligence = build_unified_snapshot(point, symbol=symbol)
    market = _snapshot_market(intelligence, symbol, point)
    source_fingerprints = {
        "phase8": intelligence.fingerprint,
        "market": ",".join(intelligence.market.provenance),
        "derivatives": ",".join(intelligence.derivatives.provenance),
    }
    return DecisionContext(symbol, point, market, intelligence, source_fingerprints)


def _trace_id(track: ShadowTrack, symbol: str, as_of: datetime, position_id: str | None) -> str:
    raw = f"{track.value}|{symbol}|{as_of.isoformat()}|{position_id or 'ENTRY'}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _exit_trace(context: DecisionContext, track: ShadowTrack, position: ShadowPosition,
                result, at: datetime) -> DecisionTrace:
    return DecisionTrace(
        _trace_id(track, context.symbol, at, position.position_id), at, context.symbol, track,
        context.fingerprint, asdict(result.raw_exit_decision), result.final_shadow_action.value,
        result.reasons, context.intelligence.regime.overall, context.intelligence.disagreements,
        context.intelligence.unknowns,
        {"approved": result.risk_decision_approved, "reasons": result.risk_reasons},
        result.final_shadow_action.value, result.reasons,
        {**context.model_versions, "exit": result.raw_exit_decision.model_version},
        context.source_fingerprints, position.position_id,
    )


def _pending_decision(payload: dict) -> PositionDecision:
    decision = dict(payload)
    decision["action"] = PositionAction(decision["action"])
    decision["timestamp"] = datetime.fromisoformat(decision["timestamp"])
    return PositionDecision(**decision)


class ShadowTradingRunner:
    """Run auditable baseline/challenger decisions and hypothetical fills only."""

    def __init__(self, store: ShadowStore, *, equity: float = 10_000.0,
                 costs: CostAssumptions = CostAssumptions(), exit_brain: Callable | None = None,
                 exit_model_version: str | None = None,
                 market_data_provider: Callable[[str, datetime], MarketData] | None = None,
                 historical_path: str | Path | None = None) -> None:
        if not math.isfinite(equity) or equity <= 0:
            raise ValueError("Shadow starting capital must be positive and finite.")
        self.store = store
        self.initial_equity = equity
        self.costs = costs
        if exit_brain is None:
            self.exit_brain, self.exit_version, self.exit_error = configured_exit_brain()
        else:
            version = exit_model_version or getattr(getattr(exit_brain, "model", None), "model_id", None)
            if not version or version == "UNAVAILABLE":
                raise ValueError("An injected Exit Brain requires an explicit actual model version.")
            self.exit_brain, self.exit_version, self.exit_error = exit_brain, version, None
        path = historical_path or os.environ.get("ALFRED_HISTORICAL_DB", "data/alfred_historical.sqlite3")
        self.market_data_provider = market_data_provider or (lambda symbol, point: closed_market_data(path, symbol, point))

    def run_once(
        self,
        *,
        as_of: datetime,
        symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT"),
        refresh_public_data: bool = False,
        kill_switch_active: bool = False,
    ) -> dict[str, int | bool]:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("Shadow cycle must use a timezone-aware as_of.")
        point = as_of.astimezone(timezone.utc)
        if refresh_public_data:
            refresh_market_candles(as_of=point, symbols=symbols)
            refresh_derivatives_features(as_of=point, symbols=symbols)
        contexts = {symbol: build_decision_context(symbol, point) for symbol in symbols}
        if len(contexts) != len(symbols) or any(ctx.as_of != point or ctx.symbol != symbol for symbol, ctx in contexts.items()):
            raise ValueError("Phase 9 cycle contexts must be unique and point-in-time aligned.")
        contexts = {symbol: replace(ctx, model_versions={**ctx.model_versions, "exit": self.exit_version,
                    "entry": "deterministic-entry-v1"}) for symbol, ctx in contexts.items()}
        cycle_id = cycle_fingerprint(((symbol, ctx.fingerprint) for symbol, ctx in contexts.items()),
                                     starting_capital=self.initial_equity, costs=self.costs, exit_version=self.exit_version,
                                     kill_switch_active=kill_switch_active)
        generated = inserted = vetoes = risk_vetoes = 0
        with self.store.transaction() as db:
            prior = {track: self.store.latest_equity(track, db=db) for track in ShadowTrack}
            if any(row is not None and row["as_of"] >= point.isoformat() for row in prior.values()):
                if all(row is not None and row["as_of"] == point.isoformat() and row["fingerprint"] == cycle_id
                       for row in prior.values()):
                    return {"generated": 0, "inserted": 0, "contextual_vetoes": 0,
                            "risk_vetoes": 0, "restart_safe": True, "authenticated_orders": False}
                raise ValueError("Out-of-order or conflicting Phase 9 cycle; immutable ledger preserved.")
            if any(row is not None and row["starting_capital"] is not None and
                   row["starting_capital"] != self.initial_equity for row in prior.values()):
                raise ValueError("Starting capital differs from the persisted track ledger.")
            positions = {position.position_id: position for position in self.store.positions(db=db)}
            health_errors: dict[ShadowTrack, list[str]] = {track: [] for track in ShadowTrack}
            evaluated: dict[ShadowTrack, datetime | None] = {track: None for track in ShadowTrack}
            decided: dict[ShadowTrack, datetime | None] = {track: None for track in ShadowTrack}
            model_applied = {track: False for track in ShadowTrack}
            past_health = self.store.runtime_health()
            for symbol, context in contexts.items():
                for track in ShadowTrack:
                    open_rows = [p for p in positions.values() if p.track is track and p.state.symbol == symbol and p.state.is_open]
                    if len(open_rows) > 1:
                        raise ValueError("Multiple open shadow positions for one track and symbol.")
                    if open_rows:
                        position = open_rows[0]
                        position, traces, evaluations, error = self._manage(context, position,
                                                                            kill_switch_active=kill_switch_active)
                        if error:
                            health_errors[track].append(error)
                        for trace in traces:
                            generated += 1
                            inserted += int(self.store.save_trace(trace, db=db))
                            decided[track] = trace.timestamp
                        for evaluation in evaluations:
                            self.store.save_evaluation(evaluation, db=db)
                            evaluated[track] = datetime.fromisoformat(str(evaluation["evaluated_at"]))
                            model_applied[track] |= evaluation["model_version"] == self.exit_version and self.exit_brain is not None
                        if traces or evaluations:
                            self.store.save_position(position, db=db)
                            positions[position.position_id] = position
                        continue
                    # A previously closed position cannot be reopened on a candle
                    # that was already evaluated, even if a new minute cycle runs.
                    closed = [p for p in positions.values() if p.track is track and p.state.symbol == symbol]
                    observed_at = context.intelligence.market.observed_at
                    if closed and (observed_at is None or observed_at <= max(
                            p.last_market_observed_at or p.state.last_evaluation_time for p in closed)):
                        continue
                    account = equity_snapshot(track, point, positions.values(), starting_capital=self.initial_equity,
                                              previous_peak=self.initial_equity, fingerprint=cycle_id)
                    result = orchestrate_entry(context, equity=float(account["equity"]), track=track)
                    vetoes += int(result.contextual_decision.value in {"ABSTAIN", "CONTEXT_VETO"})
                    risk_vetoes += int(not result.risk_decision.approved)
                    new_position = None
                    if kill_switch_active and result.final_shadow_decision in {"LONG", "SHORT"}:
                        result = replace(result, final_shadow_decision="WAIT",
                                         final_reasons=(*result.final_reasons, "Kill switch preempts all shadow entries."))
                        risk_vetoes += 1
                    if result.final_shadow_decision in {"LONG", "SHORT"} and result.risk_decision.approved:
                        new_position, rejection = self._open(context, track, result, float(account["available_balance"]),
                                                              _trace_id(track, symbol, point, None))
                        if rejection:
                            result = replace(result, final_shadow_decision="WAIT",
                                             final_reasons=(*result.final_reasons, rejection))
                            risk_vetoes += 1
                    trace = DecisionTrace(
                        _trace_id(track, symbol, point, None), point, symbol, track,
                        context.fingerprint, asdict(result.raw_model_decision),
                        result.contextual_decision.value, result.contextual_reasons,
                        context.intelligence.regime.overall, context.intelligence.disagreements,
                        context.intelligence.unknowns, asdict(result.risk_decision),
                        result.final_shadow_decision, result.final_reasons, context.model_versions,
                        context.source_fingerprints,
                    )
                    generated += 1; inserted += int(self.store.save_trace(trace, db=db))
                    decided[track] = trace.timestamp
                    if new_position is not None:
                        self.store.save_position(new_position, db=db)
                        positions[new_position.position_id] = new_position
            for track in ShadowTrack:
                row = equity_snapshot(track, point, positions.values(), starting_capital=self.initial_equity,
                    previous_peak=float(prior[track]["peak_equity"] or self.initial_equity) if prior[track] else self.initial_equity,
                    fingerprint=cycle_id)
                self.store.save_ledger(row, db=db)
                legacy = any(p.track is track and p.entry_fee is None for p in positions.values())
                past = past_health.get(track.value, {})
                exit_status = ("UNAVAILABLE" if self.exit_brain is None or health_errors[track] else
                               "ACTIVE" if model_applied[track] or past.get("exit_brain", {}).get("status") == "ACTIVE" else
                               "LOADED_NOT_EVALUATED")
                self.store.save_health(track, point, {
                    "entry_brain": {"status": "ACTIVE", "version": "deterministic-entry-v1"},
                    "exit_brain": {"status": exit_status,
                                   "version": self.exit_version if exit_status != "UNAVAILABLE" else None,
                                   "last_error": "; ".join(health_errors[track]) or self.exit_error},
                    "risk_engine": {"status": "ACTIVE", "version": "hard-risk-existing-v1"},
                    "open_positions": row["open_position_count"],
                    "last_decision_at": decided[track].isoformat() if decided[track] else past.get("last_decision_at"),
                    "last_position_evaluation_at": evaluated[track].isoformat() if evaluated[track] else past.get("last_position_evaluation_at"),
                    "last_equity_snapshot_at": point.isoformat(),
                    "accounting": ("LEGACY_INCOMPLETE" if legacy else "DEGRADED" if health_errors[track] or
                                   any(p.track is track and p.state.is_open and
                                       point - p.state.last_evaluation_time > timedelta(hours=2) for p in positions.values())
                                   else "HEALTHY"),
                    "persistence": "HEALTHY",
                }, db=db)
        return {"generated": generated, "inserted": inserted,
                 "contextual_vetoes": vetoes, "risk_vetoes": risk_vetoes,
                 "restart_safe": True, "authenticated_orders": False}

    def _open(self, context: DecisionContext, track: ShadowTrack, result,
              available: float, trace_id: str) -> tuple[ShadowPosition | None, str | None]:
        idea, risk = result.raw_model_decision, result.risk_decision
        price = context.market_snapshot.price
        if price <= 0 or idea.stop is None:
            return None, "No valid price/stop; Risk Engine entry rejected."
        fill = apply_execution_costs(price, direction=idea.action, is_entry=True, assumptions=self.costs)
        per_unit_risk = abs(fill.execution_price - idea.stop)
        if per_unit_risk <= 0 or ((idea.action is Action.LONG and idea.stop >= fill.execution_price) or
                                  (idea.action is Action.SHORT and idea.stop <= fill.execution_price)):
            return None, "Adverse fill invalidates original stop; Risk Engine entry rejected."
        quantity = min(risk.position_notional / fill.execution_price, risk.dollar_risk / per_unit_risk)
        notional = quantity * fill.execution_price
        fee = calculate_fee(notional, assumptions=self.costs)
        if quantity <= 0 or notional / risk.approved_leverage + fee > available + 1e-9:
            return None, "Insufficient free margin/fees for Risk Engine-approved shadow entry."
        dollar_risk = per_unit_risk * quantity
        marked = (price - fill.execution_price) * quantity * (1 if idea.action is Action.LONG else -1)
        state = PositionState(
            trade_id=f"{track.value.lower()}-{trace_id}", symbol=context.symbol,
            direction=idea.action, entry_time=context.as_of, entry_price=fill.execution_price,
            current_price=price, initial_stop=float(idea.stop), current_stop=float(idea.stop),
            targets=idea.targets, initial_confidence=idea.confidence, current_confidence=idea.confidence,
            position_size=quantity, remaining_position_size=quantity, approved_leverage=risk.approved_leverage,
            unrealized_pnl=marked, realized_pnl=-fee, current_r=(-fee + marked) / dollar_risk,
            mfe=0.0, mae=0.0, bars_in_trade=0, original_reasons=idea.reasons,
            current_reasons=result.final_reasons, last_position_action=PositionAction.HOLD,
            last_evaluation_time=context.as_of,
        )
        return ShadowPosition(state.trade_id, track, state, context.fingerprint,
                              context.intelligence.regime.overall, opening_trace_id=trace_id,
                              position_notional=notional, dollar_risk=dollar_risk,
                              entry_fee=fee, exit_fees=0.0,
                              estimated_slippage=fill.slippage_cost_per_unit * quantity,
                              estimated_spread=fill.spread_cost_per_unit * quantity), None

    def _manage(self, context: DecisionContext, position: ShadowPosition, *,
                kill_switch_active: bool = False) -> tuple[ShadowPosition, list, list, str | None]:
        state = position.state
        if kill_switch_active:
            if context.as_of <= state.last_evaluation_time:
                return position, [], [], "Kill switch requires an as_of later than the prior evaluation."
            fresh_mark = (context.intelligence.market.observed_at is not None and
                          context.intelligence.market.observed_at > state.last_evaluation_time and
                          context.intelligence.market.availability.value == "AVAILABLE" and
                          context.market_snapshot.price > 0)
            mark = context.market_snapshot.price if fresh_mark else state.current_price
            at = context.intelligence.market.observed_at if fresh_mark else state.last_evaluation_time
            updated = (update_position_state(state, current_price=mark, high=mark, low=mark, timestamp=at)
                       if fresh_mark else state)
            result = orchestrate_exit(context, updated, kill_switch_active=True)
            execution = apply_execution_costs(mark, direction=state.direction, is_entry=False, assumptions=self.costs)
            applied = apply_position_decision(updated, result.raw_exit_decision,
                execution_price=execution.execution_price, fee_rate=self.costs.taker_fee_rate,
                execution_timestamp=context.as_of)
            issue = None if fresh_mark else "Kill switch closed at last observed mark; fill and PnL are stale estimates."
            evaluation = {
                "evaluation_id": _trace_id(position.track, context.symbol, context.as_of, position.position_id),
                "position_id": position.position_id, "track": position.track.value,
                "evaluated_at": context.as_of.isoformat(), "observation_at": at.isoformat(),
                "trace_id": _trace_id(position.track, context.symbol, context.as_of, position.position_id),
                "model_version": result.raw_exit_decision.model_version, "feature_version": "",
                "confidence": 1.0, "continuation_probability": None, "retracement_probability": None,
                "expected_remaining_return": None, "requested_action": "EMERGENCY_EXIT",
                "applied_action": "EMERGENCY_EXIT", "reason_codes": ("KILL_SWITCH",),
                "reasons": (*result.reasons, issue) if issue else result.reasons,
                "risk_reasons": result.risk_reasons, "fee": applied.fee,
                "estimated_slippage": execution.slippage_cost_per_unit * applied.closed_quantity,
                "fill_price": execution.execution_price,
                "evidence_format_version": EVIDENCE_FORMAT_VERSION,
                "closed_quantity": applied.closed_quantity,
                "realized_pnl_delta": applied.net_pnl,
                "regime": context.intelligence.regime.overall,
                "regime_as_of": context.intelligence.regime.as_of.isoformat(),
            }
            next_position = replace(position, state=applied.state,
                exit_fees=position.exit_fees + applied.fee if position.exit_fees is not None else None,
                estimated_slippage=(position.estimated_slippage + evaluation["estimated_slippage"]
                                    if position.estimated_slippage is not None else None),
                estimated_spread=(position.estimated_spread + execution.spread_cost_per_unit * applied.closed_quantity
                                  if position.estimated_spread is not None else None),
                last_exit_evaluation=evaluation, close_time=context.as_of, close_reason="KILL_SWITCH",
                pending_exit=None)
            return next_position, [_exit_trace(context, position.track, position, result, context.as_of)], [evaluation], issue
        observed = context.intelligence.market.observed_at
        if observed is None or observed <= state.last_evaluation_time:
            return position, [], [], None
        if observed > context.as_of or context.market_snapshot.price <= 0:
            return position, [], [], "Market price/timestamp unavailable for a safe position evaluation."
        issue = None
        data = None
        try:
            data = self.market_data_provider(context.symbol, context.as_of)
            if (not data.candles or data.symbol != context.symbol or
                    data.fetched_at != data.candles[-1].close_time or
                    data.fetched_at != observed or data.fetched_at > context.as_of or
                    any(item.close_time > data.fetched_at for item in data.candles) or
                    not math.isclose(data.candles[-1].close, context.market_snapshot.price, rel_tol=1e-10)):
                raise ValueError("Closed-candle data disagrees with as-of market evidence.")
            bars = [bar for bar in data.candles if bar.close_time > state.last_evaluation_time]
            if not bars or bars[0].close_time - state.last_evaluation_time > timedelta(minutes=30):
                raise ValueError("Unobserved candle gap; adaptive evaluation is not safe.")
        except Exception as exc:
            issue = f"Exit inputs unavailable: {type(exc).__name__}: {exc}"
            # A known, newer close can still trip a hard stop. Do not invent
            # intrabar highs/lows or pass a partial history to the model.
            bars = []

        traces: list[DecisionTrace] = []
        evaluations: list[dict] = []
        if issue:
            mark = context.market_snapshot.price
            hit = (state.direction is Action.LONG and mark <= state.current_stop) or (
                state.direction is Action.SHORT and mark >= state.current_stop)
            if position.pending_exit and not hit:
                return position, [], [], issue + "; pending exit awaits a verified next candle open."
            if not hit and "Unobserved candle gap" in issue:
                return position, [], [], issue
            # On a close-only fallback MFE/MAE can use only the known close.
            bars = [(observed, mark, mark, mark, mark)]
        else:
            bars = [(bar.close_time, bar.open, bar.high, bar.low, bar.close) for bar in bars]
        if position.pending_exit and not issue and context.intelligence.market.availability.value != "AVAILABLE":
            stopped = next((bar for bar in bars if (bar[3] <= state.current_stop if state.direction is Action.LONG
                                                   else bar[2] >= state.current_stop)), None)
            if stopped is None:
                return position, [], [], "Pending adaptive exit cannot fill from STALE market evidence."
            bars = [stopped]  # Hard stop still has priority over stale discretionary fills.
            issue = "Market is STALE; hard stop remains active."
        for at, opened, high, low, close in bars:
            if position.pending_exit and not issue:
                pending = position.pending_exit
                gap_stop = (opened <= state.current_stop if state.direction is Action.LONG else
                            opened >= state.current_stop)
                if gap_stop:
                    # Risk boundary wins before a pending discretionary fill.
                    position = replace(position, pending_exit=None)
                else:
                    decision_at = _pending_decision(pending["decision"])
                    bar_open_time = (next(bar.open_time for bar in data.candles if bar.close_time == at)
                                     if data is not None else at)
                    if bar_open_time < state.last_evaluation_time:
                        raise ValueError("Pending exit cannot execute before its decision.")
                    fill = apply_execution_costs(opened, direction=state.direction, is_entry=False, assumptions=self.costs)
                    application = apply_position_decision(state, decision_at,
                        execution_price=fill.execution_price, fee_rate=self.costs.taker_fee_rate,
                        execution_timestamp=bar_open_time)
                    closed_quantity = application.closed_quantity
                    execution_record = {
                        "evaluation_id": hashlib.sha256(f"fill|{position.position_id}|{at.isoformat()}".encode()).hexdigest(),
                        "position_id": position.position_id, "track": position.track.value,
                        "evaluated_at": bar_open_time.isoformat(), "observation_at": at.isoformat(),
                        "trace_id": pending["trace_id"], "model_version": decision_at.model_version,
                        "feature_version": decision_at.feature_version,
                        "confidence": decision_at.confidence,
                        "continuation_probability": decision_at.continuation_probability,
                        "retracement_probability": decision_at.retracement_probability,
                        "expected_remaining_return": decision_at.expected_remaining_return,
                        "requested_action": decision_at.action.value, "applied_action": decision_at.action.value,
                        "reason_codes": decision_at.reason_codes, "reasons": decision_at.human_readable_reasons,
                        "risk_reasons": ("Risk Engine approved on the preceding closed bar.",),
                        "fee": application.fee, "estimated_slippage": fill.slippage_cost_per_unit * closed_quantity,
                        "fill_price": fill.execution_price,
                        "evidence_format_version": EVIDENCE_FORMAT_VERSION,
                        "closed_quantity": application.closed_quantity,
                        "realized_pnl_delta": application.net_pnl,
                        "regime": context.intelligence.regime.overall,
                        "regime_as_of": context.intelligence.regime.as_of.isoformat(),
                    }
                    evaluations.append(execution_record)
                    position = replace(position, state=application.state, pending_exit=None,
                        exit_fees=position.exit_fees + application.fee if position.exit_fees is not None else None,
                        estimated_slippage=(position.estimated_slippage + execution_record["estimated_slippage"]
                                            if position.estimated_slippage is not None else None),
                        estimated_spread=(position.estimated_spread + fill.spread_cost_per_unit * closed_quantity
                                          if position.estimated_spread is not None else None),
                        last_exit_evaluation=execution_record,
                        close_time=bar_open_time if not application.state.is_open else None,
                        close_reason=decision_at.reason_codes[0] if not application.state.is_open else None,
                        last_market_observed_at=at)
                    state = application.state
                    if not state.is_open:
                        return position, traces, evaluations, issue
            stop_hit = low <= state.current_stop if state.direction is Action.LONG else high >= state.current_stop
            if stop_hit:
                stop_price = (min(state.current_stop, opened) if state.direction is Action.LONG else
                              max(state.current_stop, opened))
                # Same-candle stop-first: never credit favorable excursions that
                # may have occurred after the stop within an ambiguous bar.
                updated = update_position_state(state, current_price=stop_price,
                                                high=max(stop_price, opened), low=min(stop_price, opened), timestamp=at)
            else:
                updated = update_position_state(state, current_price=close, high=high, low=low, timestamp=at)
            if not stop_hit and at != bars[-1][0]:
                state = updated
                continue
            if stop_hit:
                result = orchestrate_exit(context, updated, hard_stop_hit=True)
            else:
                try:
                    if issue or context.intelligence.market.availability.value != "AVAILABLE":
                        reason = issue or "Market evidence is STALE/UNAVAILABLE; adaptive exit cannot run."
                        raise ValueError(reason)
                    result = orchestrate_exit(context, updated, exit_brain=self.exit_brain,
                                              market_data=data, unavailable_reason=self.exit_error)
                except Exception as exc:
                    issue = f"Exit Brain evaluation failed: {type(exc).__name__}: {exc}"
                    result = orchestrate_exit(context, updated, unavailable_reason=issue)
                # Original targets remain a deterministic fallback, never a
                # substitute prediction. The stop was already checked first.
                next_target = (updated.targets[updated.next_target_index]
                               if updated.next_target_index < len(updated.targets) else None)
                touched = next_target is not None and (
                    (updated.direction is Action.LONG and high >= next_target) or
                    (updated.direction is Action.SHORT and low <= next_target))
                if result.final_shadow_action is PositionAction.HOLD and result.raw_exit_decision.action is PositionAction.HOLD and touched:
                    index = updated.next_target_index
                    target = updated.targets[index]
                    final_target = index == len(updated.targets) - 1
                    fraction = (min(updated.position_size / len(updated.targets), updated.remaining_position_size) /
                                updated.remaining_position_size) if not final_target else 1.0
                    # If rounding would fully consume the remainder, use the
                    # validated full-exit action rather than a fake partial.
                    full = final_target or fraction >= 1.0 - 1e-12
                    tp = PositionDecision(PositionAction.EXIT_FULL if full else PositionAction.TAKE_PARTIAL_PROFIT,
                        1.0, 1.0 if full else fraction, None, (f"ORIGINAL_TP{index + 1}",),
                        ("Original Risk Engine target reached; no adaptive prediction substituted.",),
                        at, "original-tp-plan-v1")
                    assessment = assess_position_management(updated, tp)
                    if assessment.approved:
                        result = replace(result, raw_exit_decision=tp, risk_decision_approved=True,
                                         risk_reasons=assessment.reasons, final_shadow_action=tp.action,
                                         reasons=(*tp.human_readable_reasons, *assessment.reasons))
            decision = result.raw_exit_decision
            deferred = (result.final_shadow_action in {PositionAction.EXIT_FULL, PositionAction.REDUCE_POSITION,
                        PositionAction.TAKE_PARTIAL_PROFIT} and self.exit_brain is not None and
                        decision.model_version == self.exit_version)
            queued = ({"decision": _jsonable(asdict(decision)),
                       "trace_id": _trace_id(position.track, context.symbol, at, position.position_id)} if deferred else None)
            if deferred:
                result = replace(result, final_shadow_action=PositionAction.HOLD,
                    reasons=(*result.reasons, "Adaptive fill queued for next observed candle open; no same-close fill."))
            effective = updated
            fees = slip = spread = 0.0
            # All non-fill branches below leave quantity and realized PnL unchanged.
            closed_quantity = realized_pnl_delta = 0.0
            fill_price = None
            if result.final_shadow_action in {PositionAction.EMERGENCY_EXIT, PositionAction.EXIT_FULL,
                    PositionAction.REDUCE_POSITION, PositionAction.TAKE_PARTIAL_PROFIT}:
                target_price = target if decision.model_version == "original-tp-plan-v1" else updated.current_price
                execution = apply_execution_costs(target_price, direction=state.direction,
                                                  is_entry=False, assumptions=self.costs)
                applied = apply_position_decision(updated, decision, execution_price=execution.execution_price,
                                                  fee_rate=self.costs.taker_fee_rate)
                effective = applied.state
                closed_quantity = applied.closed_quantity
                realized_pnl_delta = applied.net_pnl
                fill_price = execution.execution_price
                fees = applied.fee
                slip = execution.slippage_cost_per_unit * applied.closed_quantity
                spread = execution.spread_cost_per_unit * applied.closed_quantity
                if decision.model_version == "original-tp-plan-v1":
                    remainder_mark = (updated.current_price - effective.entry_price) * effective.remaining_position_size * (
                        1 if effective.direction is Action.LONG else -1)
                    effective = replace(effective, next_target_index=updated.next_target_index + 1,
                                        current_price=updated.current_price if effective.is_open else effective.current_price,
                                        unrealized_pnl=remainder_mark,
                                        current_r=(effective.realized_pnl + remainder_mark) / effective.initial_dollar_risk)
            elif result.final_shadow_action in {PositionAction.MOVE_STOP, PositionAction.TRAIL_STOP}:
                effective = apply_position_decision(updated, decision).state
            else:
                effective = replace(updated, last_position_action=PositionAction.HOLD, current_reasons=result.reasons)
            evaluation = {
                "evaluation_id": _trace_id(position.track, context.symbol, at, position.position_id),
                "position_id": position.position_id, "track": position.track.value,
                "evaluated_at": at.isoformat(), "trace_id": _trace_id(position.track, context.symbol, at, position.position_id),
                "model_version": decision.model_version, "feature_version": decision.feature_version,
                "confidence": decision.confidence, "continuation_probability": decision.continuation_probability,
                "retracement_probability": decision.retracement_probability,
                "expected_remaining_return": decision.expected_remaining_return,
                "requested_action": decision.action.value,
                "applied_action": "PENDING_NEXT_BAR" if deferred else result.final_shadow_action.value,
                "reason_codes": decision.reason_codes, "reasons": result.reasons,
                "risk_reasons": result.risk_reasons, "fee": fees, "estimated_slippage": slip,
                "fill_price": fill_price,
                "evidence_format_version": EVIDENCE_FORMAT_VERSION,
                "closed_quantity": closed_quantity,
                "realized_pnl_delta": realized_pnl_delta,
                "regime": context.intelligence.regime.overall,
                "regime_as_of": context.intelligence.regime.as_of.isoformat(),
            }
            trace = _exit_trace(context, position.track, position, result, at)
            traces.append(trace); evaluations.append(evaluation)
            prior_regimes = position.regime_transitions
            regime = context.intelligence.regime.overall
            if regime != position.regime_at_entry and (not prior_regimes or regime != prior_regimes[-1]):
                prior_regimes = (*prior_regimes, regime)
            position = replace(position, state=effective, regime_transitions=prior_regimes,
                exit_fees=(position.exit_fees + fees) if position.exit_fees is not None else None,
                estimated_slippage=(position.estimated_slippage + slip) if position.estimated_slippage is not None else None,
                estimated_spread=(position.estimated_spread + spread) if position.estimated_spread is not None else None,
                last_exit_evaluation=evaluation, close_time=at if not effective.is_open else None,
                close_reason=decision.reason_codes[0] if not effective.is_open else None,
                pending_exit=queued, last_market_observed_at=at)
            state = effective
            if not state.is_open:
                break
        return position, traces, evaluations, issue


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one public-data ALFRED shadow cycle.")
    parser.add_argument("--database", default="data/phase9_shadow.sqlite3")
    parser.add_argument("--symbol", action="append", dest="symbols")
    parser.add_argument("--as-of", help="UTC ISO timestamp; defaults to current UTC")
    parser.add_argument("--refresh", action="store_true", help="Fetch bounded public read-only inputs")
    args = parser.parse_args()
    point = datetime.now(timezone.utc) if args.as_of is None else datetime.fromisoformat(args.as_of.replace("Z", "+00:00"))
    result = ShadowTradingRunner(ShadowStore(args.database)).run_once(
        as_of=point, symbols=tuple(args.symbols or ("BTCUSDT", "ETHUSDT", "SOLUSDT")),
        refresh_public_data=args.refresh,
    )
    print(result)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
