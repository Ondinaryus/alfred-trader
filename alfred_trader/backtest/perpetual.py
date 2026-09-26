"""Point-in-time event-driven simulation for linear USDT perpetuals.

Execution prices come from perpetual trade candles. Mark-price candles are a
separate, mandatory input used for equity and liquidation monitoring. Realized
funding records are consumed only when their timestamp is reached; they are
never exposed to the entry or adaptive-exit feature views.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Callable, Sequence

from ..decision import make_trade_idea
from ..derivatives.accounting import PerpetualAccount
from ..derivatives.liquidation import (
    distance_to_liquidation_pct,
    estimated_liquidation_price,
    liquidation_buffer_to_stop,
    mark_crossed_liquidation,
    validate_liquidation_buffer,
)
from ..derivatives.margin import (
    ApproximateMaintenanceMarginModel,
    IsolatedMarginConfig,
    MaintenanceMarginModel,
)
from ..derivatives.models import FundingRateRecord, MarkPriceCandle, MarketType, PerpetualCandle
from ..domain import Action, Candle, MarketData, MarketSnapshot, RiskDecision, TradeIdea
from ..features import MINIMUM_CANDLES, build_market_snapshot
from ..position import (
    PositionAction,
    PositionDecision,
    PositionState,
    apply_position_decision,
    update_position_state,
)
from ..risk import (
    ALLOWED_LEVERAGE,
    PerpetualRiskAssessment,
    assess_perpetual_risk,
    assess_position_management,
    assess_risk,
)
from .costs import apply_execution_costs, calculate_fee
from .engine import (
    BacktestDataError,
    BacktestEngine,
    DecisionMaker,
    RiskAssessor,
    SnapshotBuilder,
    _FEATURE_LOOKBACK_BARS,
    _PendingOrder,
    _TIMEFRAME_SECONDS,
)
from .metrics import annotate_exit_efficiency, calculate_backtest_metrics, calculate_benchmark
from .models import (
    BASELINE_A_PERP_VERSION,
    BacktestConfig,
    BacktestEvent,
    BacktestResult,
    BacktestTrade,
    EquityPoint,
    IntegrityReport,
)


PositionManager = Callable[[PositionState, MarketData, MarketSnapshot], PositionDecision]
PositionRiskAssessor = Callable[..., object]
CHALLENGER_B_PERP_VERSION = "challenger-b-perp-v1-fixed-entry-adaptive-exit"


@dataclass
class _PendingPositionAction:
    decision: PositionDecision
    fill_index: int


@dataclass
class _OpenPerpetualPosition:
    trade_id: str
    idea: TradeIdea
    risk: RiskDecision
    perpetual_risk: PerpetualRiskAssessment
    signal_timestamp: datetime
    entry_timestamp: datetime
    theoretical_entry_price: float
    execution_entry_price: float
    entry_mark_price: float
    initial_quantity: float
    initial_margin: float
    maintenance_margin_estimate: float
    estimated_liquidation_price: float
    equity_before: float
    current_stop: float
    entry_fee: float
    fees: float
    spread_cost: float
    slippage_cost: float
    gross_pnl: float = 0.0
    funding_paid: float = 0.0
    funding_received: float = 0.0
    funding_event_count: int = 0
    liquidation_fee: float = 0.0
    remaining_quantity: float = 0.0
    exited_quantity: float = 0.0
    weighted_exit_price: float = 0.0
    mfe: float = 0.0
    mae: float = 0.0
    next_target_index: int = 0
    maximum_margin_utilization: float = 0.0
    minimum_liquidation_buffer: float | None = None
    position_actions: list[str] = field(default_factory=list)
    partial_exit_count: int = 0
    stop_move_count: int = 0
    risk_engine_veto_count: int = 0
    model_versions: set[str] = field(default_factory=set)
    position_state: PositionState | None = None


class PerpetualBacktestEngine(BacktestEngine):
    """Futures-aware Baseline A with optional compatible adaptive exits.

    Same-timestamp convention: a carried position first receives the mark
    update and settles funding, then liquidation/hard-stop gaps are enforced,
    then delayed exit actions execute, and only then may a new entry fill. A
    position opened at the funding timestamp therefore does not receive that
    just-settled event; a position exited at that timestamp does.
    """

    def __init__(
        self,
        config: BacktestConfig,
        *,
        margin_config: IsolatedMarginConfig | None = None,
        maintenance_model: MaintenanceMarginModel | None = None,
        position_manager: PositionManager | None = None,
        snapshot_builder: SnapshotBuilder = build_market_snapshot,
        decision_maker: DecisionMaker = make_trade_idea,
        risk_assessor: RiskAssessor = assess_risk,
    ) -> None:
        if config.market_type != "PERPETUAL":
            raise ValueError("PerpetualBacktestEngine requires market_type='PERPETUAL'.")
        super().__init__(
            config,
            snapshot_builder=snapshot_builder,
            decision_maker=decision_maker,
            risk_assessor=risk_assessor,
        )
        self.margin_config = margin_config or IsolatedMarginConfig()
        self.maintenance_model = maintenance_model or ApproximateMaintenanceMarginModel()
        self.position_manager = position_manager
        self.strategy_variant = (
            BASELINE_A_PERP_VERSION
            if position_manager is None
            else CHALLENGER_B_PERP_VERSION
        )

    def run(
        self,
        candles: Sequence[PerpetualCandle],
        *,
        mark_price_candles: Sequence[MarkPriceCandle],
        funding_rates: Sequence[FundingRateRecord],
        source: str = "Binance public USD-M perpetual candles",
    ) -> BacktestResult:
        series = self._prepare_perpetual_candles(candles)
        marks = self._prepare_mark_prices(mark_price_candles, series)
        funding_by_time = self._prepare_funding(funding_rates, series)
        minimum = max(self.config.warmup_bars, MINIMUM_CANDLES)
        required = minimum + self.config.execution_delay_bars
        if len(series) < required:
            raise BacktestDataError(f"At least {required} candles are required for this backtest.")

        account = PerpetualAccount(
            self.config.starting_equity,
            margin_config=self.margin_config,
            maintenance_model=self.maintenance_model,
        )
        peak_equity = self.config.starting_equity
        pending_entry: _PendingOrder | None = None
        pending_action: _PendingPositionAction | None = None
        position: _OpenPerpetualPosition | None = None
        cooldown_until: datetime | None = None
        trades: list[BacktestTrade] = []
        events: list[BacktestEvent] = []
        equity_curve: list[EquityPoint] = []
        cumulative_fees = 0.0
        cumulative_slippage = 0.0

        for index, candle in enumerate(series):
            mark = marks[candle.open_time]

            # Carried exposure is marked and settles funding before any fill at
            # the same timestamp. Actual future rates remain outside all views.
            if position is not None:
                account.mark_to_market(mark.open)
                funding = funding_by_time.get(candle.open_time)
                if funding is not None:
                    self._apply_funding(position, account, funding, events)

                if self._mark_liquidated_at_open(position, mark.open):
                    completed = self._liquidate(
                        position, account, mark.open, candle.open_time, mark.open
                    )
                    position = None
                    pending_action = None
                    trades.append(completed)
                    events.append(self._closed_event(completed))
                elif position is not None and self._stop_gap_hit(position, candle.open):
                    completed = self._close_remaining(
                        position,
                        account,
                        theoretical_price=candle.open,
                        timestamp=candle.open_time,
                        reason="HARD_STOP_GAP",
                        exit_mark_price=mark.open,
                    )
                    position = None
                    pending_action = None
                    trades.append(completed)
                    events.append(self._closed_event(completed))

            if position is not None and pending_action is not None and pending_action.fill_index == index:
                position, completed = self._execute_management_action(
                    position, pending_action.decision, candle, mark, account, events
                )
                pending_action = None
                if completed is not None:
                    trades.append(completed)
                    events.append(self._closed_event(completed))

            if (
                position is not None
                and position.idea.signal_expiry is not None
                and candle.open_time >= position.idea.signal_expiry
            ):
                completed = self._close_remaining(
                    position,
                    account,
                    theoretical_price=candle.open,
                    timestamp=candle.open_time,
                    reason="SIGNAL_EXPIRY",
                    exit_mark_price=mark.open,
                )
                position = None
                pending_action = None
                trades.append(completed)
                events.append(self._closed_event(completed))

            if pending_entry is not None and pending_entry.fill_index == index:
                if pending_entry.idea.signal_expiry is not None and candle.open_time >= pending_entry.idea.signal_expiry:
                    events.append(BacktestEvent(candle.open_time, "ORDER_EXPIRED", "Pending signal expired before its delayed fill."))
                elif position is None:
                    position = self._try_open_position(
                        pending_entry,
                        candle,
                        mark,
                        account,
                        peak_equity=peak_equity,
                        trade_number=len(trades) + 1,
                        events=events,
                    )
                    if position is not None:
                        cumulative_fees += position.entry_fee
                        cumulative_slippage += position.slippage_cost
                pending_entry = None

            if position is not None:
                position, completed, fee_delta, slippage_delta = self._process_bar(
                    position, candle, mark, account, events
                )
                cumulative_fees += fee_delta
                cumulative_slippage += slippage_delta
                if completed is not None:
                    trades.append(completed)
                    events.append(self._closed_event(completed))

            is_last_bar = index == len(series) - 1
            if is_last_bar and position is not None:
                before_fees = position.fees
                before_slippage = position.slippage_cost
                completed = self._close_remaining(
                    position,
                    account,
                    theoretical_price=candle.close,
                    timestamp=candle.close_time,
                    reason="END_OF_DATA",
                    exit_mark_price=mark.close,
                )
                cumulative_fees += completed.fees - before_fees
                cumulative_slippage += completed.slippage_cost - before_slippage
                position = None
                pending_action = None
                trades.append(completed)
                events.append(self._closed_event(completed))

            if position is not None and not is_last_bar and self.position_manager is not None:
                account.mark_to_market(mark.close)
                position = self._update_position_state(position, candle, account)
                data = self._point_in_time_data(series, index, source)
                snapshot = self.snapshot_builder(data)
                state = position.position_state
                assert state is not None
                decision = self.position_manager(state, data, snapshot)
                if decision.timestamp != candle.close_time:
                    raise BacktestDataError("Position decision timestamp must equal the latest known close.")
                position.position_actions.append(decision.action.value)
                position.model_versions.add(decision.model_version)
                risk_check = assess_position_management(state, decision)
                if risk_check.approved and decision.new_stop is not None:
                    risk_check = self._assess_managed_stop(state, decision)
                events.append(
                    BacktestEvent(
                        candle.close_time,
                        "POSITION_EVALUATED",
                        f"Exit Brain requested {decision.action.value}.",
                        {"model_version": decision.model_version, "reasons": decision.human_readable_reasons},
                    )
                )
                if not risk_check.approved:
                    position.risk_engine_veto_count += 1
                    events.append(BacktestEvent(candle.close_time, "POSITION_RISK_VETO", "Risk Engine vetoed the Exit Brain action.", {"reasons": risk_check.reasons}))
                elif decision.action == PositionAction.HOLD:
                    position.position_state = apply_position_decision(state, decision).state
                else:
                    fill_index = index + self.config.execution_delay_bars
                    if fill_index < len(series):
                        pending_action = _PendingPositionAction(decision, fill_index)

            if (
                not is_last_bar
                and index + 1 >= minimum
                and position is None
                and pending_entry is None
                and (cooldown_until is None or candle.close_time >= cooldown_until)
            ):
                data = self._point_in_time_data(series, index, source)
                snapshot = self.snapshot_builder(data)
                if snapshot.timestamp != candle.close_time:
                    raise BacktestDataError("Snapshot timestamp must equal the latest available candle close.")
                idea = self.decision_maker(snapshot)
                if idea.action != Action.WAIT:
                    current_equity = account.snapshot().equity
                    drawdown = (max(peak_equity, current_equity) - current_equity) / max(peak_equity, current_equity)
                    risk = self.risk_assessor(
                        idea,
                        equity=current_equity,
                        requested_risk_pct=self.config.risk_per_trade,
                        volatility=snapshot.volatility,
                        current_drawdown=drawdown,
                        hard_max_leverage=self.config.hard_max_leverage,
                    )
                    if risk.approved:
                        fill_index = index + self.config.execution_delay_bars
                        if fill_index < len(series):
                            pending_entry = _PendingOrder(idea, candle.close_time, fill_index, snapshot.volatility)
                            cooldown_until = idea.signal_expiry or (
                                candle.close_time + timedelta(seconds=_TIMEFRAME_SECONDS[self.config.timeframe])
                            )
                            events.append(BacktestEvent(candle.close_time, "SIGNAL", f"{idea.action.value} queued for a later perpetual open.", {"fill_index": fill_index, "confidence": idea.confidence}))
                    else:
                        events.append(BacktestEvent(candle.close_time, "RISK_REJECTED", "Risk Engine rejected the signal.", {"reasons": risk.reasons}))

            snapshot = account.mark_to_market(mark.close) if position is not None else account.snapshot()
            peak_equity = max(peak_equity, snapshot.equity)
            drawdown = (peak_equity - snapshot.equity) / peak_equity
            if position is not None:
                position.maximum_margin_utilization = max(
                    position.maximum_margin_utilization, snapshot.margin_utilization
                )
                position.minimum_liquidation_buffer = self._minimum_buffer(position, mark.close)
            equity_curve.append(
                EquityPoint(
                    timestamp=candle.close_time,
                    equity=snapshot.equity,
                    peak_equity=peak_equity,
                    drawdown=drawdown,
                    realized_pnl=snapshot.wallet_balance - self.config.starting_equity,
                    fees=cumulative_fees,
                    slippage_cost=cumulative_slippage,
                    trade_count=len(trades),
                    wallet_balance=snapshot.wallet_balance,
                    unrealized_pnl=snapshot.unrealized_pnl,
                    margin_used=snapshot.margin_used,
                    available_margin=snapshot.available_balance,
                )
            )

        completed_trades = list(annotate_exit_efficiency(trades, series))
        metrics = calculate_backtest_metrics(
            completed_trades,
            equity_curve,
            starting_equity=self.config.starting_equity,
            timeframe=self.config.timeframe,
        )
        integrity = IntegrityReport(
            historical_data="Binance public USD-M perpetual candles with separate mark-price and funding datasets",
            funding="modeled as timestamped realized wallet cash flows",
            market_type="PERPETUAL",
            mark_price="separate historical mark-price candles required",
            margin_mode="ISOLATED",
            maintenance_margin_model=self.maintenance_model.status,
            limitations=(
                "Maintenance margin uses a documented flat-rate approximation, not historical Binance risk tiers.",
                "Liquidation price and liquidation fee are conservative estimates, not exact venue liquidation behavior.",
                "OHLC data cannot reveal the exact intrabar order of stop, target, and liquidation touches.",
                "Order-book depth, partial exchange fills, insurance-fund mechanics, and ADL are not modeled.",
                "Funding is applied only from explicit realized records at their timestamp and is never a decision-time feature.",
                "Historical mark-price candles do not provide tick-level liquidation paths.",
            ),
        )
        model_versions = tuple(sorted({v for trade in completed_trades for v in trade.model_versions}))
        result = BacktestResult(
            config=self.config,
            trades=tuple(completed_trades),
            equity_curve=tuple(equity_curve),
            metrics=metrics,
            benchmark=calculate_benchmark(series),
            integrity=integrity,
            events=tuple(events),
            strategy_variant=self.strategy_variant,
            model_versions=model_versions,
        )
        self._assert_result_invariants(result)
        self._assert_perpetual_invariants(result)
        return result

    def _prepare_perpetual_candles(self, candles: Sequence[PerpetualCandle]) -> list[PerpetualCandle]:
        if any(not isinstance(item, PerpetualCandle) or item.market_type is not MarketType.PERPETUAL for item in candles):
            raise BacktestDataError("PERPETUAL mode requires explicitly typed PerpetualCandle records.")
        return list(super()._prepare_candles(candles))  # type: ignore[return-value]

    def _prepare_mark_prices(
        self, marks: Sequence[MarkPriceCandle], series: Sequence[PerpetualCandle]
    ) -> dict[datetime, MarkPriceCandle]:
        mapping: dict[datetime, MarkPriceCandle] = {}
        for mark in marks:
            if mark.market_type is not MarketType.PERPETUAL:
                raise BacktestDataError("Mark-price records must declare PERPETUAL market type.")
            if mark.symbol != self.config.symbol or mark.timeframe != self.config.timeframe:
                raise BacktestDataError("Mark-price symbol/timeframe mismatch.")
            if mark.open_time in mapping:
                raise BacktestDataError("Duplicate mark-price timestamp detected.")
            values = (mark.open, mark.high, mark.low, mark.close)
            if any(not math.isfinite(value) or value <= 0 for value in values):
                raise BacktestDataError("Mark prices must be finite and positive.")
            if mark.low > min(mark.open, mark.close) or mark.high < max(mark.open, mark.close):
                raise BacktestDataError("Mark-price OHLC values are inconsistent.")
            mapping[mark.open_time] = mark
        missing = [candle.open_time for candle in series if candle.open_time not in mapping]
        if missing:
            raise BacktestDataError(
                f"Historical mark price unavailable at {missing[0].isoformat()}; trade price was not substituted."
            )
        return {candle.open_time: mapping[candle.open_time] for candle in series}

    def _prepare_funding(
        self, rates: Sequence[FundingRateRecord], series: Sequence[PerpetualCandle]
    ) -> dict[datetime, FundingRateRecord]:
        if not series:
            return {}
        mapping: dict[datetime, FundingRateRecord] = {}
        valid_opens = {item.open_time for item in series}
        prior: datetime | None = None
        for record in rates:
            if record.symbol != self.config.symbol or record.market_type is not MarketType.PERPETUAL:
                raise BacktestDataError("Funding record symbol/market type mismatch.")
            if prior is not None and record.funding_time <= prior:
                raise BacktestDataError("Funding records must be strictly chronological and unique.")
            prior = record.funding_time
            if not math.isfinite(record.funding_rate):
                raise BacktestDataError("Funding rate must be finite.")
            if series[0].open_time <= record.funding_time < series[-1].close_time:
                event_slot = record.funding_time
                if event_slot not in valid_opens:
                    near = [
                        value
                        for value in valid_opens
                        if abs((value - event_slot).total_seconds()) <= 1.0
                    ]
                    if len(near) != 1:
                        raise BacktestDataError(
                            "Funding timestamp does not align with a supplied candle open."
                        )
                    # Preserve the immutable source timestamp in the record,
                    # but use the unique one-second-near candle boundary for
                    # deterministic event ordering.
                    event_slot = near[0]
                if event_slot in mapping:
                    raise BacktestDataError("Multiple funding records map to one candle boundary.")
                mapping[event_slot] = record
        return mapping

    def _try_open_position(
        self,
        pending: _PendingOrder,
        candle: PerpetualCandle,
        mark: MarkPriceCandle,
        account: PerpetualAccount,
        *,
        peak_equity: float,
        trade_number: int,
        events: list[BacktestEvent],
    ) -> _OpenPerpetualPosition | None:
        fill_idea = replace(pending.idea, entry=candle.open)
        equity = account.snapshot().equity
        base_risk = self.risk_assessor(
            fill_idea,
            equity=equity,
            requested_risk_pct=self.config.risk_per_trade,
            volatility=pending.signal_volatility,
            current_drawdown=(max(peak_equity, equity) - equity) / max(peak_equity, equity),
            hard_max_leverage=self.config.hard_max_leverage,
        )
        if not base_risk.approved:
            events.append(BacktestEvent(candle.open_time, "FILL_RISK_REJECTED", "Risk Engine rejected the delayed entry price.", {"reasons": base_risk.reasons}))
            return None
        execution = apply_execution_costs(candle.open, direction=fill_idea.action, is_entry=True, assumptions=self.config.costs)
        entry_fee = calculate_fee(base_risk.position_notional, assumptions=self.config.costs, fee_type=self.config.fee_type)
        available = account.snapshot().available_balance
        perpetual_risk = assess_perpetual_risk(
            fill_idea,
            base_risk,
            execution_price=execution.execution_price,
            available_margin=max(0.0, available - entry_fee),
            margin_config=self.margin_config,
            maintenance_model=self.maintenance_model,
        )
        if not perpetual_risk.approved:
            events.append(BacktestEvent(candle.open_time, "PERPETUAL_RISK_REJECTED", "Risk Engine rejected margin/liquidation safety.", {"reasons": perpetual_risk.reasons}))
            return None
        first_target = fill_idea.targets[0] if fill_idea.targets else None
        if first_target is not None and ((fill_idea.action == Action.LONG and first_target <= candle.open) or (fill_idea.action == Action.SHORT and first_target >= candle.open)):
            events.append(BacktestEvent(candle.open_time, "STALE_TARGETS", "Delayed entry was rejected because its first target was already passed."))
            return None
        fee_rate = self.config.costs.maker_fee_rate if self.config.fee_type == "maker" else self.config.costs.taker_fee_rate
        opened = account.open(
            fill_idea.action,
            entry_price=execution.execution_price,
            position_notional=base_risk.position_notional,
            leverage=base_risk.approved_leverage,
            entry_fee_rate=fee_rate,
        )
        account.mark_to_market(mark.open)
        assert perpetual_risk.liquidation is not None
        position = _OpenPerpetualPosition(
            trade_id=str(trade_number),
            idea=pending.idea,
            risk=base_risk,
            perpetual_risk=perpetual_risk,
            signal_timestamp=pending.signal_timestamp,
            entry_timestamp=candle.open_time,
            theoretical_entry_price=candle.open,
            execution_entry_price=execution.execution_price,
            entry_mark_price=mark.open,
            initial_quantity=opened.quantity,
            initial_margin=perpetual_risk.initial_margin,
            maintenance_margin_estimate=perpetual_risk.maintenance_margin_estimate,
            estimated_liquidation_price=perpetual_risk.liquidation.estimated_liquidation_price,
            equity_before=equity,
            current_stop=float(fill_idea.stop),
            entry_fee=entry_fee,
            fees=entry_fee,
            spread_cost=execution.spread_cost_per_unit * opened.quantity,
            slippage_cost=execution.slippage_cost_per_unit * opened.quantity,
            remaining_quantity=opened.quantity,
            minimum_liquidation_buffer=perpetual_risk.liquidation.liquidation_buffer_to_stop,
        )
        position.position_state = self._initial_position_state(position, account)
        events.append(BacktestEvent(candle.open_time, "POSITION_OPENED", f"Opened simulated {fill_idea.action.value} perpetual trade {trade_number}.", {"execution_price": execution.execution_price, "mark_price": mark.open, "quantity": opened.quantity, "estimated_liquidation_price": position.estimated_liquidation_price}))
        return position

    def _apply_funding(
        self,
        position: _OpenPerpetualPosition,
        account: PerpetualAccount,
        record: FundingRateRecord,
        events: list[BacktestEvent],
    ) -> None:
        if record.mark_price_at_funding is None:
            raise BacktestDataError("Funding mark price unavailable; no trade-price substitution is allowed.")
        flow = account.apply_funding(
            funding_time=record.funding_time,
            funding_rate=record.funding_rate,
            mark_price=record.mark_price_at_funding,
        )
        position.funding_paid += flow.funding_paid
        position.funding_received += flow.funding_received
        position.funding_event_count += 1
        current = account.position
        assert current is not None
        collateral = max(current.initial_margin + current.net_funding, 1e-12)
        liquidation = estimated_liquidation_price(
            current.direction,
            current.quantity,
            current.entry_price,
            collateral,
            maintenance_model=self.maintenance_model,
        )
        account.position = replace(current, estimated_liquidation_price=liquidation)
        position.estimated_liquidation_price = liquidation
        events.append(BacktestEvent(record.funding_time, "FUNDING_APPLIED", "Realized funding settled before same-timestamp fills.", {"funding_rate": record.funding_rate, "mark_price": record.mark_price_at_funding, "cash_flow": flow.cash_flow}))

    def _process_bar(
        self,
        position: _OpenPerpetualPosition,
        candle: PerpetualCandle,
        mark: MarkPriceCandle,
        account: PerpetualAccount,
        events: list[BacktestEvent],
    ) -> tuple[_OpenPerpetualPosition | None, BacktestTrade | None, float, float]:
        multiplier = 1.0 if position.idea.action == Action.LONG else -1.0
        favorable = multiplier * ((candle.high if multiplier > 0 else candle.low) - position.execution_entry_price) * position.initial_quantity
        adverse = multiplier * ((candle.low if multiplier > 0 else candle.high) - position.execution_entry_price) * position.initial_quantity
        position.mfe = max(position.mfe, favorable, 0.0)
        position.mae = min(position.mae, adverse, 0.0)
        before_fees = position.fees
        before_slippage = position.slippage_cost

        if mark_crossed_liquidation(position.idea.action, mark_low=mark.low, mark_high=mark.high, liquidation_price=position.estimated_liquidation_price):
            trade = self._liquidate(position, account, position.estimated_liquidation_price, candle.close_time, mark.close)
            events.append(BacktestEvent(candle.close_time, "LIQUIDATION", "Mark price crossed the estimated liquidation threshold; liquidation was applied before optimistic same-bar exits.", {"estimated_liquidation_price": position.estimated_liquidation_price}))
            return None, trade, trade.fees - before_fees, trade.slippage_cost - before_slippage

        stop_hit = candle.low <= position.current_stop if position.idea.action == Action.LONG else candle.high >= position.current_stop
        unfilled = position.idea.targets[position.next_target_index :]
        target_hit = any(candle.high >= target if position.idea.action == Action.LONG else candle.low <= target for target in unfilled)
        if stop_hit:
            price = min(position.current_stop, candle.open) if position.idea.action == Action.LONG else max(position.current_stop, candle.open)
            reason = "AMBIGUOUS_STOP_FIRST" if target_hit and self.position_manager is None else "HARD_STOP"
            trade = self._close_remaining(position, account, theoretical_price=price, timestamp=candle.close_time, reason=reason, exit_mark_price=mark.close)
            return None, trade, trade.fees - before_fees, trade.slippage_cost - before_slippage

        if self.position_manager is None:
            count = len(position.idea.targets)
            while position.next_target_index < count:
                target = position.idea.targets[position.next_target_index]
                touched = candle.high >= target if position.idea.action == Action.LONG else candle.low <= target
                if not touched:
                    break
                quantity = position.remaining_quantity if position.next_target_index == count - 1 else min(position.initial_quantity / count, position.remaining_quantity)
                self._apply_exit_fill(position, account, target, quantity)
                position.next_target_index += 1
                events.append(BacktestEvent(candle.close_time, "TARGET_FILLED", f"Trade {position.trade_id} filled TP{position.next_target_index}.", {"quantity": quantity, "target": target}))
                if position.remaining_quantity <= position.initial_quantity * 1e-12:
                    trade = self._finalize_trade(position, account, candle.close_time, f"TP{position.next_target_index}", mark.close)
                    return None, trade, trade.fees - before_fees, trade.slippage_cost - before_slippage
        return position, None, position.fees - before_fees, position.slippage_cost - before_slippage

    def _apply_exit_fill(self, position: _OpenPerpetualPosition, account: PerpetualAccount, theoretical_price: float, quantity: float) -> float:
        execution = apply_execution_costs(theoretical_price, direction=position.idea.action, is_entry=False, assumptions=self.config.costs)
        current = account.position
        if current is None:
            raise BacktestDataError("Cannot fill an exit without an open perpetual position.")
        fraction = min(1.0, quantity / current.quantity)
        fee_rate = self.config.costs.maker_fee_rate if self.config.fee_type == "maker" else self.config.costs.taker_fee_rate
        result = account.close(execution.execution_price, close_fraction=fraction, exit_fee_rate=fee_rate)
        position.gross_pnl += result.gross_trading_pnl
        position.fees += result.exit_fee
        position.spread_cost += execution.spread_cost_per_unit * result.closed_quantity
        position.slippage_cost += execution.slippage_cost_per_unit * result.closed_quantity
        position.exited_quantity += result.closed_quantity
        position.weighted_exit_price += execution.execution_price * result.closed_quantity
        position.remaining_quantity = result.remaining_quantity
        return execution.execution_price

    def _close_remaining(
        self,
        position: _OpenPerpetualPosition,
        account: PerpetualAccount,
        *,
        theoretical_price: float,
        timestamp: datetime,
        reason: str,
        exit_mark_price: float,
    ) -> BacktestTrade:
        self._apply_exit_fill(position, account, theoretical_price, position.remaining_quantity)
        return self._finalize_trade(position, account, timestamp, reason, exit_mark_price)

    def _liquidate(
        self,
        position: _OpenPerpetualPosition,
        account: PerpetualAccount,
        theoretical_price: float,
        timestamp: datetime,
        exit_mark_price: float,
    ) -> BacktestTrade:
        liquidated_quantity = position.remaining_quantity
        self._apply_exit_fill(position, account, max(theoretical_price, 1e-12), liquidated_quantity)
        liquidation_notional = liquidated_quantity * max(theoretical_price, 1e-12)
        liquidation_fee = liquidation_notional * self.margin_config.liquidation_fee_rate
        account.wallet_balance -= liquidation_fee
        position.liquidation_fee += liquidation_fee
        return self._finalize_trade(position, account, timestamp, "LIQUIDATION", exit_mark_price)

    def _finalize_trade(
        self,
        position: _OpenPerpetualPosition,
        account: PerpetualAccount,
        timestamp: datetime,
        reason: str,
        exit_mark_price: float,
    ) -> BacktestTrade:
        net_funding = position.funding_received - position.funding_paid
        net_pnl = account.wallet_balance - position.equity_before
        exit_price = position.weighted_exit_price / position.exited_quantity if position.exited_quantity > 0 else None
        capture = net_pnl / position.mfe if position.mfe > 0 else None
        giveback = max(0.0, position.mfe - net_pnl) if position.mfe > 0 else 0.0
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
            exit_timestamp=timestamp,
            exit_price=exit_price,
            exit_reason=reason,
            requested_leverage=position.idea.requested_leverage,
            approved_leverage=position.risk.approved_leverage,
            account_risk_pct=position.risk.account_risk_pct,
            position_notional=position.risk.position_notional,
            required_margin=position.initial_margin,
            gross_pnl=position.gross_pnl,
            fees=position.fees,
            spread_cost=position.spread_cost,
            slippage_cost=position.slippage_cost,
            funding_cost=position.funding_paid - position.funding_received,
            net_pnl=net_pnl,
            mfe=position.mfe,
            mae=position.mae,
            equity_before=position.equity_before,
            equity_after=account.wallet_balance,
            confidence=position.idea.confidence,
            strategy_reasons=position.idea.reasons,
            risk_reasons=position.perpetual_risk.reasons,
            exposure_seconds=max(0.0, (timestamp - position.entry_timestamp).total_seconds()),
            r_multiple=net_pnl / position.risk.dollar_risk if position.risk.dollar_risk > 0 else None,
            initial_stop=float(position.idea.stop),
            final_stop=position.current_stop,
            position_actions=tuple(position.position_actions),
            partial_exit_count=position.partial_exit_count,
            stop_move_count=position.stop_move_count,
            risk_engine_veto_count=position.risk_engine_veto_count,
            model_versions=tuple(sorted(position.model_versions)),
            mfe_capture_ratio=capture,
            profit_giveback=giveback,
            market_type="PERPETUAL",
            quantity=position.initial_quantity,
            entry_mark_price=position.entry_mark_price,
            exit_mark_price=exit_mark_price,
            initial_margin=position.initial_margin,
            maintenance_margin_estimate=position.maintenance_margin_estimate,
            estimated_liquidation_price=position.estimated_liquidation_price,
            funding_paid=position.funding_paid,
            funding_received=position.funding_received,
            net_funding=net_funding,
            liquidation_fee=position.liquidation_fee,
            maximum_margin_utilization=position.maximum_margin_utilization,
            minimum_liquidation_buffer=position.minimum_liquidation_buffer,
        )

    def _initial_position_state(self, position: _OpenPerpetualPosition, account: PerpetualAccount) -> PositionState:
        snapshot = account.snapshot()
        return PositionState(
            trade_id=position.trade_id,
            symbol=position.idea.symbol,
            direction=position.idea.action,
            entry_time=position.entry_timestamp,
            entry_price=position.execution_entry_price,
            current_price=position.execution_entry_price,
            initial_stop=position.current_stop,
            current_stop=position.current_stop,
            targets=position.idea.targets,
            initial_confidence=position.idea.confidence,
            current_confidence=position.idea.confidence,
            position_size=position.initial_quantity,
            remaining_position_size=position.remaining_quantity,
            approved_leverage=position.risk.approved_leverage,
            unrealized_pnl=0.0,
            realized_pnl=-position.entry_fee,
            current_r=-position.entry_fee / position.risk.dollar_risk if position.risk.dollar_risk else 0.0,
            mfe=0.0,
            mae=0.0,
            bars_in_trade=0,
            original_reasons=position.idea.reasons,
            current_reasons=position.idea.reasons,
            last_position_action=PositionAction.HOLD,
            last_evaluation_time=position.entry_timestamp,
            market_type="PERPETUAL",
            mark_price=snapshot.mark_price,
            mark_to_market_unrealized_pnl=snapshot.unrealized_pnl,
            funding_paid=0.0,
            funding_received=0.0,
            initial_margin=position.initial_margin,
            maintenance_margin_estimate=position.maintenance_margin_estimate,
            estimated_liquidation_price=position.estimated_liquidation_price,
            distance_to_liquidation_pct=distance_to_liquidation_pct(position.idea.action, position.entry_mark_price, position.estimated_liquidation_price),
            liquidation_buffer_to_stop=position.minimum_liquidation_buffer,
            margin_utilization=snapshot.margin_utilization,
        )

    def _update_position_state(self, position: _OpenPerpetualPosition, candle: PerpetualCandle, account: PerpetualAccount) -> _OpenPerpetualPosition:
        state = position.position_state
        current = account.position
        if state is None or current is None:
            raise BacktestDataError("Adaptive perpetual position state is unavailable.")
        state = update_position_state(state, current_price=candle.close, high=candle.high, low=candle.low, timestamp=candle.close_time)
        snapshot = account.snapshot()
        realized = account.wallet_balance - position.equity_before
        total = realized + snapshot.unrealized_pnl
        state = replace(
            state,
            remaining_position_size=current.quantity,
            realized_pnl=realized,
            unrealized_pnl=(1.0 if state.direction == Action.LONG else -1.0) * (candle.close - state.entry_price) * current.quantity,
            current_r=total / position.risk.dollar_risk if position.risk.dollar_risk else 0.0,
            mark_price=snapshot.mark_price,
            mark_to_market_unrealized_pnl=snapshot.unrealized_pnl,
            funding_paid=position.funding_paid,
            funding_received=position.funding_received,
            maintenance_margin_estimate=snapshot.maintenance_margin,
            estimated_liquidation_price=position.estimated_liquidation_price,
            distance_to_liquidation_pct=distance_to_liquidation_pct(state.direction, float(snapshot.mark_price), position.estimated_liquidation_price),
            liquidation_buffer_to_stop=liquidation_buffer_to_stop(state.direction, state.entry_price, state.current_stop, position.estimated_liquidation_price),
            margin_utilization=snapshot.margin_utilization,
        )
        position.position_state = state
        position.mfe = state.mfe
        position.mae = state.mae
        return position

    def _execute_management_action(
        self,
        position: _OpenPerpetualPosition,
        decision: PositionDecision,
        candle: PerpetualCandle,
        mark: MarkPriceCandle,
        account: PerpetualAccount,
        events: list[BacktestEvent],
    ) -> tuple[_OpenPerpetualPosition | None, BacktestTrade | None]:
        state = position.position_state
        if state is None:
            raise BacktestDataError("Adaptive perpetual position state is unavailable.")
        position.model_versions.add(decision.model_version)
        if decision.action in (PositionAction.MOVE_STOP, PositionAction.TRAIL_STOP):
            applied = apply_position_decision(state, decision, execution_timestamp=candle.open_time)
            position.position_state = replace(applied.state, current_price=candle.open)
            position.current_stop = float(decision.new_stop)
            position.stop_move_count += 1
            events.append(BacktestEvent(candle.open_time, "STOP_CHANGED", f"{decision.action.value} set stop to {decision.new_stop}."))
            return position, None
        if decision.action == PositionAction.HOLD:
            position.position_state = apply_position_decision(state, decision).state
            return position, None
        current = account.position
        if current is None:
            raise BacktestDataError("Adaptive exit has no open perpetual position.")
        quantity = current.quantity * decision.close_fraction
        self._apply_exit_fill(position, account, candle.open, quantity)
        if decision.action in (PositionAction.TAKE_PARTIAL_PROFIT, PositionAction.REDUCE_POSITION):
            position.partial_exit_count += 1
            remaining = account.position
            assert remaining is not None
            position.position_state = replace(
                state,
                current_price=candle.open,
                remaining_position_size=remaining.quantity,
                realized_pnl=account.wallet_balance - position.equity_before,
                last_position_action=decision.action,
                current_reasons=decision.human_readable_reasons,
                last_evaluation_time=candle.open_time,
            )
            events.append(BacktestEvent(candle.open_time, "ADAPTIVE_PARTIAL_EXIT", f"{decision.action.value} closed {quantity:.10f} units."))
            return position, None
        return None, self._finalize_trade(position, account, candle.open_time, decision.action.value, mark.open)

    def _assess_managed_stop(self, state: PositionState, decision: PositionDecision):
        assert decision.new_stop is not None and state.mark_price is not None and state.estimated_liquidation_price is not None
        assessment = validate_liquidation_buffer(
            state.direction,
            entry_price=state.entry_price,
            mark_price=state.mark_price,
            stop_price=decision.new_stop,
            liquidation_price=state.estimated_liquidation_price,
            minimum_buffer_pct=self.margin_config.minimum_liquidation_buffer_pct,
            maintenance_model=self.maintenance_model,
        )
        from ..position import PositionRiskAssessment
        return PositionRiskAssessment(assessment.approved, assessment.reasons)

    def _point_in_time_data(self, series: Sequence[Candle], index: int, source: str) -> MarketData:
        view = series[max(0, index + 1 - _FEATURE_LOOKBACK_BARS) : index + 1]
        return self._point_in_time_market_data(view, source=source)

    @staticmethod
    def _stop_gap_hit(position: _OpenPerpetualPosition, price: float) -> bool:
        return price <= position.current_stop if position.idea.action == Action.LONG else price >= position.current_stop

    @staticmethod
    def _mark_liquidated_at_open(position: _OpenPerpetualPosition, mark: float) -> bool:
        return mark <= position.estimated_liquidation_price if position.idea.action == Action.LONG else mark >= position.estimated_liquidation_price

    @staticmethod
    def _closed_event(trade: BacktestTrade) -> BacktestEvent:
        return BacktestEvent(trade.exit_timestamp or trade.entry_timestamp, "POSITION_CLOSED", f"Trade {trade.id} closed: {trade.exit_reason}.", {"net_pnl": trade.net_pnl})

    def _minimum_buffer(self, position: _OpenPerpetualPosition, mark: float) -> float:
        del mark
        current = liquidation_buffer_to_stop(position.idea.action, position.execution_entry_price, position.current_stop, position.estimated_liquidation_price)
        if position.minimum_liquidation_buffer is None:
            return current
        return min(position.minimum_liquidation_buffer, current)

    def _assert_perpetual_invariants(self, result: BacktestResult) -> None:
        if result.integrity.market_type != "PERPETUAL":
            raise RuntimeError("Perpetual result lost its explicit market type.")
        for trade in result.trades:
            if trade.market_type != "PERPETUAL" or trade.quantity is None:
                raise RuntimeError("Perpetual journal fields are incomplete.")
            expected = trade.gross_pnl - trade.fees + trade.net_funding - trade.liquidation_fee
            if not math.isclose(trade.net_pnl, expected, rel_tol=1e-9, abs_tol=1e-7):
                raise RuntimeError("Perpetual trade PnL does not reconcile with fees/funding/liquidation.")
            if trade.approved_leverage not in ALLOWED_LEVERAGE:
                raise RuntimeError("Unsupported perpetual leverage was recorded.")


__all__ = ["CHALLENGER_B_PERP_VERSION", "PerpetualBacktestEngine"]
