"""Event-driven backtesting contracts and pure support utilities."""

from .costs import (
    FUNDING_COSTS_NOT_MODELED,
    ExecutionCostBreakdown,
    FundingCostModel,
    UnmodeledFundingCostModel,
    apply_execution_costs,
    calculate_fee,
)
from .adaptive import AdaptiveBacktestEngine, ChallengerBEngine, ChallengerCEngine
from .engine import BacktestDataError, BacktestEngine
from .perpetual import CHALLENGER_B_PERP_VERSION, PerpetualBacktestEngine
from .metrics import (
    PERIODS_PER_YEAR,
    annualized_sharpe,
    annualized_sortino,
    annotate_exit_efficiency,
    calculate_backtest_metrics,
    calculate_benchmark,
    max_drawdown,
)
from .models import (
    BASELINE_A_VERSION,
    BASELINE_A_PERP_VERSION,
    CHALLENGER_B_VERSION,
    CHALLENGER_C_VERSION,
    BacktestConfig,
    BacktestEvent,
    BacktestMetrics,
    BacktestResult,
    BacktestTrade,
    BenchmarkMetrics,
    CostAssumptions,
    EquityPoint,
    IntegrityReport,
)
from .report import (
    export_trades_csv,
    integrity_to_dict,
    integrity_to_text,
    trades_to_csv,
)
from .walk_forward import (
    WalkForwardSplit,
    WalkForwardWindow,
    generate_walk_forward_windows,
    split_walk_forward,
)

__all__ = [
    "FUNDING_COSTS_NOT_MODELED",
    "BASELINE_A_VERSION",
    "BASELINE_A_PERP_VERSION",
    "CHALLENGER_B_PERP_VERSION",
    "CHALLENGER_B_VERSION",
    "CHALLENGER_C_VERSION",
    "PERIODS_PER_YEAR",
    "BacktestConfig",
    "AdaptiveBacktestEngine",
    "BacktestDataError",
    "BacktestEngine",
    "PerpetualBacktestEngine",
    "BacktestEvent",
    "BacktestMetrics",
    "BacktestResult",
    "BacktestTrade",
    "BenchmarkMetrics",
    "ChallengerBEngine",
    "ChallengerCEngine",
    "CostAssumptions",
    "EquityPoint",
    "ExecutionCostBreakdown",
    "FundingCostModel",
    "IntegrityReport",
    "UnmodeledFundingCostModel",
    "WalkForwardSplit",
    "WalkForwardWindow",
    "annualized_sharpe",
    "annualized_sortino",
    "annotate_exit_efficiency",
    "apply_execution_costs",
    "calculate_backtest_metrics",
    "calculate_benchmark",
    "calculate_fee",
    "export_trades_csv",
    "generate_walk_forward_windows",
    "integrity_to_dict",
    "integrity_to_text",
    "max_drawdown",
    "split_walk_forward",
    "trades_to_csv",
]
