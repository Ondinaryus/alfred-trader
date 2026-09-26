from datetime import timedelta

import pytest

from alfred_trader.domain import Action, Candle, TradeIdea, utc_now
from alfred_trader.paper import PaperJournal
from alfred_trader.position import PositionAction, PositionDecision
from alfred_trader.risk import assess_risk


def idea(action=Action.LONG):
    return TradeIdea(
        symbol="TESTUSDT",
        action=action,
        confidence=0.9,
        entry=100.0 if action != Action.WAIT else None,
        stop=95.0 if action == Action.LONG else (105.0 if action == Action.SHORT else None),
        targets=(110.0, 115.0) if action == Action.LONG else ((90.0, 85.0) if action == Action.SHORT else ()),
        requested_leverage=5,
        reasons=("test decision",),
    )


def test_long_paper_trade_pnl_includes_entry_and_exit_fees(tmp_path):
    trade_idea = idea()
    risk = assess_risk(trade_idea, equity=10_000, volatility=0.01)
    journal = PaperJournal(tmp_path / "paper.sqlite3", fee_rate=0.0005)
    opened = journal.open_position(trade_idea, risk, timeframe="1h")
    closed = journal.close_position(opened.id, 110.0, reason="TP1")

    assert closed.realized_pnl == pytest.approx(98.95)
    assert closed.fees == pytest.approx(1.05)
    assert closed.exit_reason == "TP1"


def test_process_candle_closes_at_stop_conservatively(tmp_path):
    trade_idea = idea()
    risk = assess_risk(trade_idea, equity=10_000, volatility=0.01)
    journal = PaperJournal(tmp_path / "paper.sqlite3")
    opened_at = utc_now()
    opened = journal.open_position(
        trade_idea, risk, timeframe="1h", entry_timestamp=opened_at
    )
    candle = Candle(
        symbol="TESTUSDT",
        timeframe="1h",
        open_time=opened_at,
        close_time=opened_at + timedelta(hours=1),
        open=100,
        high=112,
        low=94,
        close=101,
        volume=1_000,
    )
    closed = journal.process_candle(opened.id, candle)

    assert closed.exit_reason == "STOP"
    assert closed.exit_price == 95.0
    assert closed.mfe > 0
    assert closed.mae < 0


def test_wait_cannot_open_paper_position(tmp_path):
    trade_idea = idea(Action.WAIT)
    risk = assess_risk(trade_idea, equity=10_000, volatility=0.01)
    journal = PaperJournal(tmp_path / "paper.sqlite3")
    with pytest.raises(ValueError, match="WAIT"):
        journal.open_position(trade_idea, risk, timeframe="1h")


def test_paper_mode_logs_typed_position_decisions(tmp_path):
    trade_idea = idea()
    risk = assess_risk(trade_idea, equity=10_000, volatility=0.01)
    journal = PaperJournal(tmp_path / "paper.sqlite3")
    opened_at = utc_now()
    opened = journal.open_position(
        trade_idea, risk, timeframe="1h", entry_timestamp=opened_at
    )
    evaluated_at = opened_at + timedelta(hours=1)
    state = journal.build_position_state(
        opened.id, current_price=104.0, evaluated_at=evaluated_at
    )
    decision = PositionDecision(
        action=PositionAction.HOLD,
        confidence=0.75,
        close_fraction=0.0,
        new_stop=None,
        reason_codes=("POSITIVE_EDGE",),
        human_readable_reasons=("Remaining edge is positive.",),
        timestamp=evaluated_at,
        model_version="exit-paper-v1",
        continuation_probability=0.7,
        retracement_probability=0.2,
        expected_remaining_return=0.01,
    )
    logged = journal.log_position_decision(opened.id, decision)
    assert state.unrealized_pnl > 0
    assert logged.action == PositionAction.HOLD
    assert logged.model_version == "exit-paper-v1"
    assert journal.list_position_decisions(opened.id) == [logged]
