import csv
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import StringIO

import pytest

from alfred_trader.backtest.metrics import (
    annualized_sharpe,
    annualized_sortino,
    calculate_backtest_metrics,
    calculate_benchmark,
    max_drawdown,
)
from alfred_trader.backtest.models import BacktestTrade, EquityPoint, IntegrityReport
from alfred_trader.backtest.report import export_trades_csv, integrity_to_text, trades_to_csv
from alfred_trader.domain import Action


START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _trade(identifier: str, pnl: float, index: int, *, r_multiple: float | None = None):
    entered = START + timedelta(hours=index)
    return BacktestTrade(
        id=identifier,
        symbol="BTCUSDT",
        timeframe="1h",
        direction=Action.LONG,
        signal_timestamp=entered - timedelta(hours=1),
        entry_timestamp=entered,
        entry_price=100.01,
        theoretical_entry_price=100.0,
        execution_price=100.01,
        stop=95.0,
        targets=(107.5, 110.0, 115.0),
        exit_timestamp=entered + timedelta(hours=1),
        exit_price=101.0,
        exit_reason="TP1" if pnl > 0 else "STOP",
        requested_leverage=5,
        approved_leverage=3,
        account_risk_pct=0.005,
        position_notional=1_000.0,
        required_margin=1_000.0 / 3.0,
        gross_pnl=pnl + 1.0,
        fees=1.0,
        spread_cost=0.2,
        slippage_cost=0.3,
        funding_cost=None,
        net_pnl=pnl,
        mfe=max(pnl, 0.0),
        mae=min(pnl, 0.0),
        equity_before=10_000.0,
        equity_after=10_000.0 + pnl,
        confidence=0.75,
        strategy_reasons=("transparent rule",),
        risk_reasons=("risk based sizing",),
        exposure_seconds=3_600.0,
        r_multiple=r_multiple,
    )


def _point(index: int, equity: float, peak: float, trade_count: int) -> EquityPoint:
    return EquityPoint(
        timestamp=START + timedelta(hours=index),
        equity=equity,
        peak_equity=peak,
        drawdown=(peak - equity) / peak,
        realized_pnl=equity - 10_000.0,
        fees=float(trade_count),
        slippage_cost=trade_count * 0.3,
        trade_count=trade_count,
    )


def test_max_drawdown_is_peak_to_later_trough():
    assert max_drawdown([100.0, 120.0, 90.0, 110.0, 80.0]) == pytest.approx(1 / 3)


def test_win_rate_profit_factor_and_equity_are_calculated_correctly():
    trades = (
        _trade("one", 100.0, 1, r_multiple=2.0),
        _trade("two", -50.0, 2, r_multiple=-1.0),
        _trade("three", 0.0, 3, r_multiple=0.0),
    )
    curve = (
        _point(0, 10_000.0, 10_000.0, 0),
        _point(1, 10_100.0, 10_100.0, 1),
        _point(2, 10_050.0, 10_100.0, 2),
        _point(3, 10_050.0, 10_100.0, 3),
    )
    metrics = calculate_backtest_metrics(
        trades, curve, starting_equity=10_000.0, timeframe="1h"
    )

    assert metrics.ending_equity == pytest.approx(10_050.0)
    assert metrics.net_pnl == pytest.approx(50.0)
    assert metrics.win_rate == pytest.approx(1 / 3)
    assert metrics.profit_factor == pytest.approx(2.0)
    assert metrics.expectancy == pytest.approx(50 / 3)
    assert metrics.max_drawdown == pytest.approx(50 / 10_100)
    assert metrics.average_r_multiple == pytest.approx(1 / 3)
    assert metrics.sharpe_ratio is None  # Fewer than five completed trades.
    assert metrics.sortino_ratio is None


def test_portfolio_mfe_capture_is_opportunity_weighted_and_keeps_losses_visible():
    first = _trade("one", 10.0, 1)
    second = _trade("two", -5.0, 2)
    first = replace(first, mfe=20.0)
    second = replace(second, mfe=10.0)
    curve = (
        _point(1, 10_010.0, 10_010.0, 1),
        _point(2, 10_005.0, 10_010.0, 2),
    )

    metrics = calculate_backtest_metrics(
        (first, second), curve, starting_equity=10_000.0, timeframe="1h"
    )

    assert metrics.average_mfe_capture_ratio == pytest.approx(5.0 / 30.0)


def test_metrics_reject_an_unreconciled_final_equity():
    with pytest.raises(ValueError, match="reconcile"):
        calculate_backtest_metrics(
            (_trade("one", 100.0, 1),),
            (_point(1, 10_090.0, 10_090.0, 1),),
            starting_equity=10_000.0,
            timeframe="1h",
        )


def test_risk_adjusted_metrics_handle_small_or_invalid_samples_safely():
    assert annualized_sharpe([0.01] * 29, "1h") is None
    assert annualized_sharpe([0.01] * 30, "1h") is None  # zero sample dispersion
    assert annualized_sharpe([0.01] * 29 + [float("nan")], "1h") is None
    assert annualized_sortino([0.01] * 30, "1h") is None  # no downside

    varied = [0.001, -0.0005] * 15
    assert annualized_sharpe(varied, "1h") is not None
    assert annualized_sortino(varied, "1h") is not None


def test_buy_and_hold_benchmark_return_and_drawdown():
    benchmark = calculate_benchmark([100.0, 120.0, 90.0, 110.0])
    assert benchmark.total_return_pct == pytest.approx(0.10)
    assert benchmark.max_drawdown == pytest.approx(0.25)


def test_trade_journal_csv_includes_every_field_and_round_trips_reasons():
    text = trades_to_csv([_trade("trade-1", 100.0, 1)])
    rows = list(csv.DictReader(StringIO(text)))
    assert len(rows) == 1
    assert set(rows[0]) == set(BacktestTrade.__dataclass_fields__)
    assert rows[0]["id"] == "trade-1"
    assert rows[0]["direction"] == "LONG"
    assert "transparent rule" in rows[0]["strategy_reasons"]
    assert rows[0]["funding_cost"] == ""


def test_trade_journal_exports_to_csv_file(tmp_path):
    destination = tmp_path / "reports" / "trades.csv"
    exported = export_trades_csv([_trade("trade-1", 100.0, 1)], destination)
    assert exported == destination.resolve()
    assert "trade-1" in destination.read_text(encoding="utf-8")


def test_integrity_report_makes_limitations_visible():
    text = integrity_to_text(IntegrityReport())
    assert "LOOK-AHEAD PROTECTION: ON" in text
    assert "funding_costs_not_modeled" in text
    assert "INTRABAR AMBIGUITY" in text
    assert "Partial order fills" in text
