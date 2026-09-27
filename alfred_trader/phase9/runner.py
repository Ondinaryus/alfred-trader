"""Restart-safe public-data shadow runner; it has no exchange execution path."""

from __future__ import annotations

import hashlib
import argparse
from dataclasses import asdict, replace
from datetime import datetime, timezone
from typing import Any, Callable

from alfred_trader.decision import make_trade_idea
from alfred_trader.backtest.models import CostAssumptions
from alfred_trader.domain import Action, MarketSnapshot
from alfred_trader.phase8.inputs import build_unified_snapshot
from alfred_trader.phase8.refresh import refresh_derivatives_features, refresh_market_candles
from alfred_trader.position import PositionAction, PositionState, apply_position_decision, update_position_state

from .contracts import (
    DecisionContext, DecisionTrace, ShadowPosition, ShadowTrack,
)
from .orchestrator import orchestrate_entry, orchestrate_exit
from .store import ShadowStore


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


class ShadowTradingRunner:
    """Run auditable baseline/challenger decisions and hypothetical fills only."""

    def __init__(self, store: ShadowStore | None = None, *, equity: float = 10_000.0,
                 costs: CostAssumptions = CostAssumptions()) -> None:
        self.store = store or ShadowStore()
        self.initial_equity = equity
        self.costs = costs

    def run_once(
        self,
        *,
        as_of: datetime,
        symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT"),
        refresh_public_data: bool = False,
    ) -> dict[str, int | bool]:
        point = as_of.astimezone(timezone.utc)
        if refresh_public_data:
            refresh_market_candles(as_of=point, symbols=symbols)
            refresh_derivatives_features(as_of=point, symbols=symbols)
        generated = inserted = vetoes = risk_vetoes = 0
        for symbol in symbols:
            context = build_decision_context(symbol, point)
            for track in (ShadowTrack.BASELINE, ShadowTrack.CHALLENGER):
                open_positions = [p for p in self.store.positions(track=track) if p.state.is_open and p.state.symbol == symbol]
                if open_positions:
                    for position in open_positions:
                        if point <= position.state.last_evaluation_time:
                            continue
                        updated = update_position_state(
                            position.state, current_price=context.market_snapshot.price,
                            high=context.market_snapshot.price, low=context.market_snapshot.price,
                            timestamp=point,
                        )
                        result = orchestrate_exit(context, updated)
                        trace = DecisionTrace(
                            _trace_id(track, symbol, point, position.position_id), point, symbol, track,
                            context.fingerprint, asdict(result.raw_exit_decision),
                            result.final_shadow_action.value, result.reasons,
                            context.intelligence.regime.overall, context.intelligence.disagreements,
                            context.intelligence.unknowns,
                            {"approved": result.risk_decision_approved, "reasons": result.risk_reasons},
                            result.final_shadow_action.value, result.reasons,
                            context.model_versions, context.source_fingerprints, position.position_id,
                        )
                        generated += 1; inserted += int(self.store.save_trace(trace))
                        applied = updated
                        if result.risk_decision_approved and result.final_shadow_action is not PositionAction.HOLD:
                            applied = apply_position_decision(
                                updated, result.raw_exit_decision,
                                execution_price=context.market_snapshot.price,
                                fee_rate=self.costs.taker_fee_rate,
                            ).state
                        self.store.save_position(replace(position, state=applied,
                            regime_transitions=position.regime_transitions + ((context.intelligence.regime.overall,) if context.intelligence.regime.overall != position.regime_at_entry else ())))
                    continue
                result = orchestrate_entry(context, equity=self.initial_equity, track=track)
                trace = DecisionTrace(
                    _trace_id(track, symbol, point, None), point, symbol, track,
                    context.fingerprint, asdict(result.raw_model_decision),
                    result.contextual_decision.value, result.contextual_reasons,
                    context.intelligence.regime.overall, context.intelligence.disagreements,
                    context.intelligence.unknowns,
                    asdict(result.risk_decision), result.final_shadow_decision,
                    result.final_reasons, context.model_versions, context.source_fingerprints,
                )
                generated += 1; inserted += int(self.store.save_trace(trace))
                vetoes += int(result.contextual_decision.value in {"ABSTAIN", "CONTEXT_VETO"})
                risk_vetoes += int(not result.risk_decision.approved)
                if result.final_shadow_decision in {Action.LONG.value, Action.SHORT.value} and result.risk_decision.approved:
                    idea = result.raw_model_decision; price = context.market_snapshot.price
                    fill = price * (1.0 + self.costs.slippage_bps / 10_000.0 * (1 if idea.action is Action.LONG else -1))
                    entry_fee = result.risk_decision.position_notional * self.costs.taker_fee_rate
                    state = PositionState(
                        trade_id=f"{track.value.lower()}-{trace.trace_id[:12]}", symbol=symbol,
                        direction=idea.action, entry_time=point, entry_price=fill,
                        current_price=fill, initial_stop=float(idea.stop), current_stop=float(idea.stop),
                        targets=idea.targets, initial_confidence=idea.confidence,
                        current_confidence=idea.confidence, position_size=result.risk_decision.position_notional / price,
                        remaining_position_size=result.risk_decision.position_notional / price,
                        approved_leverage=result.risk_decision.approved_leverage,
                        unrealized_pnl=0.0, realized_pnl=-entry_fee,
                        current_r=-entry_fee / max(1e-12, result.risk_decision.dollar_risk), mfe=0.0, mae=0.0,
                        bars_in_trade=0, original_reasons=idea.reasons,
                        current_reasons=result.final_reasons, last_position_action=PositionAction.HOLD,
                        last_evaluation_time=point,
                    )
                    self.store.save_position(ShadowPosition(
                        state.trade_id, track, state, context.fingerprint,
                        context.intelligence.regime.overall,
                    ))
        return {"generated": generated, "inserted": inserted,
                "contextual_vetoes": vetoes, "risk_vetoes": risk_vetoes,
                "restart_safe": True, "authenticated_orders": False}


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
