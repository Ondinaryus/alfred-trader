"""Typed contracts shared by the event-driven backtester and its reports.

Rates and percentages in these models use decimal fractions: ``0.10`` means
10%. Money values are denominated in the configured account currency (USDT in
the initial Binance implementation).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Mapping

from ..domain import Action


SUPPORTED_BACKTEST_TIMEFRAMES = frozenset({"5m", "15m", "1h", "4h"})
FeeType = Literal["maker", "taker"]
BASELINE_A_VERSION = "baseline-a-v1-fixed-entry-fixed-sl-tp123"
CHALLENGER_B_VERSION = "challenger-b-v1-fixed-entry-adaptive-exit"
CHALLENGER_C_VERSION = "challenger-c-v1-ml-entry-adaptive-exit"
BASELINE_A_PERP_VERSION = "baseline-a-perp-v1-fixed-entry-fixed-sl-tp123"


def _finite_non_negative(value: float, name: str) -> None:
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and non-negative.")


def _as_utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class CostAssumptions:
    """Explicit generic trading-cost assumptions, not an exchange fee claim."""

    maker_fee_rate: float = 0.0002
    taker_fee_rate: float = 0.0005
    spread_bps: float = 2.0
    slippage_bps: float = 1.0

    def __post_init__(self) -> None:
        _finite_non_negative(self.maker_fee_rate, "maker_fee_rate")
        _finite_non_negative(self.taker_fee_rate, "taker_fee_rate")
        _finite_non_negative(self.spread_bps, "spread_bps")
        _finite_non_negative(self.slippage_bps, "slippage_bps")


@dataclass(frozen=True)
class BacktestConfig:
    """Run configuration for one symbol and one chronological candle series."""

    symbol: str
    timeframe: str
    start: datetime
    end: datetime
    starting_equity: float = 10_000.0
    risk_per_trade: float = 0.005
    hard_max_leverage: int = 10
    execution_delay_bars: int = 1
    warmup_bars: int = 30
    fee_type: FeeType = "taker"
    costs: CostAssumptions = field(default_factory=CostAssumptions)
    market_type: Literal["SPOT", "PERPETUAL"] = "SPOT"

    def __post_init__(self) -> None:
        normalized_symbol = self.symbol.strip().upper()
        if not normalized_symbol or not normalized_symbol.isalnum():
            raise ValueError("symbol must contain only letters and numbers.")
        if self.timeframe not in SUPPORTED_BACKTEST_TIMEFRAMES:
            raise ValueError(f"Unsupported backtest timeframe: {self.timeframe}.")
        start = _as_utc(self.start, "start")
        end = _as_utc(self.end, "end")
        if start >= end:
            raise ValueError("start must be before end.")
        if not math.isfinite(self.starting_equity) or self.starting_equity <= 0:
            raise ValueError("starting_equity must be finite and positive.")
        if not math.isfinite(self.risk_per_trade) or not 0 <= self.risk_per_trade <= 1:
            raise ValueError("risk_per_trade must be between 0 and 1.")
        if not 1 <= self.hard_max_leverage <= 10:
            raise ValueError("hard_max_leverage must be between 1 and 10.")
        if self.execution_delay_bars < 1:
            raise ValueError(
                "execution_delay_bars must be at least 1 to prevent same-close fills."
            )
        if self.warmup_bars < 2:
            raise ValueError("warmup_bars must be at least 2.")
        if self.fee_type not in ("maker", "taker"):
            raise ValueError("fee_type must be 'maker' or 'taker'.")
        if self.market_type not in ("SPOT", "PERPETUAL"):
            raise ValueError("market_type must be 'SPOT' or 'PERPETUAL'.")
        object.__setattr__(self, "symbol", normalized_symbol)
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)


@dataclass(frozen=True)
class BacktestTrade:
    """One completed simulated trade and its full auditable journal record.

    ``gross_pnl`` uses actual execution prices, which already embed spread and
    slippage. The separate cost fields are diagnostic attribution and must not
    be subtracted from gross PnL a second time. Net PnL subtracts fees and any
    modeled funding cost. ``entry_price`` is the strategy's signal-close price,
    ``theoretical_entry_price`` is the later candle open before costs, and
    ``execution_price`` is that open after spread and slippage.
    """

    id: str
    symbol: str
    timeframe: str
    direction: Action
    signal_timestamp: datetime
    entry_timestamp: datetime
    entry_price: float
    theoretical_entry_price: float
    execution_price: float
    stop: float
    targets: tuple[float, ...]
    exit_timestamp: datetime | None
    exit_price: float | None
    exit_reason: str | None
    requested_leverage: int
    approved_leverage: int
    account_risk_pct: float
    position_notional: float
    required_margin: float
    gross_pnl: float
    fees: float
    spread_cost: float
    slippage_cost: float
    funding_cost: float | None
    net_pnl: float
    mfe: float
    mae: float
    equity_before: float
    equity_after: float
    confidence: float
    strategy_reasons: tuple[str, ...]
    risk_reasons: tuple[str, ...]
    exposure_seconds: float
    r_multiple: float | None
    initial_stop: float | None = None
    final_stop: float | None = None
    position_actions: tuple[str, ...] = ()
    partial_exit_count: int = 0
    stop_move_count: int = 0
    risk_engine_veto_count: int = 0
    model_versions: tuple[str, ...] = ()
    mfe_capture_ratio: float | None = None
    profit_giveback: float = 0.0
    exit_efficiency: float | None = None
    market_type: str = "SPOT"
    quantity: float | None = None
    entry_mark_price: float | None = None
    exit_mark_price: float | None = None
    initial_margin: float | None = None
    maintenance_margin_estimate: float | None = None
    estimated_liquidation_price: float | None = None
    funding_paid: float = 0.0
    funding_received: float = 0.0
    net_funding: float = 0.0
    liquidation_fee: float = 0.0
    maximum_margin_utilization: float | None = None
    minimum_liquidation_buffer: float | None = None

    @property
    def trade_id(self) -> str:
        """Readable alias for consumers that prefer ``trade_id`` over ``id``."""

        return self.id


@dataclass(frozen=True)
class EquityPoint:
    """Account state after an event; drawdown is a non-negative fraction."""

    timestamp: datetime
    equity: float
    peak_equity: float
    drawdown: float
    realized_pnl: float
    fees: float
    slippage_cost: float
    trade_count: int
    wallet_balance: float | None = None
    unrealized_pnl: float = 0.0
    margin_used: float = 0.0
    available_margin: float | None = None


@dataclass(frozen=True)
class BacktestMetrics:
    """Summary statistics for a completed simulation.

    ``average_loss`` and ``worst_trade`` retain their negative signs. Profit
    factor and risk-adjusted ratios are ``None`` when they are not meaningful.
    """

    starting_equity: float
    ending_equity: float
    net_pnl: float
    total_return_pct: float
    trade_count: int
    winning_trades: int
    losing_trades: int
    win_rate: float | None
    average_win: float | None
    average_loss: float | None
    expectancy: float | None
    profit_factor: float | None
    max_drawdown: float
    average_r_multiple: float | None
    best_trade: float | None
    worst_trade: float | None
    total_fees: float
    total_estimated_slippage: float
    exposure_time_pct: float | None
    sharpe_ratio: float | None
    sortino_ratio: float | None
    turnover: float = 0.0
    average_trade_duration_seconds: float | None = None
    # Kept under its Phase 3 API name; calculated as portfolio PnL divided by
    # portfolio MFE over trades with positive MFE, not an unstable mean of ratios.
    average_mfe_capture_ratio: float | None = None
    total_profit_giveback: float = 0.0
    average_exit_efficiency: float | None = None
    exit_action_counts: tuple[tuple[str, int], ...] = ()
    partial_exit_count: int = 0
    stop_move_count: int = 0
    risk_engine_veto_count: int = 0
    total_funding_paid: float = 0.0
    total_funding_received: float = 0.0
    net_funding: float = 0.0
    liquidation_count: int = 0
    liquidation_loss: float = 0.0
    maximum_margin_utilization: float | None = None
    mark_to_market_max_drawdown: float | None = None
    average_liquidation_buffer: float | None = None
    minimum_liquidation_buffer: float | None = None


@dataclass(frozen=True)
class BenchmarkMetrics:
    """Unleveraged buy-and-hold context over the same candle interval."""

    starting_price: float
    ending_price: float
    total_return_pct: float
    max_drawdown: float


@dataclass(frozen=True)
class IntegrityReport:
    """Plain disclosure of what a run did and did not simulate."""

    look_ahead_protection: bool = True
    historical_data: str = "Binance public candles"
    fees: str = "modeled"
    spread: str = "modeled"
    slippage: str = "modeled"
    funding: str = "funding_costs_not_modeled"
    latency: str = "modeled with configurable whole-bar delay"
    intrabar_ambiguity: str = "conservative adverse-outcome-first policy"
    survivorship_bias: str = "not fully addressed in this MVP"
    point_in_time_news: str = "not applicable / not implemented"
    market_type: str = "SPOT"
    mark_price: str = "not applicable in spot mode"
    margin_mode: str = "not applicable in spot mode"
    maintenance_margin_model: str = "not applicable in spot mode"
    limitations: tuple[str, ...] = (
        "Historical funding is not modeled.",
        "OHLC candles do not reveal the true intrabar price path.",
        "Partial order fills, order-book depth, and market impact are not modeled.",
        "One exchange's public candles are not a consolidated market view.",
        "SHORT trades are synthetic; borrow availability and perpetual mechanics are not modeled.",
    )


@dataclass(frozen=True)
class BacktestEvent:
    """A chronological audit event emitted by the simulation."""

    timestamp: datetime
    event_type: str
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BacktestResult:
    """Complete result returned by a backtest run."""

    config: BacktestConfig
    trades: tuple[BacktestTrade, ...]
    equity_curve: tuple[EquityPoint, ...]
    metrics: BacktestMetrics
    benchmark: BenchmarkMetrics
    integrity: IntegrityReport
    events: tuple[BacktestEvent, ...] = ()
    strategy_variant: str = BASELINE_A_VERSION
    model_versions: tuple[str, ...] = ()
