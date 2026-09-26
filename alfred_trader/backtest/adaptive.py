"""Chronological adaptive-position backtester for Challengers B and C.

Baseline A continues to use :class:`BacktestEngine` unchanged. This engine
reuses its candle validation, entry execution, costs, accounting, metrics, and
Risk Engine while adding a separately injectable Position Brain.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Callable, Sequence

from ..decision import make_trade_idea
from ..domain import Action, Candle, MarketData, MarketSnapshot, RiskDecision, TradeIdea
from ..features import MINIMUM_CANDLES, build_market_snapshot
from ..position import (
    PositionAction,
    PositionDecision,
    PositionRiskAssessment,
    PositionState,
    apply_position_decision,
    update_position_state,
)
from ..risk import assess_position_management, assess_risk
from .engine import (
    _FEATURE_LOOKBACK_BARS,
    _TIMEFRAME_SECONDS,
    BacktestDataError,
    BacktestEngine,
    DecisionMaker,
    RiskAssessor,
    SnapshotBuilder,
    _OpenPosition,
    _PendingOrder,
)
from .metrics import annotate_exit_efficiency, calculate_backtest_metrics, calculate_benchmark
from .models import (
    CHALLENGER_B_VERSION,
    CHALLENGER_C_VERSION,
    BacktestConfig,
    BacktestEvent,
    BacktestResult,
    BacktestTrade,
    EquityPoint,
    IntegrityReport,
)


PositionManager = Callable[
    [PositionState, MarketData, MarketSnapshot], PositionDecision
]
PositionRiskAssessor = Callable[..., PositionRiskAssessment]


@dataclass
class _PendingPositionAction:
    decision: PositionDecision
    execution_index: int


class AdaptiveBacktestEngine(BacktestEngine):
    """Point-in-time adaptive simulator with delayed, costed management fills."""

    def __init__(
        self,
        config: BacktestConfig,
        *,
        position_manager: PositionManager,
        strategy_variant: str,
        funding_model=None,
        snapshot_builder: SnapshotBuilder = build_market_snapshot,
        decision_maker: DecisionMaker = make_trade_idea,
        risk_assessor: RiskAssessor = assess_risk,
        position_risk_assessor: PositionRiskAssessor = assess_position_management,
    ) -> None:
        if strategy_variant not in (CHALLENGER_B_VERSION, CHALLENGER_C_VERSION):
            raise ValueError("Adaptive engine variant must be Challenger B or C.")
        super().__init__(
            config,
            funding_model=funding_model,
            snapshot_builder=snapshot_builder,
            decision_maker=decision_maker,
            risk_assessor=risk_assessor,
        )
        self.position_manager = position_manager
        self.position_risk_assessor = position_risk_assessor
        self.strategy_variant = strategy_variant

    def run(
        self,
        candles: Sequence[Candle],
        *,
        source: str = "Binance public historical candles",
    ) -> BacktestResult:
        if self.config.market_type != "SPOT":
            raise BacktestDataError(
                "PERPETUAL adaptive runs require the derivatives-aware engine; "
                "spot data is never substituted."
            )
        series = self._prepare_candles(candles)
        minimum = max(self.config.warmup_bars, MINIMUM_CANDLES)
        required = minimum + self.config.execution_delay_bars
        if len(series) < required:
            raise BacktestDataError(f"At least {required} candles are required for this backtest.")

        equity = self.config.starting_equity
        peak_equity = equity
        cumulative_fees = 0.0
        cumulative_slippage = 0.0
        pending_entry: _PendingOrder | None = None
        pending_action: _PendingPositionAction | None = None
        position: _OpenPosition | None = None
        cooldown_until: datetime | None = None
        trades: list[BacktestTrade] = []
        events: list[BacktestEvent] = []
        equity_curve: list[EquityPoint] = []

        for index, candle in enumerate(series):
            if pending_entry is not None and pending_entry.fill_index == index:
                if pending_entry.idea.signal_expiry is not None and (
                    candle.open_time >= pending_entry.idea.signal_expiry
                ):
                    events.append(
                        BacktestEvent(
                            candle.open_time,
                            "ORDER_EXPIRED",
                            "Pending signal expired before its delayed fill.",
                        )
                    )
                else:
                    position = self._try_open_position(
                        pending_entry,
                        candle,
                        equity=equity,
                        peak_equity=peak_equity,
                        trade_number=len(trades) + 1,
                        events=events,
                    )
                    if position is not None:
                        position.position_state = self._initial_state(position)
                pending_entry = None

            # A gap through the existing hard stop preempts a queued model action.
            if position is not None and self._gap_stop_hit(position, candle.open):
                equity, completed = self._close_remaining(
                    position,
                    theoretical_price=candle.open,
                    timestamp=candle.open_time,
                    reason="HARD_STOP_GAP",
                    equity=equity,
                )
                self._record_completed(completed, trades, events)
                cumulative_fees += completed.fees
                cumulative_slippage += completed.slippage_cost
                peak_equity = max(peak_equity, equity)
                position = None
                pending_action = None

            if (
                position is not None
                and pending_action is not None
                and pending_action.execution_index == index
            ):
                position, completed = self._execute_management_action(
                    position, pending_action.decision, candle, equity, events
                )
                pending_action = None
                if completed is not None:
                    equity = completed.equity_after
                    self._record_completed(completed, trades, events)
                    cumulative_fees += completed.fees
                    cumulative_slippage += completed.slippage_cost
                    peak_equity = max(peak_equity, equity)

            # Original signal expiry is subordinate to an already-approved Exit Brain action.
            if (
                position is not None
                and position.idea.signal_expiry is not None
                and candle.open_time >= position.idea.signal_expiry
            ):
                equity, completed = self._close_remaining(
                    position,
                    theoretical_price=candle.open,
                    timestamp=candle.open_time,
                    reason="SIGNAL_EXPIRY",
                    equity=equity,
                )
                self._record_completed(completed, trades, events)
                cumulative_fees += completed.fees
                cumulative_slippage += completed.slippage_cost
                peak_equity = max(peak_equity, equity)
                position = None
                pending_action = None

            if position is not None:
                position, completed = self._process_hard_stop(position, candle, equity)
                if completed is not None:
                    equity = completed.equity_after
                    self._record_completed(completed, trades, events)
                    cumulative_fees += completed.fees
                    cumulative_slippage += completed.slippage_cost
                    peak_equity = max(peak_equity, equity)
                    pending_action = None

            is_last_bar = index == len(series) - 1
            if position is not None:
                if is_last_bar:
                    equity, completed = self._close_remaining(
                        position,
                        theoretical_price=candle.close,
                        timestamp=candle.close_time,
                        reason="END_OF_DATA",
                        equity=equity,
                    )
                    self._record_completed(completed, trades, events)
                    cumulative_fees += completed.fees
                    cumulative_slippage += completed.slippage_cost
                    peak_equity = max(peak_equity, equity)
                    position = None
                    pending_action = None
                else:
                    data = self._point_in_time_data_for_index(series, index, source)
                    snapshot = self.snapshot_builder(data)
                    position = self._update_state_at_close(position, candle)
                    state = position.position_state
                    assert state is not None
                    if pending_action is None:
                        decision = self.position_manager(state, data, snapshot)
                        if decision.timestamp != candle.close_time:
                            raise BacktestDataError(
                                "Position decision timestamp must equal the latest known close."
                            )
                        risk_check = self.position_risk_assessor(state, decision)
                        position.position_actions.append(decision.action.value)
                        position.model_versions.add(decision.model_version)
                        events.append(
                            BacktestEvent(
                                candle.close_time,
                                "POSITION_EVALUATED",
                                f"Exit Brain requested {decision.action.value}.",
                                {
                                    "trade_id": position.trade_id,
                                    "model_version": decision.model_version,
                                    "continuation_probability": decision.continuation_probability,
                                    "retracement_probability": decision.retracement_probability,
                                    "expected_remaining_return": decision.expected_remaining_return,
                                    "reasons": decision.human_readable_reasons,
                                },
                            )
                        )
                        if not risk_check.approved:
                            position.risk_engine_veto_count += 1
                            events.append(
                                BacktestEvent(
                                    candle.close_time,
                                    "POSITION_RISK_VETO",
                                    "Risk Engine vetoed the Exit Brain action.",
                                    {"reasons": risk_check.reasons},
                                )
                            )
                        elif decision.action == PositionAction.HOLD:
                            position.position_state = apply_position_decision(
                                state, decision
                            ).state
                        else:
                            execution_index = index + self.config.execution_delay_bars
                            if execution_index < len(series):
                                pending_action = _PendingPositionAction(
                                    decision, execution_index
                                )

            # Only after position management may a new entry be considered.
            if (
                not is_last_bar
                and index + 1 >= minimum
                and position is None
                and pending_entry is None
                and (cooldown_until is None or candle.close_time >= cooldown_until)
            ):
                data = self._point_in_time_data_for_index(series, index, source)
                snapshot = self.snapshot_builder(data)
                if snapshot.timestamp != candle.close_time:
                    raise BacktestDataError(
                        "Snapshot timestamp must equal the latest available candle close."
                    )
                idea = self.decision_maker(snapshot)
                if idea.action != Action.WAIT:
                    effective_peak = max(peak_equity, equity)
                    drawdown = (effective_peak - equity) / effective_peak
                    provisional_risk = self.risk_assessor(
                        idea,
                        equity=equity,
                        requested_risk_pct=self.config.risk_per_trade,
                        volatility=snapshot.volatility,
                        current_drawdown=drawdown,
                        hard_max_leverage=self.config.hard_max_leverage,
                    )
                    if provisional_risk.approved:
                        fill_index = index + self.config.execution_delay_bars
                        if fill_index < len(series):
                            pending_entry = _PendingOrder(
                                idea,
                                candle.close_time,
                                fill_index,
                                snapshot.volatility,
                            )
                            cooldown_until = idea.signal_expiry or (
                                candle.close_time
                                + timedelta(seconds=_TIMEFRAME_SECONDS[self.config.timeframe])
                            )
                            events.append(
                                BacktestEvent(
                                    candle.close_time,
                                    "SIGNAL",
                                    f"{idea.action.value} queued for a later candle open.",
                                    {"fill_index": fill_index, "confidence": idea.confidence},
                                )
                            )
                    else:
                        events.append(
                            BacktestEvent(
                                candle.close_time,
                                "RISK_REJECTED",
                                "Risk Engine rejected the signal.",
                                {"reasons": provisional_risk.reasons},
                            )
                        )

            peak_equity = max(peak_equity, equity)
            drawdown = (peak_equity - equity) / peak_equity
            equity_curve.append(
                EquityPoint(
                    timestamp=candle.close_time,
                    equity=equity,
                    peak_equity=peak_equity,
                    drawdown=drawdown,
                    realized_pnl=equity - self.config.starting_equity,
                    fees=cumulative_fees,
                    slippage_cost=cumulative_slippage,
                    trade_count=len(trades),
                )
            )

        trades = list(annotate_exit_efficiency(trades, series))
        metrics = calculate_backtest_metrics(
            trades,
            equity_curve,
            starting_equity=self.config.starting_equity,
            timeframe=self.config.timeframe,
        )
        model_versions = tuple(
            sorted({version for trade in trades for version in trade.model_versions})
        )
        integrity = IntegrityReport(
            funding=self.funding_model.status,
            limitations=IntegrityReport().limitations
            + (
                "Adaptive exits use only closed-bar features and execute after the configured delay.",
                "Original targets are reference features in adaptive mode, not mandatory resting exits.",
                "Exit efficiency is calculated post-trade and never enters a decision.",
                "Risk drawdown and the reported equity curve use realized equity.",
            ),
        )
        result = BacktestResult(
            config=self.config,
            trades=tuple(trades),
            equity_curve=tuple(equity_curve),
            metrics=metrics,
            benchmark=calculate_benchmark(series),
            integrity=integrity,
            events=tuple(events),
            strategy_variant=self.strategy_variant,
            model_versions=model_versions,
        )
        self._assert_result_invariants(result)
        return result

    def _initial_state(self, position: _OpenPosition) -> PositionState:
        stop = position.current_stop
        if stop is None:
            raise BacktestDataError("Adaptive position opened without a stop.")
        return PositionState(
            trade_id=position.trade_id,
            symbol=position.idea.symbol,
            direction=position.idea.action,
            entry_time=position.entry_timestamp,
            entry_price=position.execution_entry_price,
            current_price=position.execution_entry_price,
            initial_stop=stop,
            current_stop=stop,
            targets=position.idea.targets,
            initial_confidence=position.idea.confidence,
            current_confidence=position.idea.confidence,
            position_size=position.initial_quantity,
            remaining_position_size=position.remaining_quantity,
            approved_leverage=position.risk.approved_leverage,
            unrealized_pnl=0.0,
            realized_pnl=-position.entry_fee,
            current_r=(
                -position.entry_fee / position.risk.dollar_risk
                if position.risk.dollar_risk > 0
                else 0.0
            ),
            mfe=0.0,
            mae=0.0,
            bars_in_trade=0,
            original_reasons=position.idea.reasons,
            current_reasons=position.idea.reasons,
            last_position_action=PositionAction.HOLD,
            last_evaluation_time=position.entry_timestamp,
        )

    def _point_in_time_data_for_index(
        self, series: Sequence[Candle], index: int, source: str
    ) -> MarketData:
        view = series[max(0, index + 1 - _FEATURE_LOOKBACK_BARS) : index + 1]
        return self._point_in_time_market_data(view, source=source)

    @staticmethod
    def _record_completed(
        trade: BacktestTrade,
        trades: list[BacktestTrade],
        events: list[BacktestEvent],
    ) -> None:
        trades.append(trade)
        events.append(
            BacktestEvent(
                trade.exit_timestamp or trade.entry_timestamp,
                "POSITION_CLOSED",
                f"Trade {trade.id} closed: {trade.exit_reason}.",
                {"net_pnl": trade.net_pnl},
            )
        )

    @staticmethod
    def _gap_stop_hit(position: _OpenPosition, open_price: float) -> bool:
        stop = position.current_stop
        if stop is None:
            raise BacktestDataError("Adaptive position has no current stop.")
        return (
            open_price <= stop
            if position.idea.action == Action.LONG
            else open_price >= stop
        )

    def _process_hard_stop(
        self, position: _OpenPosition, candle: Candle, equity: float
    ) -> tuple[_OpenPosition | None, BacktestTrade | None]:
        stop = position.current_stop
        if stop is None:
            raise BacktestDataError("Adaptive position has no current stop.")
        direction = position.idea.action
        hit = candle.low <= stop if direction == Action.LONG else candle.high >= stop
        if not hit:
            return position, None
        theoretical = min(stop, candle.open) if direction == Action.LONG else max(stop, candle.open)
        multiplier = 1.0 if direction == Action.LONG else -1.0
        reachable_adverse = multiplier * (
            theoretical - position.execution_entry_price
        ) * position.initial_quantity
        position.mae = min(position.mae, reachable_adverse, 0.0)
        _, trade = self._close_remaining(
            position,
            theoretical_price=theoretical,
            timestamp=candle.close_time,
            reason="HARD_STOP",
            equity=equity,
        )
        return None, trade

    def _update_state_at_close(
        self, position: _OpenPosition, candle: Candle
    ) -> _OpenPosition:
        state = position.position_state
        if state is None:
            raise BacktestDataError("Adaptive position is missing PositionState.")
        state = update_position_state(
            state,
            current_price=candle.close,
            high=candle.high,
            low=candle.low,
            timestamp=candle.close_time,
        )
        position.position_state = state
        position.mfe = state.mfe
        position.mae = state.mae
        return position

    def _execute_management_action(
        self,
        position: _OpenPosition,
        decision: PositionDecision,
        candle: Candle,
        equity: float,
        events: list[BacktestEvent],
    ) -> tuple[_OpenPosition | None, BacktestTrade | None]:
        state = position.position_state
        if state is None:
            raise BacktestDataError("Adaptive position is missing PositionState.")
        position.model_versions.add(decision.model_version)
        if decision.action in (PositionAction.MOVE_STOP, PositionAction.TRAIL_STOP):
            application = apply_position_decision(
                state, decision, execution_timestamp=candle.open_time
            )
            position.position_state = replace(
                application.state,
                current_price=candle.open,
                unrealized_pnl=(
                    (1.0 if state.direction == Action.LONG else -1.0)
                    * (candle.open - state.entry_price)
                    * state.remaining_position_size
                ),
            )
            position.current_stop = decision.new_stop
            position.stop_move_count += 1
            events.append(
                BacktestEvent(
                    candle.open_time,
                    "STOP_CHANGED",
                    f"{decision.action.value} set stop to {decision.new_stop}.",
                    {"trade_id": position.trade_id},
                )
            )
            if self._gap_stop_hit(position, candle.open):
                _, trade = self._close_remaining(
                    position,
                    theoretical_price=candle.open,
                    timestamp=candle.open_time,
                    reason=f"{decision.action.value}_GAP",
                    equity=equity,
                )
                return None, trade
            return position, None

        if decision.action == PositionAction.HOLD:
            position.position_state = apply_position_decision(state, decision).state
            return position, None

        quantity = state.remaining_position_size * decision.close_fraction
        execution_price, _ = self._apply_exit_fill(position, candle.open, quantity)
        fee_rate = (
            self.config.costs.maker_fee_rate
            if self.config.fee_type == "maker"
            else self.config.costs.taker_fee_rate
        )
        application = apply_position_decision(
            state,
            decision,
            execution_price=execution_price,
            fee_rate=fee_rate,
            execution_timestamp=candle.open_time,
        )
        position.position_state = application.state
        if decision.action in (
            PositionAction.TAKE_PARTIAL_PROFIT,
            PositionAction.REDUCE_POSITION,
        ):
            position.partial_exit_count += 1
            events.append(
                BacktestEvent(
                    candle.open_time,
                    "ADAPTIVE_PARTIAL_EXIT",
                    f"{decision.action.value} closed {quantity:.10f} units.",
                    {"execution_price": execution_price, "fee": application.fee},
                )
            )
            return position, None

        trade = self._finalize_trade(
            position,
            exit_timestamp=candle.open_time,
            exit_reason=decision.action.value,
            equity=equity,
        )
        return None, trade


class ChallengerBEngine(AdaptiveBacktestEngine):
    """Frozen Baseline A entry rules plus the Adaptive Exit Brain."""

    def __init__(self, config: BacktestConfig, *, position_manager: PositionManager, **kwargs) -> None:
        if "decision_maker" in kwargs:
            raise TypeError("Challenger B always uses the frozen Baseline A entry logic.")
        super().__init__(
            config,
            position_manager=position_manager,
            strategy_variant=CHALLENGER_B_VERSION,
            decision_maker=make_trade_idea,
            **kwargs,
        )


class ChallengerCEngine(AdaptiveBacktestEngine):
    """ML Entry Brain plus the same validated Adaptive Exit Brain."""

    def __init__(
        self,
        config: BacktestConfig,
        *,
        position_manager: PositionManager,
        ml_entry_decision_maker: DecisionMaker,
        **kwargs,
    ) -> None:
        if ml_entry_decision_maker is make_trade_idea:
            raise ValueError("Challenger C requires an ML entry decision maker.")
        super().__init__(
            config,
            position_manager=position_manager,
            strategy_variant=CHALLENGER_C_VERSION,
            decision_maker=ml_entry_decision_maker,
            **kwargs,
        )
