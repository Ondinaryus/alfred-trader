from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .domain import (
    Action,
    Candle,
    PaperTrade,
    PaperTradeStatus,
    RiskDecision,
    TradeIdea,
    utc_now,
)
from .position import PositionAction, PositionDecision, PositionState


@dataclass(frozen=True)
class PaperPositionEvaluation:
    id: int
    trade_id: int
    evaluated_at: datetime
    action: PositionAction
    confidence: float
    close_fraction: float
    new_stop: float | None
    continuation_probability: float | None
    retracement_probability: float | None
    expected_remaining_return: float | None
    model_version: str
    reason_codes: tuple[str, ...]
    human_readable_reasons: tuple[str, ...]
    applied: bool


class PaperJournal:
    """SQLite-backed, paper-only position and trade journal."""

    def __init__(self, db_path: str | Path, *, fee_rate: float = 0.0005) -> None:
        self.db_path = Path(db_path)
        if not math.isfinite(fee_rate) or fee_rate < 0:
            raise ValueError("Fee rate must be finite and non-negative.")
        self.fee_rate = fee_rate
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._create_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _create_schema(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    action TEXT NOT NULL,
                    status TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    stop_price REAL NOT NULL,
                    targets_json TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    position_notional REAL NOT NULL,
                    leverage INTEGER NOT NULL,
                    dollar_risk REAL NOT NULL,
                    fees REAL NOT NULL,
                    entry_timestamp TEXT NOT NULL,
                    exit_timestamp TEXT,
                    exit_price REAL,
                    exit_reason TEXT,
                    realized_pnl REAL,
                    mfe REAL NOT NULL DEFAULT 0,
                    mae REAL NOT NULL DEFAULT 0,
                    decision_reasons_json TEXT NOT NULL,
                    risk_reasons_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_position_evaluations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trade_id INTEGER NOT NULL,
                    evaluated_at TEXT NOT NULL,
                    action TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    close_fraction REAL NOT NULL,
                    new_stop REAL,
                    continuation_probability REAL,
                    retracement_probability REAL,
                    expected_remaining_return REAL,
                    model_version TEXT NOT NULL,
                    reason_codes_json TEXT NOT NULL,
                    human_reasons_json TEXT NOT NULL,
                    applied INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (trade_id, evaluated_at, model_version),
                    FOREIGN KEY (trade_id) REFERENCES paper_trades(id)
                )
                """
            )

    def open_position(
        self,
        idea: TradeIdea,
        risk: RiskDecision,
        *,
        timeframe: str,
        entry_timestamp: datetime | None = None,
        entry_price: float | None = None,
    ) -> PaperTrade:
        """Open a simulated position after the Risk Engine has approved it."""

        if idea.action == Action.WAIT:
            raise ValueError("A WAIT decision cannot open a paper position.")
        if not risk.approved or risk.position_notional <= 0:
            raise ValueError("The Risk Engine did not approve this paper position.")
        if idea.entry is None or idea.stop is None:
            raise ValueError("A paper position requires an entry and stop.")

        actual_entry = idea.entry if entry_price is None else entry_price
        if not math.isfinite(actual_entry) or actual_entry <= 0:
            raise ValueError("Entry price must be finite and positive.")
        opened_at = entry_timestamp or utc_now()
        if idea.signal_expiry is not None and opened_at > idea.signal_expiry:
            raise ValueError("This signal has expired; refresh the market analysis first.")
        quantity = risk.position_notional / actual_entry
        entry_fee = risk.position_notional * self.fee_rate

        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO paper_trades (
                    symbol, timeframe, action, status, entry_price, stop_price,
                    targets_json, quantity, position_notional, leverage,
                    dollar_risk, fees, entry_timestamp, decision_reasons_json,
                    risk_reasons_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    idea.symbol,
                    timeframe,
                    idea.action.value,
                    PaperTradeStatus.OPEN.value,
                    actual_entry,
                    idea.stop,
                    json.dumps(idea.targets),
                    quantity,
                    risk.position_notional,
                    risk.approved_leverage,
                    risk.dollar_risk,
                    entry_fee,
                    opened_at.isoformat(),
                    json.dumps(idea.reasons),
                    json.dumps(risk.reasons),
                ),
            )
            trade_id = int(cursor.lastrowid)
        return self.get_trade(trade_id)

    def close_position(
        self,
        trade_id: int,
        exit_price: float,
        *,
        reason: str = "MANUAL",
        exit_timestamp: datetime | None = None,
    ) -> PaperTrade:
        """Close an open simulated position and calculate fee-adjusted PnL."""

        if not math.isfinite(exit_price) or exit_price <= 0:
            raise ValueError("Exit price must be finite and positive.")
        trade = self.get_trade(trade_id)
        if trade.status != PaperTradeStatus.OPEN:
            raise ValueError(f"Paper trade {trade_id} is already closed.")

        direction = 1.0 if trade.action == Action.LONG else -1.0
        gross_pnl = direction * (exit_price - trade.entry_price) * trade.quantity
        total_fees = trade.fees + abs(exit_price * trade.quantity) * self.fee_rate
        realized_pnl = gross_pnl - total_fees
        mfe = max(trade.mfe, gross_pnl)
        mae = min(trade.mae, gross_pnl)
        closed_at = exit_timestamp or utc_now()

        with self._connect() as connection:
            connection.execute(
                """
                UPDATE paper_trades
                SET status = ?, exit_timestamp = ?, exit_price = ?, exit_reason = ?,
                    realized_pnl = ?, fees = ?, mfe = ?, mae = ?
                WHERE id = ? AND status = ?
                """,
                (
                    PaperTradeStatus.CLOSED.value,
                    closed_at.isoformat(),
                    exit_price,
                    reason,
                    realized_pnl,
                    total_fees,
                    mfe,
                    mae,
                    trade_id,
                    PaperTradeStatus.OPEN.value,
                ),
            )
        return self.get_trade(trade_id)

    def update_extremes(self, trade_id: int, *, high: float, low: float) -> PaperTrade:
        """Update maximum favorable/adverse dollar excursion for an open trade."""

        trade = self.get_trade(trade_id)
        if trade.status != PaperTradeStatus.OPEN:
            return trade
        if high < low or low <= 0:
            raise ValueError("Candle high/low are invalid.")

        if trade.action == Action.LONG:
            favorable = (high - trade.entry_price) * trade.quantity
            adverse = (low - trade.entry_price) * trade.quantity
        else:
            favorable = (trade.entry_price - low) * trade.quantity
            adverse = (trade.entry_price - high) * trade.quantity

        with self._connect() as connection:
            connection.execute(
                "UPDATE paper_trades SET mfe = ?, mae = ? WHERE id = ?",
                (max(trade.mfe, favorable, 0.0), min(trade.mae, adverse, 0.0), trade_id),
            )
        return self.get_trade(trade_id)

    def process_candle(self, trade_id: int, candle: Candle) -> PaperTrade:
        """Apply a later candle, closing at stop or first target when touched.

        If both stop and a target are touched in the same candle, the stop wins.
        This conservative rule avoids claiming an unknowable intrabar path.
        """

        trade = self.get_trade(trade_id)
        if trade.status != PaperTradeStatus.OPEN:
            return trade
        if candle.symbol != trade.symbol:
            raise ValueError("Candle symbol does not match the paper trade.")
        if candle.close_time <= trade.entry_timestamp:
            return trade

        self.update_extremes(trade_id, high=candle.high, low=candle.low)
        if trade.action == Action.LONG:
            if candle.low <= trade.stop_price:
                return self.close_position(
                    trade_id, trade.stop_price, reason="STOP", exit_timestamp=candle.close_time
                )
            for index, target in enumerate(trade.targets, start=1):
                if candle.high >= target:
                    return self.close_position(
                        trade_id, target, reason=f"TP{index}", exit_timestamp=candle.close_time
                    )
        else:
            if candle.high >= trade.stop_price:
                return self.close_position(
                    trade_id, trade.stop_price, reason="STOP", exit_timestamp=candle.close_time
                )
            for index, target in enumerate(trade.targets, start=1):
                if candle.low <= target:
                    return self.close_position(
                        trade_id, target, reason=f"TP{index}", exit_timestamp=candle.close_time
                    )
        return self.get_trade(trade_id)

    def get_trade(self, trade_id: int) -> PaperTrade:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM paper_trades WHERE id = ?", (trade_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"Paper trade {trade_id} was not found.")
        return self._row_to_trade(row)

    def list_open(self, *, symbol: str | None = None) -> list[PaperTrade]:
        query = "SELECT * FROM paper_trades WHERE status = ?"
        parameters: list[object] = [PaperTradeStatus.OPEN.value]
        if symbol is not None:
            query += " AND symbol = ?"
            parameters.append(symbol)
        query += " ORDER BY entry_timestamp DESC"
        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._row_to_trade(row) for row in rows]

    def list_recent(self, *, limit: int = 20) -> list[PaperTrade]:
        if limit <= 0:
            return []
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM paper_trades ORDER BY entry_timestamp DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_trade(row) for row in rows]

    def build_position_state(
        self,
        trade_id: int,
        *,
        current_price: float,
        evaluated_at: datetime,
        current_confidence: float = 0.5,
    ) -> PositionState:
        """Adapt a persisted paper trade to the shared PositionState contract."""

        trade = self.get_trade(trade_id)
        if trade.status != PaperTradeStatus.OPEN:
            raise ValueError("Only an open paper trade has a position state.")
        if evaluated_at.tzinfo is None or evaluated_at.utcoffset() is None:
            raise ValueError("evaluated_at must be timezone-aware.")
        if evaluated_at < trade.entry_timestamp:
            raise ValueError("A paper position cannot be evaluated before it opened.")
        if not math.isfinite(current_price) or current_price <= 0:
            raise ValueError("current_price must be finite and positive.")
        direction = 1.0 if trade.action == Action.LONG else -1.0
        unrealized = direction * (current_price - trade.entry_price) * trade.quantity
        initial_risk = trade.dollar_risk
        current_r = unrealized / initial_risk if initial_risk > 0 else 0.0
        seconds = {
            "1m": 60,
            "5m": 300,
            "15m": 900,
            "30m": 1_800,
            "1h": 3_600,
            "4h": 14_400,
            "1d": 86_400,
        }.get(trade.timeframe, 3_600)
        prior = self.list_position_decisions(trade_id, limit=1)
        last_action = prior[0].action if prior else PositionAction.HOLD
        current_reasons = (
            prior[0].human_readable_reasons if prior else trade.decision_reasons
        )
        return PositionState(
            trade_id=f"paper-{trade.id}",
            symbol=trade.symbol,
            direction=trade.action,
            entry_time=trade.entry_timestamp,
            entry_price=trade.entry_price,
            current_price=current_price,
            initial_stop=trade.stop_price,
            current_stop=trade.stop_price,
            targets=trade.targets,
            initial_confidence=current_confidence,
            current_confidence=current_confidence,
            position_size=trade.quantity,
            remaining_position_size=trade.quantity,
            approved_leverage=trade.leverage,
            unrealized_pnl=unrealized,
            realized_pnl=0.0,
            current_r=current_r,
            mfe=max(trade.mfe, 0.0),
            mae=min(trade.mae, 0.0),
            bars_in_trade=max(
                0, int((evaluated_at - trade.entry_timestamp).total_seconds() // seconds)
            ),
            original_reasons=trade.decision_reasons,
            current_reasons=current_reasons,
            last_position_action=last_action,
            last_evaluation_time=evaluated_at,
        )

    def log_position_decision(
        self,
        trade_id: int,
        decision: PositionDecision,
        *,
        applied: bool = False,
    ) -> PaperPositionEvaluation:
        """Persist every paper-mode Exit Brain evaluation without placing an order."""

        trade = self.get_trade(trade_id)
        if trade.status != PaperTradeStatus.OPEN:
            raise ValueError("Position decisions can be logged only for open paper trades.")
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO paper_position_evaluations (
                    trade_id, evaluated_at, action, confidence, close_fraction,
                    new_stop, continuation_probability, retracement_probability,
                    expected_remaining_return, model_version, reason_codes_json,
                    human_reasons_json, applied
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade_id,
                    decision.timestamp.isoformat(),
                    decision.action.value,
                    decision.confidence,
                    decision.close_fraction,
                    decision.new_stop,
                    decision.continuation_probability,
                    decision.retracement_probability,
                    decision.expected_remaining_return,
                    decision.model_version,
                    json.dumps(decision.reason_codes),
                    json.dumps(decision.human_readable_reasons),
                    int(applied),
                ),
            )
            row = connection.execute(
                """
                SELECT * FROM paper_position_evaluations
                WHERE trade_id = ? AND evaluated_at = ? AND model_version = ?
                """,
                (trade_id, decision.timestamp.isoformat(), decision.model_version),
            ).fetchone()
        if row is None:
            raise RuntimeError("Paper position decision was not persisted.")
        return self._row_to_position_evaluation(row)

    def list_position_decisions(
        self, trade_id: int, *, limit: int = 100
    ) -> list[PaperPositionEvaluation]:
        if limit <= 0:
            return []
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM paper_position_evaluations
                WHERE trade_id = ?
                ORDER BY evaluated_at DESC, id DESC
                LIMIT ?
                """,
                (trade_id, limit),
            ).fetchall()
        return [self._row_to_position_evaluation(row) for row in rows]

    @staticmethod
    def _row_to_position_evaluation(row: sqlite3.Row) -> PaperPositionEvaluation:
        return PaperPositionEvaluation(
            id=int(row["id"]),
            trade_id=int(row["trade_id"]),
            evaluated_at=datetime.fromisoformat(row["evaluated_at"]),
            action=PositionAction(row["action"]),
            confidence=float(row["confidence"]),
            close_fraction=float(row["close_fraction"]),
            new_stop=float(row["new_stop"]) if row["new_stop"] is not None else None,
            continuation_probability=(
                float(row["continuation_probability"])
                if row["continuation_probability"] is not None
                else None
            ),
            retracement_probability=(
                float(row["retracement_probability"])
                if row["retracement_probability"] is not None
                else None
            ),
            expected_remaining_return=(
                float(row["expected_remaining_return"])
                if row["expected_remaining_return"] is not None
                else None
            ),
            model_version=str(row["model_version"]),
            reason_codes=tuple(json.loads(row["reason_codes_json"])),
            human_readable_reasons=tuple(json.loads(row["human_reasons_json"])),
            applied=bool(row["applied"]),
        )

    @staticmethod
    def _row_to_trade(row: sqlite3.Row) -> PaperTrade:
        return PaperTrade(
            id=int(row["id"]),
            symbol=str(row["symbol"]),
            timeframe=str(row["timeframe"]),
            action=Action(row["action"]),
            status=PaperTradeStatus(row["status"]),
            entry_price=float(row["entry_price"]),
            stop_price=float(row["stop_price"]),
            targets=tuple(float(value) for value in json.loads(row["targets_json"])),
            quantity=float(row["quantity"]),
            position_notional=float(row["position_notional"]),
            leverage=int(row["leverage"]),
            dollar_risk=float(row["dollar_risk"]),
            fees=float(row["fees"]),
            entry_timestamp=datetime.fromisoformat(row["entry_timestamp"]),
            exit_timestamp=(
                datetime.fromisoformat(row["exit_timestamp"])
                if row["exit_timestamp"]
                else None
            ),
            exit_price=float(row["exit_price"]) if row["exit_price"] is not None else None,
            exit_reason=str(row["exit_reason"]) if row["exit_reason"] else None,
            realized_pnl=(
                float(row["realized_pnl"]) if row["realized_pnl"] is not None else None
            ),
            mfe=float(row["mfe"]),
            mae=float(row["mae"]),
            decision_reasons=tuple(json.loads(row["decision_reasons_json"])),
            risk_reasons=tuple(json.loads(row["risk_reasons_json"])),
        )
