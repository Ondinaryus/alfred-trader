"""Deterministic, non-causal performance diagnostics for Evolution research.

The diagnostic layer describes *where* outcomes differ.  It deliberately does
not claim that a bucket, feature, or action caused an outcome.  Inputs may be
typed paper/backtest trade objects or mapping-shaped journal rows, which keeps
the module reusable without coupling it to Streamlit or a storage backend.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Iterable, Mapping, Sequence


class DiagnosticCategory(str, Enum):
    """Research labels; none of these labels is a causal conclusion."""

    WRONG_DIRECTION = "WRONG_DIRECTION"
    LATE_ENTRY = "LATE_ENTRY"
    EARLY_EXIT = "EARLY_EXIT"
    LATE_EXIT = "LATE_EXIT"
    FALSE_BREAKOUT = "FALSE_BREAKOUT"
    HIGH_VOLATILITY = "HIGH_VOLATILITY"
    REGIME_MISMATCH = "REGIME_MISMATCH"
    COST_DRAG = "COST_DRAG"
    LOW_LIQUIDITY = "LOW_LIQUIDITY"
    MODEL_UNCERTAINTY = "MODEL_UNCERTAINTY"
    OVERTRADING = "OVERTRADING"
    UNDERTRADING = "UNDERTRADING"
    EXCESSIVE_ABSTENTION = "EXCESSIVE_ABSTENTION"
    EXCESSIVE_PARTIAL_EXIT = "EXCESSIVE_PARTIAL_EXIT"
    RISK_REJECTION = "RISK_REJECTION"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class DiagnosticBucket:
    """Auditable aggregate for one value of one diagnostic dimension."""

    dimension: str
    value: str
    trade_count: int
    winning_trades: int
    losing_trades: int
    net_pnl: float
    gross_pnl: float
    fees: float
    slippage: float
    average_net_pnl: float
    win_rate: float | None
    average_confidence: float | None
    average_duration_minutes: float | None


@dataclass(frozen=True)
class DiagnosticReport:
    """Structured performance description suitable for persistent memory."""

    report_id: str
    created_at: datetime
    source: str
    trade_count: int
    net_pnl: float
    breakdowns: Mapping[str, tuple[DiagnosticBucket, ...]]
    categories: tuple[DiagnosticCategory, ...]
    findings: tuple[str, ...]
    limitations: tuple[str, ...] = (
        "Bucket differences are descriptive associations, not causal evidence.",
        "Unknown or absent journal fields remain in explicit 'unknown' buckets.",
        "A diagnostic label requires a separately preregistered hypothesis and experiment.",
    )

    def __post_init__(self) -> None:
        if not self.report_id.strip():
            raise ValueError("report_id is required.")
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware.")
        if self.trade_count < 0:
            raise ValueError("trade_count cannot be negative.")
        if not math.isfinite(self.net_pnl):
            raise ValueError("net_pnl must be finite.")


@dataclass(frozen=True)
class DiagnosticThresholds:
    """Declared heuristics used only to flag topics for investigation."""

    low_confidence: float = 0.55
    high_volatility: float = 0.03
    excessive_partial_exits_per_trade: float = 0.50
    cost_drag_to_absolute_pnl: float = 0.25

    def __post_init__(self) -> None:
        for name in ("low_confidence", "high_volatility"):
            value = getattr(self, name)
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and non-negative.")
        for name in (
            "excessive_partial_exits_per_trade",
            "cost_drag_to_absolute_pnl",
        ):
            value = getattr(self, name)
            if not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError(f"{name} must be within [0, 1].")


@dataclass
class _Aggregate:
    trade_count: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    net_pnl: float = 0.0
    gross_pnl: float = 0.0
    fees: float = 0.0
    slippage: float = 0.0
    confidence_total: float = 0.0
    confidence_count: int = 0
    duration_total: float = 0.0
    duration_count: int = 0


def _value(row: object, *names: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        for name in names:
            if name in row:
                return row[name]
        return default
    for name in names:
        if hasattr(row, name):
            return getattr(row, name)
    return default


def _finite_number(value: Any, *, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _optional_finite(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _enum_text(value: Any) -> str:
    if value is None:
        return "unknown"
    enum_value = getattr(value, "value", value)
    text = str(enum_value).strip()
    return text or "unknown"


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    return None


def _confidence_bucket(value: float | None) -> str:
    if value is None:
        return "unknown"
    if value < 0.40:
        return "very_low_<0.40"
    if value < 0.60:
        return "low_0.40-0.60"
    if value < 0.80:
        return "medium_0.60-0.80"
    return "high_>=0.80"


def _volatility_bucket(value: float | None) -> str:
    if value is None:
        return "unknown"
    if value < 0.01:
        return "low_<1pct"
    if value < 0.03:
        return "medium_1-3pct"
    return "high_>=3pct"


def _time_bucket(timestamp: datetime | None) -> str:
    if timestamp is None:
        return "unknown"
    hour = timestamp.hour
    if hour < 6:
        return "00:00-05:59_UTC"
    if hour < 12:
        return "06:00-11:59_UTC"
    if hour < 18:
        return "12:00-17:59_UTC"
    return "18:00-23:59_UTC"


def _duration_seconds(row: object) -> float | None:
    direct = _optional_finite(
        _value(row, "exposure_seconds", "duration_seconds", default=None)
    )
    if direct is not None and direct >= 0:
        return direct
    opened = _as_datetime(
        _value(row, "entry_timestamp", "opened_at", "entry_time", default=None)
    )
    closed = _as_datetime(
        _value(row, "exit_timestamp", "closed_at", "exit_time", default=None)
    )
    if opened is None or closed is None or closed < opened:
        return None
    return (closed - opened).total_seconds()


def _duration_bucket(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    minutes = seconds / 60.0
    if minutes < 30:
        return "<30m"
    if minutes < 60:
        return "30-59m"
    if minutes < 240:
        return "1-4h"
    return ">=4h"


def _entry_reasons(row: object) -> tuple[str, ...]:
    raw = _value(
        row,
        "strategy_reasons",
        "decision_reasons",
        "entry_reasons",
        default=(),
    )
    if raw is None:
        return ("unknown",)
    if isinstance(raw, str):
        try:
            decoded = json.loads(raw)
        except (TypeError, ValueError):
            decoded = raw
        if isinstance(decoded, list):
            values = tuple(str(item) for item in decoded)
        else:
            values = (str(decoded),)
    else:
        try:
            values = tuple(str(item) for item in raw)
        except TypeError:
            values = (str(raw),)
    cleaned = tuple(value.strip() for value in values if value.strip())
    return cleaned or ("unknown",)


def _dimension_values(row: object) -> Mapping[str, tuple[str, ...]]:
    confidence = _optional_finite(_value(row, "confidence", default=None))
    volatility = _optional_finite(
        _value(row, "volatility", "rolling_volatility", default=None)
    )
    duration = _duration_seconds(row)
    timestamp = _as_datetime(
        _value(row, "entry_timestamp", "entry_time", "opened_at", default=None)
    )
    leverage = _optional_finite(
        _value(row, "approved_leverage", "leverage", default=None)
    )
    leverage_label = "unknown" if leverage is None else f"{leverage:g}x"
    return {
        "symbol": (_enum_text(_value(row, "symbol", default=None)).upper(),),
        "direction": (
            _enum_text(_value(row, "direction", "action", "side", default=None)).upper(),
        ),
        "confidence_bucket": (_confidence_bucket(confidence),),
        "volatility_bucket": (_volatility_bucket(volatility),),
        "leverage": (leverage_label,),
        "time_of_day": (_time_bucket(timestamp),),
        "trade_duration": (_duration_bucket(duration),),
        "entry_reason": _entry_reasons(row),
        "exit_reason": (
            _enum_text(_value(row, "exit_reason", default=None)).upper(),
        ),
    }


def _add(aggregate: _Aggregate, row: object) -> None:
    net_pnl = _finite_number(
        _value(row, "net_pnl", "realized_pnl", default=0.0)
    )
    gross_pnl = _finite_number(_value(row, "gross_pnl", default=net_pnl))
    aggregate.trade_count += 1
    aggregate.winning_trades += int(net_pnl > 0)
    aggregate.losing_trades += int(net_pnl < 0)
    aggregate.net_pnl += net_pnl
    aggregate.gross_pnl += gross_pnl
    aggregate.fees += _finite_number(_value(row, "fees", default=0.0))
    aggregate.slippage += _finite_number(
        _value(row, "slippage_cost", "slippage", default=0.0)
    )
    confidence = _optional_finite(_value(row, "confidence", default=None))
    if confidence is not None:
        aggregate.confidence_total += confidence
        aggregate.confidence_count += 1
    duration = _duration_seconds(row)
    if duration is not None:
        aggregate.duration_total += duration
        aggregate.duration_count += 1


def _bucket(dimension: str, value: str, aggregate: _Aggregate) -> DiagnosticBucket:
    return DiagnosticBucket(
        dimension=dimension,
        value=value,
        trade_count=aggregate.trade_count,
        winning_trades=aggregate.winning_trades,
        losing_trades=aggregate.losing_trades,
        net_pnl=aggregate.net_pnl,
        gross_pnl=aggregate.gross_pnl,
        fees=aggregate.fees,
        slippage=aggregate.slippage,
        average_net_pnl=aggregate.net_pnl / aggregate.trade_count,
        win_rate=(
            aggregate.winning_trades / aggregate.trade_count
            if aggregate.trade_count
            else None
        ),
        average_confidence=(
            aggregate.confidence_total / aggregate.confidence_count
            if aggregate.confidence_count
            else None
        ),
        average_duration_minutes=(
            aggregate.duration_total / aggregate.duration_count / 60.0
            if aggregate.duration_count
            else None
        ),
    )


def analyze_trades(
    trades: Iterable[object],
    *,
    report_id: str = "diagnostic-report",
    source: str = "trade_journal",
    created_at: datetime | None = None,
    thresholds: DiagnosticThresholds | None = None,
) -> DiagnosticReport:
    """Aggregate journal outcomes across declared diagnostic dimensions.

    The same trade may appear in more than one ``entry_reason`` bucket.  All
    other dimensions assign exactly one explicit value, including ``unknown``.
    Heuristic categories are leads for research only.
    """

    rows = tuple(trades)
    limits = thresholds or DiagnosticThresholds()
    grouped: dict[str, dict[str, _Aggregate]] = {
        name: {}
        for name in (
            "symbol",
            "direction",
            "confidence_bucket",
            "volatility_bucket",
            "leverage",
            "time_of_day",
            "trade_duration",
            "entry_reason",
            "exit_reason",
        )
    }
    total = _Aggregate()
    partial_exit_count = 0
    low_confidence_count = 0
    known_confidence_count = 0
    high_volatility_count = 0
    known_volatility_count = 0

    for row in rows:
        _add(total, row)
        partial_exit_count += int(
            _finite_number(_value(row, "partial_exit_count", default=0.0))
        )
        confidence = _optional_finite(_value(row, "confidence", default=None))
        if confidence is not None:
            known_confidence_count += 1
            low_confidence_count += int(confidence < limits.low_confidence)
        volatility = _optional_finite(
            _value(row, "volatility", "rolling_volatility", default=None)
        )
        if volatility is not None:
            known_volatility_count += 1
            high_volatility_count += int(volatility >= limits.high_volatility)

        for dimension, values in _dimension_values(row).items():
            for value in values:
                aggregate = grouped[dimension].setdefault(value, _Aggregate())
                _add(aggregate, row)

    breakdowns = {
        dimension: tuple(
            _bucket(dimension, value, aggregates[value])
            for value in sorted(aggregates, key=lambda item: (item == "unknown", item))
        )
        for dimension, aggregates in grouped.items()
    }

    categories: list[DiagnosticCategory] = []
    findings: list[str] = []
    costs = total.fees + total.slippage
    if total.trade_count and partial_exit_count / total.trade_count >= (
        limits.excessive_partial_exits_per_trade
    ):
        categories.append(DiagnosticCategory.EXCESSIVE_PARTIAL_EXIT)
        findings.append(
            f"Recorded {partial_exit_count} partial/reduce fills across "
            f"{total.trade_count} completed trades; investigate turnover and exit policy."
        )
    if costs > 0 and (
        (total.gross_pnl > 0 >= total.net_pnl)
        or costs >= abs(total.net_pnl) * limits.cost_drag_to_absolute_pnl
    ):
        categories.append(DiagnosticCategory.COST_DRAG)
        findings.append(
            f"Recorded fees plus slippage of {costs:.2f}; this is cost attribution, "
            "not proof that costs caused the strategy outcome."
        )
    if known_confidence_count and low_confidence_count / known_confidence_count >= 0.5:
        categories.append(DiagnosticCategory.MODEL_UNCERTAINTY)
        findings.append(
            f"{low_confidence_count} of {known_confidence_count} trades with known "
            "confidence were below the declared low-confidence threshold."
        )
    if known_volatility_count and high_volatility_count / known_volatility_count >= 0.5:
        categories.append(DiagnosticCategory.HIGH_VOLATILITY)
        findings.append(
            f"{high_volatility_count} of {known_volatility_count} trades with known "
            "volatility were in the declared high-volatility bucket."
        )
    if not categories:
        categories.append(DiagnosticCategory.UNKNOWN)
        findings.append(
            "No configured diagnostic heuristic fired; the breakdown remains available "
            "for hypothesis formation."
        )

    timestamp = created_at or datetime.now(timezone.utc)
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("created_at must be timezone-aware.")
    return DiagnosticReport(
        report_id=report_id,
        created_at=timestamp.astimezone(timezone.utc),
        source=source,
        trade_count=total.trade_count,
        net_pnl=total.net_pnl,
        breakdowns=breakdowns,
        categories=tuple(categories),
        findings=tuple(findings),
    )


create_diagnostic_report = analyze_trades
diagnose_performance = analyze_trades


def documented_phase3_diagnostic_notes() -> tuple[tuple[DiagnosticCategory, str], ...]:
    """Return permanent Phase 3 investigation leads without causal wording."""

    return (
        (
            DiagnosticCategory.EXCESSIVE_ABSTENTION,
            "BTC/ETH Challenger C completed only three/five trades; investigate possible excessive abstention.",
        ),
        (
            DiagnosticCategory.OVERTRADING,
            "SOL Challenger C completed 150 trades despite BTC/ETH abstention; investigate unstable selectivity.",
        ),
        (
            DiagnosticCategory.EXCESSIVE_PARTIAL_EXIT,
            "SOL adaptive variants recorded high partial/reduce activity; investigate turnover and policy behavior.",
        ),
        (
            DiagnosticCategory.UNDERTRADING,
            "Entry Brain recall was very low; investigate label imbalance and decision thresholds without retuning the opened holdout.",
        ),
        (
            DiagnosticCategory.UNKNOWN,
            "Current models use only technical OHLCV features; this is a known scope limitation, not a causal diagnosis.",
        ),
    )


__all__ = [
    "DiagnosticBucket",
    "DiagnosticCategory",
    "DiagnosticReport",
    "DiagnosticThresholds",
    "analyze_trades",
    "create_diagnostic_report",
    "diagnose_performance",
    "documented_phase3_diagnostic_notes",
]
