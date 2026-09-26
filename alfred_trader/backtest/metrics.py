"""Pure performance calculations for ALFRED backtests.

Sharpe and Sortino use arithmetic per-bar returns, a zero annual risk-free rate
by default, and 365-day crypto-market annualization. Their input must represent
one observation per configured bar; irregular trade-only returns are not a
valid substitute. Fewer than 30 observations, non-finite data, zero
dispersion, or no downside dispersion produce ``None`` rather than a misleading
number. Aggregate backtest metrics also suppress both ratios until at least five
trades have completed.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace
from datetime import datetime
from statistics import fmean, stdev
from typing import Iterable, Sequence

from ..domain import Candle
from .models import (
    BacktestMetrics,
    BacktestTrade,
    BenchmarkMetrics,
    EquityPoint,
)


PERIODS_PER_YEAR: dict[str, int] = {
    "5m": 365 * 24 * 12,
    "15m": 365 * 24 * 4,
    "1h": 365 * 24,
    "4h": 365 * 6,
}
MIN_RISK_ADJUSTED_OBSERVATIONS = 30


def max_drawdown(equity_values: Iterable[float]) -> float:
    """Return peak-to-trough maximum drawdown as a non-negative fraction."""

    values = [float(value) for value in equity_values]
    if not values:
        return 0.0
    if any(not math.isfinite(value) for value in values):
        raise ValueError("Equity values must be finite.")
    if values[0] <= 0:
        raise ValueError("Initial equity must be positive.")

    peak = values[0]
    maximum = 0.0
    for value in values:
        peak = max(peak, value)
        maximum = max(maximum, (peak - value) / peak)
    return maximum


def _validated_returns(returns: Iterable[float], min_observations: int) -> list[float] | None:
    values = [float(value) for value in returns]
    required = max(2, min_observations)
    if len(values) < required:
        return None
    if any(not math.isfinite(value) for value in values):
        return None
    return values


def annualized_sharpe(
    returns: Iterable[float],
    timeframe: str,
    *,
    annual_risk_free_rate: float = 0.0,
    min_observations: int = MIN_RISK_ADJUSTED_OBSERVATIONS,
) -> float | None:
    """Annualized Sharpe ratio from equally spaced arithmetic bar returns."""

    periods = PERIODS_PER_YEAR.get(timeframe)
    values = _validated_returns(returns, min_observations)
    if periods is None or values is None:
        return None
    if not math.isfinite(annual_risk_free_rate) or annual_risk_free_rate <= -1:
        return None
    per_period_risk_free = (1.0 + annual_risk_free_rate) ** (1.0 / periods) - 1.0
    excess = [value - per_period_risk_free for value in values]
    dispersion = stdev(excess)
    if not math.isfinite(dispersion) or dispersion <= 0:
        return None
    ratio = fmean(excess) / dispersion * math.sqrt(periods)
    return ratio if math.isfinite(ratio) else None


def annualized_sortino(
    returns: Iterable[float],
    timeframe: str,
    *,
    annual_risk_free_rate: float = 0.0,
    min_observations: int = MIN_RISK_ADJUSTED_OBSERVATIONS,
) -> float | None:
    """Annualized Sortino ratio using target downside deviation.

    The minimum acceptable return is the per-period risk-free rate. Downside
    deviation is ``sqrt(mean(min(excess_return, 0)^2))`` over all observations.
    """

    periods = PERIODS_PER_YEAR.get(timeframe)
    values = _validated_returns(returns, min_observations)
    if periods is None or values is None:
        return None
    if not math.isfinite(annual_risk_free_rate) or annual_risk_free_rate <= -1:
        return None
    per_period_risk_free = (1.0 + annual_risk_free_rate) ** (1.0 / periods) - 1.0
    excess = [value - per_period_risk_free for value in values]
    downside_deviation = math.sqrt(fmean(min(value, 0.0) ** 2 for value in excess))
    if not math.isfinite(downside_deviation) or downside_deviation <= 0:
        return None
    ratio = fmean(excess) / downside_deviation * math.sqrt(periods)
    return ratio if math.isfinite(ratio) else None


def calculate_benchmark(prices: Sequence[float | Candle]) -> BenchmarkMetrics:
    """Calculate unleveraged close-to-close buy-and-hold context."""

    close_prices = [
        float(item.close) if isinstance(item, Candle) else float(item) for item in prices
    ]
    if len(close_prices) < 2:
        raise ValueError("At least two prices are required for a benchmark.")
    if any(not math.isfinite(value) or value <= 0 for value in close_prices):
        raise ValueError("Benchmark prices must be finite and positive.")
    starting_price = close_prices[0]
    ending_price = close_prices[-1]
    return BenchmarkMetrics(
        starting_price=starting_price,
        ending_price=ending_price,
        total_return_pct=ending_price / starting_price - 1.0,
        max_drawdown=max_drawdown(close_prices),
    )


def _equity_returns(starting_equity: float, equity_curve: Sequence[EquityPoint]) -> list[float]:
    values = [starting_equity, *(point.equity for point in equity_curve)]
    returns: list[float] = []
    for previous, current in zip(values, values[1:]):
        if previous <= 0 or not math.isfinite(previous) or not math.isfinite(current):
            return []
        returns.append(current / previous - 1.0)
    return returns


def calculate_backtest_metrics(
    trades: Sequence[BacktestTrade],
    equity_curve: Sequence[EquityPoint],
    *,
    starting_equity: float,
    timeframe: str,
) -> BacktestMetrics:
    """Summarize completed trades and a per-bar equity curve."""

    if not math.isfinite(starting_equity) or starting_equity <= 0:
        raise ValueError("starting_equity must be finite and positive.")

    pnls = [trade.net_pnl for trade in trades]
    wins = [pnl for pnl in pnls if pnl > 0]
    losses = [pnl for pnl in pnls if pnl < 0]
    ending_equity = equity_curve[-1].equity if equity_curve else starting_equity + sum(pnls)
    reconciled_equity = starting_equity + sum(pnls)
    if not math.isclose(ending_equity, reconciled_equity, rel_tol=1e-9, abs_tol=1e-8):
        raise ValueError(
            "Ending equity does not reconcile with starting equity plus completed-trade net PnL."
        )
    net_pnl = ending_equity - starting_equity

    profit_factor: float | None
    if losses:
        profit_factor = sum(wins) / abs(sum(losses))
    else:
        profit_factor = None

    r_multiples = [
        trade.r_multiple
        for trade in trades
        if trade.r_multiple is not None and math.isfinite(trade.r_multiple)
    ]
    equity_values = [starting_equity, *(point.equity for point in equity_curve)]
    returns = _equity_returns(starting_equity, equity_curve)

    exposure_time_pct: float | None = None
    if len(equity_curve) >= 2:
        observed_seconds = (
            equity_curve[-1].timestamp - equity_curve[0].timestamp
        ).total_seconds()
        if observed_seconds > 0:
            # Include the first bar's duration; point timestamps are bar closes.
            observed_seconds += _timeframe_seconds(timeframe)
            exposure_time_pct = min(
                1.0,
                max(0.0, sum(max(0.0, trade.exposure_seconds) for trade in trades) / observed_seconds),
            )

    enough_trades_for_ratios = len(trades) >= 5
    # Portfolio MFE capture is weighted by the actual favorable opportunity.
    # An arithmetic mean of per-trade ratios is unstable when one trade has a
    # near-zero MFE: a small losing PnL can otherwise dominate the entire
    # report. Losing trades remain in the numerator, so poor capture is not
    # hidden; trades with no positive MFE are not mathematically applicable.
    capture_trades = [
        trade
        for trade in trades
        if math.isfinite(trade.mfe)
        and math.isfinite(trade.net_pnl)
        and trade.mfe > 0
    ]
    capture_denominator = sum(trade.mfe for trade in capture_trades)
    portfolio_capture_ratio = (
        sum(trade.net_pnl for trade in capture_trades) / capture_denominator
        if capture_denominator > 0
        else None
    )
    efficiencies = [
        trade.exit_efficiency
        for trade in trades
        if trade.exit_efficiency is not None and math.isfinite(trade.exit_efficiency)
    ]
    action_counts = Counter(
        action for trade in trades for action in trade.position_actions
    )
    liquidation_buffers = [
        trade.minimum_liquidation_buffer
        for trade in trades
        if trade.minimum_liquidation_buffer is not None
        and math.isfinite(trade.minimum_liquidation_buffer)
    ]
    margin_utilizations = [
        point.margin_used / point.equity
        for point in equity_curve
        if point.equity > 0 and math.isfinite(point.margin_used)
    ]
    margin_utilizations.extend(
        trade.maximum_margin_utilization
        for trade in trades
        if trade.maximum_margin_utilization is not None
        and math.isfinite(trade.maximum_margin_utilization)
    )
    has_mark_to_market = any(point.wallet_balance is not None for point in equity_curve)
    return BacktestMetrics(
        starting_equity=starting_equity,
        ending_equity=ending_equity,
        net_pnl=net_pnl,
        total_return_pct=net_pnl / starting_equity,
        trade_count=len(trades),
        winning_trades=len(wins),
        losing_trades=len(losses),
        win_rate=len(wins) / len(trades) if trades else None,
        average_win=fmean(wins) if wins else None,
        average_loss=fmean(losses) if losses else None,
        expectancy=fmean(pnls) if pnls else None,
        profit_factor=profit_factor,
        max_drawdown=max_drawdown(equity_values),
        average_r_multiple=fmean(r_multiples) if r_multiples else None,
        best_trade=max(pnls) if pnls else None,
        worst_trade=min(pnls) if pnls else None,
        total_fees=sum(trade.fees for trade in trades),
        total_estimated_slippage=sum(trade.slippage_cost for trade in trades),
        exposure_time_pct=exposure_time_pct,
        sharpe_ratio=annualized_sharpe(returns, timeframe) if enough_trades_for_ratios else None,
        sortino_ratio=annualized_sortino(returns, timeframe) if enough_trades_for_ratios else None,
        turnover=sum(2.0 * trade.position_notional for trade in trades) / starting_equity,
        average_trade_duration_seconds=(
            fmean(trade.exposure_seconds for trade in trades) if trades else None
        ),
        average_mfe_capture_ratio=portfolio_capture_ratio,
        total_profit_giveback=sum(trade.profit_giveback for trade in trades),
        average_exit_efficiency=fmean(efficiencies) if efficiencies else None,
        exit_action_counts=tuple(sorted(action_counts.items())),
        partial_exit_count=sum(trade.partial_exit_count for trade in trades),
        stop_move_count=sum(trade.stop_move_count for trade in trades),
        risk_engine_veto_count=sum(trade.risk_engine_veto_count for trade in trades),
        total_funding_paid=sum(trade.funding_paid for trade in trades),
        total_funding_received=sum(trade.funding_received for trade in trades),
        net_funding=sum(trade.net_funding for trade in trades),
        liquidation_count=sum(trade.exit_reason == "LIQUIDATION" for trade in trades),
        liquidation_loss=sum(
            min(0.0, trade.net_pnl)
            for trade in trades
            if trade.exit_reason == "LIQUIDATION"
        ),
        maximum_margin_utilization=(
            max(margin_utilizations) if margin_utilizations else None
        ),
        mark_to_market_max_drawdown=(
            max_drawdown(equity_values) if has_mark_to_market else None
        ),
        average_liquidation_buffer=(
            fmean(liquidation_buffers) if liquidation_buffers else None
        ),
        minimum_liquidation_buffer=(
            min(liquidation_buffers) if liquidation_buffers else None
        ),
    )


def annotate_exit_efficiency(
    trades: Sequence[BacktestTrade],
    candles: Sequence[Candle],
    *,
    diagnostic_horizon_bars: int = 12,
) -> tuple[BacktestTrade, ...]:
    """Add a post-trade-only exit diagnostic from later candle closes.

    This function is deliberately called only after the chronological simulation
    has finished. It is not reachable from either Entry or Exit Brain features.
    """

    if diagnostic_horizon_bars <= 0:
        raise ValueError("diagnostic_horizon_bars must be positive.")
    result: list[BacktestTrade] = []
    for trade in trades:
        if trade.exit_timestamp is None or trade.exit_price is None:
            result.append(trade)
            continue
        future_closes = [
            candle.close
            for candle in candles
            if candle.close_time > trade.exit_timestamp
        ][:diagnostic_horizon_bars]
        direction = 1.0 if trade.direction.value == "LONG" else -1.0
        actual_return = direction * (
            trade.exit_price - trade.execution_price
        ) / trade.execution_price
        candidates = [actual_return]
        candidates.extend(
            direction * (price - trade.execution_price) / trade.execution_price
            for price in future_closes
        )
        best = max(candidates)
        efficiency = actual_return / best if best > 0 else None
        result.append(replace(trade, exit_efficiency=efficiency))
    return tuple(result)


def _timeframe_seconds(timeframe: str) -> int:
    periods = PERIODS_PER_YEAR.get(timeframe)
    return round(365 * 24 * 60 * 60 / periods) if periods else 0
