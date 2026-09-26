"""Chronological, event-driven simulation using ALFRED's production logic."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Callable, Sequence

from ..decision import make_trade_idea
from ..domain import Action, Candle, MarketData, MarketSnapshot, RiskDecision, TradeIdea
from ..features import MINIMUM_CANDLES, build_market_snapshot
from ..risk import ALLOWED_LEVERAGE, assess_risk
from ..position import PositionState
from .costs import (
    FundingCostModel,
    UnmodeledFundingCostModel,
    apply_execution_costs,
    calculate_fee,
)
from .metrics import annotate_exit_efficiency, calculate_backtest_metrics, calculate_benchmark
from .models import (
    BacktestConfig,
    BacktestEvent,
    BacktestResult,
    BacktestTrade,
    EquityPoint,
    IntegrityReport,
)


_TIMEFRAME_SECONDS = {"5m": 300, "15m": 900, "1h": 3_600, "4h": 14_400}
_FEATURE_LOOKBACK_BARS = 200

SnapshotBuilder = Callable[[MarketData], MarketSnapshot]
DecisionMaker = Callable[[MarketSnapshot], TradeIdea]
RiskAssessor = Callable[..., RiskDecision]


class BacktestDataError(ValueError):
    """Historical candles are unsafe or incomplete for simulation."""


@dataclass
class _PendingOrder:
    idea: TradeIdea
    signal_timestamp: datetime
    fill_index: int
    signal_volatility: float


@dataclass
class _OpenPosition:
    trade_id: str
    idea: TradeIdea
    risk: RiskDecision
    signal_timestamp: datetime
    entry_timestamp: datetime
    theoretical_entry_price: float
    execution_entry_price: float
    initial_quantity: float
    remaining_quantity: float
    entry_fee: float
    fees: float
    spread_cost: float
    slippage_cost: float
    gross_pnl: float
    mfe: float
    mae: float
    equity_before: float
    next_target_index: int = 0
    exited_quantity: float = 0.0
    weighted_exit_price: float = 0.0
    current_stop: float | None = None
    position_actions: list[str] = field(default_factory=list)
    partial_exit_count: int = 0
    stop_move_count: int = 0
    risk_engine_veto_count: int = 0
    model_versions: set[str] = field(default_factory=set)
    position_state: PositionState | None = None


class BacktestEngine:
    """Run one-symbol simulations without exposing future candles.

    At each bar, an order decided on an earlier close may fill at the current
    open. Existing exposure is then processed through the current OHLC. Only at
    the current close is that candle appended to the feature view and allowed
    to produce a decision for a later open.
    """

    def __init__(
        self,
        config: BacktestConfig,
        *,
        funding_model: FundingCostModel | None = None,
        snapshot_builder: SnapshotBuilder = build_market_snapshot,
        decision_maker: DecisionMaker = make_trade_idea,
        risk_assessor: RiskAssessor = assess_risk,
    ) -> None:
        self.config = config
        self.funding_model = funding_model or UnmodeledFundingCostModel()
        self.snapshot_builder = snapshot_builder
        self.decision_maker = decision_maker
        self.risk_assessor = risk_assessor

    def run(
        self,
        candles: Sequence[Candle],
        *,
        source: str = "Binance public historical candles",
    ) -> BacktestResult:
        if self.config.market_type != "SPOT":
            raise BacktestDataError(
                "PERPETUAL runs require PerpetualBacktestEngine and explicit "
                "mark-price/funding inputs; spot data is never substituted."
            )
        series = self._prepare_candles(candles)
        minimum = max(self.config.warmup_bars, MINIMUM_CANDLES)
        required_candles = minimum + self.config.execution_delay_bars
        if len(series) < required_candles:
            raise BacktestDataError(
                f"At least {required_candles} candles "
                "are required for this backtest."
            )

        equity = self.config.starting_equity
        peak_equity = equity
        cumulative_fees = 0.0
        cumulative_slippage = 0.0
        pending: _PendingOrder | None = None
        position: _OpenPosition | None = None
        cooldown_until: datetime | None = None
        trades: list[BacktestTrade] = []
        events: list[BacktestEvent] = []
        equity_curve: list[EquityPoint] = []

        for index, candle in enumerate(series):
            # Signals created on prior closes can only fill on this later open.
            if pending is not None and pending.fill_index == index:
                if pending.idea.signal_expiry is not None and (
                    candle.open_time >= pending.idea.signal_expiry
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
                        pending,
                        candle,
                        equity=equity,
                        peak_equity=peak_equity,
                        trade_number=len(trades) + 1,
                        events=events,
                    )
                pending = None

            # Time expiry is evaluated at the first knowable open at/after expiry.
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
                trades.append(completed)
                cumulative_fees += completed.fees
                cumulative_slippage += completed.slippage_cost
                peak_equity = max(peak_equity, equity)
                events.append(
                    BacktestEvent(
                        completed.exit_timestamp or candle.open_time,
                        "POSITION_CLOSED",
                        f"Trade {completed.id} closed: {completed.exit_reason}.",
                        {"net_pnl": completed.net_pnl},
                    )
                )
                position = None

            if position is not None:
                position, completed = self._process_position_candle(
                    position, candle, equity, events
                )
                if completed is not None:
                    equity = completed.equity_after
                    peak_equity = max(peak_equity, equity)
                    trades.append(completed)
                    cumulative_fees += completed.fees
                    cumulative_slippage += completed.slippage_cost
                    events.append(
                        BacktestEvent(
                            completed.exit_timestamp or candle.close_time,
                            "POSITION_CLOSED",
                            f"Trade {completed.id} closed: {completed.exit_reason}.",
                            {"net_pnl": completed.net_pnl},
                        )
                    )

            # The final bar cannot create a fill, so close remaining exposure at
            # its close and do not manufacture an unfillable last-bar signal.
            is_last_bar = index == len(series) - 1
            if is_last_bar and position is not None:
                equity, completed = self._close_remaining(
                    position,
                    theoretical_price=candle.close,
                    timestamp=candle.close_time,
                    reason="END_OF_DATA",
                    equity=equity,
                )
                trades.append(completed)
                cumulative_fees += completed.fees
                cumulative_slippage += completed.slippage_cost
                peak_equity = max(peak_equity, equity)
                events.append(
                    BacktestEvent(
                        completed.exit_timestamp or candle.close_time,
                        "POSITION_CLOSED",
                        f"Trade {completed.id} closed: {completed.exit_reason}.",
                        {"net_pnl": completed.net_pnl},
                    )
                )
                position = None

            if (
                not is_last_bar
                and index + 1 >= minimum
                and position is None
                and pending is None
                and (cooldown_until is None or candle.close_time >= cooldown_until)
            ):
                view = series[max(0, index + 1 - _FEATURE_LOOKBACK_BARS) : index + 1]
                market_data = self._point_in_time_market_data(view, source=source)
                snapshot = self.snapshot_builder(market_data)
                if snapshot.timestamp != candle.close_time:
                    raise BacktestDataError(
                        "Snapshot timestamp must equal the latest available candle close."
                    )
                idea = self.decision_maker(snapshot)
                if idea.action != Action.WAIT:
                    effective_peak = max(peak_equity, equity)
                    current_drawdown = (effective_peak - equity) / effective_peak
                    provisional_risk = self.risk_assessor(
                        idea,
                        equity=equity,
                        requested_risk_pct=self.config.risk_per_trade,
                        volatility=snapshot.volatility,
                        current_drawdown=current_drawdown,
                        hard_max_leverage=self.config.hard_max_leverage,
                    )
                    if provisional_risk.approved:
                        fill_index = index + self.config.execution_delay_bars
                        if fill_index < len(series):
                            pending = _PendingOrder(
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
        integrity = IntegrityReport(
            funding=self.funding_model.status,
            limitations=IntegrityReport().limitations
            + (
                "Open positions are force-closed at the next bar open after signal expiry.",
                "Risk drawdown and the reported equity curve use realized equity, not intrabar mark-to-market equity.",
                "All fills in a run use the selected maker or taker fee assumption.",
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
        )
        self._assert_result_invariants(result)
        return result

    def _try_open_position(
        self,
        pending: _PendingOrder,
        candle: Candle,
        *,
        equity: float,
        peak_equity: float,
        trade_number: int,
        events: list[BacktestEvent],
    ) -> _OpenPosition | None:
        # Re-run the production Risk Engine with the actual delayed theoretical
        # entry. This preserves dollar-risk sizing if the next open gaps.
        fill_idea = replace(pending.idea, entry=candle.open)
        final_risk = self.risk_assessor(
            fill_idea,
            equity=equity,
            requested_risk_pct=self.config.risk_per_trade,
            volatility=pending.signal_volatility,
            current_drawdown=(max(peak_equity, equity) - equity) / max(peak_equity, equity),
            hard_max_leverage=self.config.hard_max_leverage,
        )
        if not final_risk.approved:
            events.append(
                BacktestEvent(
                    candle.open_time,
                    "FILL_RISK_REJECTED",
                    "Risk Engine rejected the delayed entry price.",
                    {"reasons": final_risk.reasons},
                )
            )
            return None

        first_target = fill_idea.targets[0] if fill_idea.targets else None
        target_is_stale = first_target is not None and (
            (fill_idea.action == Action.LONG and first_target <= candle.open)
            or (fill_idea.action == Action.SHORT and first_target >= candle.open)
        )
        if target_is_stale:
            events.append(
                BacktestEvent(
                    candle.open_time,
                    "STALE_TARGETS",
                    "Delayed entry was rejected because its first target was already passed.",
                )
            )
            return None

        execution = apply_execution_costs(
            candle.open,
            direction=fill_idea.action,
            is_entry=True,
            assumptions=self.config.costs,
        )
        entry_fee = calculate_fee(
            final_risk.position_notional,
            assumptions=self.config.costs,
            fee_type=self.config.fee_type,
        )
        if final_risk.required_margin + entry_fee > equity:
            events.append(
                BacktestEvent(
                    candle.open_time,
                    "INSUFFICIENT_MARGIN",
                    "Required margin and entry fee exceed available capital.",
                    {
                        "required_margin": final_risk.required_margin,
                        "entry_fee": entry_fee,
                        "available_equity": equity,
                    },
                )
            )
            return None

        quantity = final_risk.position_notional / execution.execution_price
        events.append(
            BacktestEvent(
                candle.open_time,
                "POSITION_OPENED",
                f"Opened simulated {fill_idea.action.value} trade {trade_number}.",
                {"execution_price": execution.execution_price, "quantity": quantity},
            )
        )
        return _OpenPosition(
            trade_id=str(trade_number),
            idea=pending.idea,
            risk=final_risk,
            signal_timestamp=pending.signal_timestamp,
            entry_timestamp=candle.open_time,
            theoretical_entry_price=candle.open,
            execution_entry_price=execution.execution_price,
            initial_quantity=quantity,
            remaining_quantity=quantity,
            entry_fee=entry_fee,
            fees=entry_fee,
            spread_cost=execution.spread_cost_per_unit * quantity,
            slippage_cost=execution.slippage_cost_per_unit * quantity,
            gross_pnl=0.0,
            mfe=0.0,
            mae=0.0,
            equity_before=equity,
            current_stop=float(fill_idea.stop),
        )

    def _process_position_candle(
        self,
        position: _OpenPosition,
        candle: Candle,
        equity: float,
        events: list[BacktestEvent],
    ) -> tuple[_OpenPosition | None, BacktestTrade | None]:
        direction = position.idea.action
        multiplier = 1.0 if direction == Action.LONG else -1.0
        favorable = multiplier * (
            (candle.high if direction == Action.LONG else candle.low)
            - position.execution_entry_price
        ) * position.initial_quantity
        adverse = multiplier * (
            (candle.low if direction == Action.LONG else candle.high)
            - position.execution_entry_price
        ) * position.initial_quantity
        position.mfe = max(position.mfe, favorable, 0.0)
        position.mae = min(position.mae, adverse, 0.0)

        stop = position.idea.stop
        if stop is None:
            raise BacktestDataError("An open position cannot have a missing stop.")
        stop_hit = candle.low <= stop if direction == Action.LONG else candle.high >= stop
        unfilled_targets = position.idea.targets[position.next_target_index :]
        any_target_hit = any(
            candle.high >= target if direction == Action.LONG else candle.low <= target
            for target in unfilled_targets
        )

        # OHLC cannot reveal which boundary happened first. The adverse stop
        # closes the entire remainder before granting any same-bar target.
        if stop_hit:
            gap_price = (
                min(stop, candle.open) if direction == Action.LONG else max(stop, candle.open)
            )
            prior_target = (
                f"_AFTER_TP{position.next_target_index}"
                if position.next_target_index
                else ""
            )
            reason = (
                f"AMBIGUOUS_STOP_FIRST{prior_target}"
                if any_target_hit
                else f"STOP{prior_target}"
            )
            new_equity, trade = self._close_remaining(
                position,
                theoretical_price=gap_price,
                timestamp=candle.close_time,
                reason=reason,
                equity=equity,
            )
            del new_equity
            return None, trade

        target_count = len(position.idea.targets)
        while position.next_target_index < target_count:
            target = position.idea.targets[position.next_target_index]
            touched = candle.high >= target if direction == Action.LONG else candle.low <= target
            if not touched:
                break
            is_final_target = position.next_target_index == target_count - 1
            quantity = (
                position.remaining_quantity
                if is_final_target
                else min(
                    position.initial_quantity / target_count,
                    position.remaining_quantity,
                )
            )
            self._apply_exit_fill(position, target, quantity)
            position.next_target_index += 1
            events.append(
                BacktestEvent(
                    candle.close_time,
                    "TARGET_FILLED",
                    f"Trade {position.trade_id} filled TP{position.next_target_index}.",
                    {"quantity": quantity, "target": target},
                )
            )
            if position.remaining_quantity <= position.initial_quantity * 1e-12:
                trade = self._finalize_trade(
                    position,
                    exit_timestamp=candle.close_time,
                    exit_reason=f"TP{position.next_target_index}",
                    equity=equity,
                )
                return None, trade

        return position, None

    def _close_remaining(
        self,
        position: _OpenPosition,
        *,
        theoretical_price: float,
        timestamp: datetime,
        reason: str,
        equity: float,
    ) -> tuple[float, BacktestTrade]:
        self._apply_exit_fill(position, theoretical_price, position.remaining_quantity)
        trade = self._finalize_trade(
            position,
            exit_timestamp=timestamp,
            exit_reason=reason,
            equity=equity,
        )
        return trade.equity_after, trade

    def _apply_exit_fill(
        self, position: _OpenPosition, theoretical_price: float, quantity: float
    ) -> tuple[float, float]:
        execution = apply_execution_costs(
            theoretical_price,
            direction=position.idea.action,
            is_entry=False,
            assumptions=self.config.costs,
        )
        exit_notional = execution.execution_price * quantity
        fee = calculate_fee(
            exit_notional,
            assumptions=self.config.costs,
            fee_type=self.config.fee_type,
        )
        position.fees += fee
        position.spread_cost += execution.spread_cost_per_unit * quantity
        position.slippage_cost += execution.slippage_cost_per_unit * quantity
        multiplier = 1.0 if position.idea.action == Action.LONG else -1.0
        position.gross_pnl += (
            multiplier
            * (execution.execution_price - position.execution_entry_price)
            * quantity
        )
        position.exited_quantity += quantity
        position.weighted_exit_price += execution.execution_price * quantity
        position.remaining_quantity = max(0.0, position.remaining_quantity - quantity)
        return execution.execution_price, fee

    def _finalize_trade(
        self,
        position: _OpenPosition,
        *,
        exit_timestamp: datetime,
        exit_reason: str,
        equity: float,
    ) -> BacktestTrade:
        funding_cost = self.funding_model.calculate_cost(
            notional=position.risk.position_notional,
            direction=position.idea.action,
            opened_at=position.entry_timestamp,
            closed_at=exit_timestamp,
        )
        net_pnl = position.gross_pnl - position.fees
        if funding_cost is not None:
            net_pnl -= funding_cost
        equity_after = equity + net_pnl
        capture_ratio = net_pnl / position.mfe if position.mfe > 0 else None
        giveback = max(0.0, position.mfe - net_pnl) if position.mfe > 0 else 0.0
        exit_price = (
            position.weighted_exit_price / position.exited_quantity
            if position.exited_quantity > 0
            else None
        )
        return BacktestTrade(
            id=position.trade_id,
            symbol=position.idea.symbol,
            timeframe=self.config.timeframe,
            direction=position.idea.action,
            signal_timestamp=position.signal_timestamp,
            entry_timestamp=position.entry_timestamp,
            entry_price=float(position.idea.entry),
            theoretical_entry_price=position.theoretical_entry_price,
            execution_price=position.execution_entry_price,
            stop=float(position.idea.stop),
            targets=position.idea.targets,
            exit_timestamp=exit_timestamp,
            exit_price=exit_price,
            exit_reason=exit_reason,
            requested_leverage=position.idea.requested_leverage,
            approved_leverage=position.risk.approved_leverage,
            account_risk_pct=position.risk.account_risk_pct,
            position_notional=position.risk.position_notional,
            required_margin=position.risk.required_margin,
            gross_pnl=position.gross_pnl,
            fees=position.fees,
            spread_cost=position.spread_cost,
            slippage_cost=position.slippage_cost,
            funding_cost=funding_cost,
            net_pnl=net_pnl,
            mfe=position.mfe,
            mae=position.mae,
            equity_before=position.equity_before,
            equity_after=equity_after,
            confidence=position.idea.confidence,
            strategy_reasons=position.idea.reasons,
            risk_reasons=position.risk.reasons,
            exposure_seconds=max(
                0.0, (exit_timestamp - position.entry_timestamp).total_seconds()
            ),
            r_multiple=(
                net_pnl / position.risk.dollar_risk
                if position.risk.dollar_risk > 0
                else None
            ),
            initial_stop=float(position.idea.stop),
            final_stop=(
                position.current_stop
                if position.current_stop is not None
                else float(position.idea.stop)
            ),
            position_actions=tuple(position.position_actions),
            partial_exit_count=position.partial_exit_count,
            stop_move_count=position.stop_move_count,
            risk_engine_veto_count=position.risk_engine_veto_count,
            model_versions=tuple(sorted(position.model_versions)),
            mfe_capture_ratio=capture_ratio,
            profit_giveback=giveback,
        )

    def _prepare_candles(self, candles: Sequence[Candle]) -> list[Candle]:
        for candle in candles:
            if candle.open_time.tzinfo is None or candle.close_time.tzinfo is None:
                raise BacktestDataError("Every candle timestamp must be timezone-aware UTC.")
            if (
                candle.open_time.utcoffset() != timedelta(0)
                or candle.close_time.utcoffset() != timedelta(0)
            ):
                raise BacktestDataError("Every candle timestamp must be stored in UTC.")
        selected = [
            candle
            for candle in candles
            if self.config.start <= candle.open_time and candle.close_time <= self.config.end
        ]
        selected.sort(key=lambda candle: candle.open_time)
        interval = timedelta(seconds=_TIMEFRAME_SECONDS[self.config.timeframe])
        seen: set[datetime] = set()
        for index, candle in enumerate(selected):
            if candle.symbol != self.config.symbol or candle.timeframe != self.config.timeframe:
                raise BacktestDataError("Every candle must match the configured symbol/timeframe.")
            if candle.open_time in seen:
                raise BacktestDataError("Duplicate candle open timestamp detected.")
            seen.add(candle.open_time)
            if candle.close_time <= candle.open_time:
                raise BacktestDataError("Candle close time must follow open time.")
            values = (candle.open, candle.high, candle.low, candle.close)
            if any(not math.isfinite(value) or value <= 0 for value in values):
                raise BacktestDataError("Candle OHLC values must be finite and positive.")
            if not math.isfinite(candle.volume) or candle.volume < 0:
                raise BacktestDataError("Candle volume must be finite and non-negative.")
            if (
                candle.high < max(candle.open, candle.close)
                or candle.low > min(candle.open, candle.close)
                or candle.low > candle.high
            ):
                raise BacktestDataError("Candle OHLC values are internally inconsistent.")
            if index and candle.open_time - selected[index - 1].open_time != interval:
                raise BacktestDataError("Missing candle interval detected; data was not fabricated.")
        return selected

    def _point_in_time_market_data(
        self, candles: Sequence[Candle], *, source: str
    ) -> MarketData:
        latest = candles[-1]
        bars_per_day = max(1, int(86_400 / _TIMEFRAME_SECONDS[self.config.timeframe]))
        volume_24h = sum(
            candle.volume * candle.close for candle in candles[-bars_per_day:]
        )
        return MarketData(
            symbol=self.config.symbol,
            timeframe=self.config.timeframe,
            candles=tuple(candles),
            latest_price=latest.close,
            volume_24h=volume_24h,
            source=source,
            fetched_at=latest.close_time,
        )

    def _assert_result_invariants(self, result: BacktestResult) -> None:
        expected_equity = self.config.starting_equity + sum(
            trade.net_pnl for trade in result.trades
        )
        if not math.isclose(
            result.metrics.ending_equity, expected_equity, rel_tol=1e-10, abs_tol=1e-7
        ):
            raise RuntimeError("Backtest equity does not reconcile with its trade journal.")
        prior_exit: datetime | None = None
        for trade in result.trades:
            if trade.entry_timestamp < trade.signal_timestamp:
                raise RuntimeError("A trade entered before its signal was available.")
            if trade.exit_timestamp is None or trade.exit_timestamp < trade.entry_timestamp:
                raise RuntimeError("A completed trade has an invalid exit timestamp.")
            if prior_exit is not None and trade.entry_timestamp < prior_exit:
                raise RuntimeError("Overlapping positions violate the single-position policy.")
            if trade.approved_leverage not in ALLOWED_LEVERAGE:
                raise RuntimeError("Risk Engine returned an unsupported leverage value.")
            if trade.required_margin > trade.equity_before + 1e-8:
                raise RuntimeError("A recorded trade exceeded available margin.")
            if trade.fees < 0 or trade.spread_cost < 0 or trade.slippage_cost < 0:
                raise RuntimeError("Recorded trading costs must be non-negative.")
            prior_exit = trade.exit_timestamp
