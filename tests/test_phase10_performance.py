"""Read-only V2 performance; all SQLite fixtures and CLI inputs are temporary."""

from __future__ import annotations

from datetime import timedelta
import hashlib
import json
import subprocess
import sys

import pytest

from alfred_trader.phase9.contracts import ShadowTrack
from alfred_trader.phase9.store import ShadowStore
from alfred_trader.phase10.performance import PerformanceEngine
from alfred_trader.phase10.position_contracts import OutcomeQuality
from alfred_trader.phase10.position_store import PositionOutcomeStore
from test_phase10_position_outcomes import _make_outcome, T0


@pytest.fixture
def databases(tmp_path):
    outcomes = PositionOutcomeStore(tmp_path / "v2.sqlite3")
    phase9 = ShadowStore(tmp_path / "phase9.sqlite3")
    return outcomes, phase9


def add(databases, identity, pnl, *, track=ShadowTrack.BASELINE,
        quality=OutcomeQuality.COMPLETE, **overrides):
    fees = 0.2
    fields = dict(position_outcome_id=f"outcome-{identity}", position_id=identity,
                  track=track, net_pnl=pnl, gross_pnl=pnl + fees,
                  entry_fee=.1, exit_fees=.1, total_fees=fees,
                  estimated_slippage=.1, dollar_risk=2, r_multiple=pnl / 2,
                  mfe=10, mae=-2, duration_seconds=60, quality=quality)
    fields.update(overrides)
    outcome = _make_outcome(**fields)
    databases[0].save_position_outcome(outcome)
    return outcome


def report(databases):
    return PerformanceEngine(databases[0].path, databases[1].path).report()


def test_complete_only_profitability_counts_r_and_costs(databases):
    add(databases, "win", 10)
    add(databases, "loss", -5)
    add(databases, "flat", 0)
    add(databases, "partial", 1000, quality=OutcomeQuality.PARTIAL)
    add(databases, "invalid", -1000, quality=OutcomeQuality.INVALID)
    track = report(databases)["tracks"]["BASELINE"]
    assert track["quality_counts"] == {"COMPLETE": 3, "PARTIAL": 1, "INVALID": 1}
    headline = track["headline"]
    assert headline["closed_complete_trades"] == 3
    assert (headline["wins"], headline["losses"], headline["breakeven"]) == (1, 1, 1)
    assert headline["win_rate"] == 1 / 3
    assert headline["net_pnl"] == 5
    assert headline["gross_pnl"] == pytest.approx(5.6)
    assert headline["fees"] == pytest.approx(.6)
    assert headline["slippage_attribution"] == pytest.approx(.3)
    assert headline["average_trade_pnl"] == 5 / 3
    assert headline["average_r"] == headline["expectancy_r"] == 2.5 / 3
    assert headline["profit_factor"] == 2
    assert headline["best_trade"] == {"position_id": "win", "net_pnl": 10}
    assert headline["worst_trade"] == {"position_id": "loss", "net_pnl": -5}
    assert headline["average_duration_seconds"] == 60
    assert headline["average_mfe"] == 10
    assert headline["average_mae"] == -2
    assert headline["mfe_capture"] == 5 / 30


@pytest.mark.parametrize("values,expected,status", [([], None, "NO_TRADES"),
    ([2, 4], None, "NO_LOSSES"), ([0, 0], None, "NO_LOSSES"),
    ([-2, -4], 0.0, "DEFINED"), ([2, -4], .5, "DEFINED")])
def test_profit_factor_edges(databases, values, expected, status):
    for index, pnl in enumerate(values):
        add(databases, str(index), pnl)
    headline = report(databases)["tracks"]["BASELINE"]["headline"]
    assert headline["profit_factor"] == expected
    assert headline["profit_factor_status"] == status
    json.dumps(report(databases), allow_nan=False)


def test_tracks_breakdowns_and_comparison_descriptive_only(databases):
    add(databases, "btc-long", 6, symbol="BTCUSDT", direction="LONG", regime_at_entry="TREND")
    add(databases, "eth-short", -2, symbol="ETHUSDT", direction="SHORT", regime_at_entry="RANGE")
    add(databases, "excluded-short", 99, direction="SHORT", quality=OutcomeQuality.PARTIAL)
    add(databases, "challenger-btc", -4, track=ShadowTrack.CHALLENGER, symbol="BTCUSDT")
    result = report(databases)
    baseline, challenger = result["tracks"]["BASELINE"], result["tracks"]["CHALLENGER"]
    assert baseline["headline"]["net_pnl"] == 4
    assert challenger["headline"]["net_pnl"] == -4
    assert baseline["direction_breakdown"]["LONG"]["net_pnl"] == 6
    assert baseline["direction_breakdown"]["SHORT"]["net_pnl"] == -2
    assert baseline["symbol_breakdown"]["BTCUSDT"]["closed_complete_trades"] == 1
    assert baseline["entry_regime_breakdown"]["RANGE"]["net_pnl"] == -2
    assert baseline["exit_reason_status"] == "UNAVAILABLE"
    assert baseline["exit_reason_breakdown"]["UNAVAILABLE"]["closed_complete_trades"] == 2
    assert result["comparison"]["challenger_minus_baseline_net_pnl"] == -8
    assert result["comparison"]["challenger_minus_baseline_expectancy_r"] == -3
    assert result["comparison"]["meaning"] == "DESCRIPTIVE_ONLY_NO_WINNER_OR_PROMOTION"
    assert "winner" not in result["comparison"]


def test_drawdown_only_from_equity_not_trade_curve(databases, monkeypatch):
    add(databases, "large-loss", -100)
    source = databases[1]
    for index, drawdown in enumerate((0.0, .03, .01)):
        source.save_equity(track=ShadowTrack.BASELINE, as_of=T0 + timedelta(hours=index),
                           equity=1000 * (1 - drawdown), realized_pnl=0, drawdown=drawdown)
    source.save_equity(track=ShadowTrack.CHALLENGER, as_of=T0, equity=800, realized_pnl=-200, drawdown=.2)
    engine = PerformanceEngine(databases[0].path, source.path)
    monkeypatch.setattr(engine.phase9, "positions", lambda *args, **kwargs: pytest.fail("Phase 9 positions are not metric evidence"))
    result = engine.report()
    assert result["tracks"]["BASELINE"]["drawdown"]["max_drawdown"] == .03
    assert result["tracks"]["CHALLENGER"]["drawdown"]["max_drawdown"] == .2
    assert result["tracks"]["BASELINE"]["drawdown"]["ledger_rows"] == 3


def test_empty_and_partial_only_are_not_profitability_evidence(databases):
    add(databases, "partial", 100, quality=OutcomeQuality.PARTIAL)
    result = report(databases)
    for track in result["tracks"].values():
        headline = track["headline"]
        assert headline["closed_complete_trades"] == 0
        assert headline["net_pnl"] is None
        assert headline["expectancy_r"] is None
        assert headline["win_rate"] is None
        assert headline["mfe_capture"] is None
        assert track["drawdown"]["max_drawdown"] is None
    assert result["comparison"]["challenger_minus_baseline_net_pnl"] is None


def test_missing_optional_evidence_not_zero_filled_or_subset_averaged(databases):
    add(databases, "known", 4)
    add(databases, "missing", 2, r_multiple=None, mfe=None, gross_pnl=None,
        total_fees=None, estimated_slippage=None)
    headline = report(databases)["tracks"]["BASELINE"]["headline"]
    assert headline["net_pnl"] == 6
    for field in ("average_r", "expectancy_r", "mfe_capture", "average_mfe", "gross_pnl", "fees", "slippage_attribution"):
        assert headline[field] is None


def test_zero_mfe_capture_unknown_and_tie_breaking_stable(databases):
    add(databases, "z", 0, mfe=0)
    add(databases, "a", 0, mfe=0)
    headline = report(databases)["tracks"]["BASELINE"]["headline"]
    assert headline["mfe_capture"] is None
    assert headline["best_trade"]["position_id"] == "a"
    assert headline["worst_trade"]["position_id"] == "a"


def test_more_than_default_store_limit_all_outcomes_reported(databases):
    for index in range(101):
        add(databases, str(index), 1)
    assert report(databases)["tracks"]["BASELINE"]["headline"]["closed_complete_trades"] == 101


def test_readonly_and_deterministic_cli(databases):
    add(databases, "trade", 5)
    paths = [databases[0].path, databases[1].path]
    before = [hashlib.sha256(path.read_bytes()).hexdigest() for path in paths]
    engine = PerformanceEngine(*paths)
    assert engine.outcomes.read_only and engine.phase9.read_only
    assert engine.report() == engine.report()
    command = [sys.executable, "-m", "alfred_trader.phase10.performance",
               "--database", str(paths[0]), "--phase9-database", str(paths[1])]
    first = subprocess.run(command, capture_output=True, text=True, check=True)
    second = subprocess.run(command, capture_output=True, text=True, check=True)
    assert first.stdout == second.stdout
    assert not first.stderr
    assert json.loads(first.stdout) == engine.report()
    assert before == [hashlib.sha256(path.read_bytes()).hexdigest() for path in paths]


def test_missing_database_does_not_create_or_fallback(tmp_path):
    command = [sys.executable, "-m", "alfred_trader.phase10.performance", "--database", str(tmp_path / "missing.db"),
               "--phase9-database", str(tmp_path / "also-missing.db")]
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 1
    assert result.stdout == ""
    assert json.loads(result.stderr)["status"] == "UNAVAILABLE"
    assert list(tmp_path.iterdir()) == []


def test_exit_reason_breakdown_complete_only_and_track_isolated(databases):
    add(databases, "hard-stop", -2, exit_reason="HARD_STOP")
    add(databases, "full-exit", 4, exit_reason="EXIT_FULL")
    add(databases, "legacy", 1, exit_reason=None)
    add(databases, "partial-stop", 100, exit_reason="HARD_STOP", quality=OutcomeQuality.PARTIAL)
    add(databases, "invalid-full", 100, exit_reason="EXIT_FULL", quality=OutcomeQuality.INVALID)
    add(databases, "challenger-kill", -3, track=ShadowTrack.CHALLENGER, exit_reason="KILL_SWITCH")
    result = report(databases)
    baseline = result["tracks"]["BASELINE"]
    assert baseline["exit_reason_status"] == "PARTIALLY_AVAILABLE"
    reasons = baseline["exit_reason_breakdown"]
    assert set(reasons) == {"HARD_STOP", "EXIT_FULL", "UNAVAILABLE"}
    assert reasons["HARD_STOP"]["closed_complete_trades"] == 1
    assert reasons["HARD_STOP"]["net_pnl"] == -2
    assert reasons["EXIT_FULL"]["net_pnl"] == 4
    assert reasons["UNAVAILABLE"]["net_pnl"] == 1
    challenger = result["tracks"]["CHALLENGER"]
    assert challenger["exit_reason_status"] == "AVAILABLE"
    assert set(challenger["exit_reason_breakdown"]) == {"KILL_SWITCH"}
