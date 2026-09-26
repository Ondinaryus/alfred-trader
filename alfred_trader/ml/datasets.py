"""Reproducible point-in-time dataset builders and leakage-safe splits."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Mapping, Sequence

from ..decision import make_trade_idea
from ..domain import Action, Candle, MarketData, MarketSnapshot, TradeIdea
from ..features import MINIMUM_CANDLES, build_market_snapshot
from ..position import PositionAction, PositionState, update_position_state
from .features import (
    ENTRY_FEATURE_NAMES,
    ENTRY_FEATURE_VERSION,
    EXIT_FEATURE_NAMES,
    EXIT_FEATURE_VERSION,
    entry_features_from_snapshot,
    exit_features_from_state,
)
from .labels import (
    ENTRY_LABEL_VERSION,
    EXIT_LABEL_VERSION,
    EntryLabelSpec,
    ExitLabelSpec,
    calculate_entry_labels,
    calculate_exit_labels,
)


_TIMEFRAME_SECONDS = {"5m": 300, "15m": 900, "1h": 3_600, "4h": 14_400}
_FEATURE_LOOKBACK = 200


@dataclass(frozen=True)
class MLRow:
    timestamp: datetime
    label_end_timestamp: datetime
    symbol: str
    timeframe: str
    features: Mapping[str, float]
    labels: Mapping[str, float]
    feature_version: str
    label_version: str
    row_kind: str
    direction: Action | None = None

    def __post_init__(self) -> None:
        for name, value in (
            ("timestamp", self.timestamp),
            ("label_end_timestamp", self.label_end_timestamp),
        ):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} must be timezone-aware.")
            object.__setattr__(self, name, value.astimezone(timezone.utc))
        if self.label_end_timestamp <= self.timestamp:
            raise ValueError("A label window must end after its feature timestamp.")
        if not self.features or not self.labels:
            raise ValueError("ML rows require both features and labels.")

    def to_record(self) -> dict[str, object]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "label_end_timestamp": self.label_end_timestamp.isoformat(),
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "feature_version": self.feature_version,
            "label_version": self.label_version,
            "row_kind": self.row_kind,
            "direction": self.direction.value if self.direction else None,
            **{f"feature__{key}": value for key, value in self.features.items()},
            **{f"label__{key}": value for key, value in self.labels.items()},
        }


@dataclass(frozen=True)
class MLDataset:
    rows: tuple[MLRow, ...]
    feature_names: tuple[str, ...]
    label_names: tuple[str, ...]
    feature_version: str
    label_version: str
    metadata: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if any(row.feature_version != self.feature_version for row in self.rows):
            raise ValueError("Dataset rows have mixed feature versions.")
        if any(row.label_version != self.label_version for row in self.rows):
            raise ValueError("Dataset rows have mixed label versions.")
        if any(later.timestamp < earlier.timestamp for earlier, later in zip(self.rows, self.rows[1:])):
            raise ValueError("Dataset rows must be chronological.")

    @property
    def fingerprint(self) -> str:
        digest = hashlib.sha256()
        for row in self.rows:
            digest.update(
                json.dumps(row.to_record(), sort_keys=True, separators=(",", ":")).encode(
                    "utf-8"
                )
            )
        return digest.hexdigest()


@dataclass(frozen=True)
class ExperimentPeriods:
    train_start: datetime
    train_end: datetime
    calibration_start: datetime
    calibration_end: datetime
    validation_start: datetime
    validation_end: datetime
    test_start: datetime
    test_end: datetime

    def __post_init__(self) -> None:
        values = [
            self.train_start,
            self.train_end,
            self.calibration_start,
            self.calibration_end,
            self.validation_start,
            self.validation_end,
            self.test_start,
            self.test_end,
        ]
        if any(value.tzinfo is None or value.utcoffset() is None for value in values):
            raise ValueError("Experiment periods must be timezone-aware.")
        if not (
            self.train_start < self.train_end <= self.calibration_start
            < self.calibration_end <= self.validation_start
            < self.validation_end <= self.test_start < self.test_end
        ):
            raise ValueError("Experiment periods must be ordered and non-overlapping.")


@dataclass(frozen=True)
class DatasetPartitions:
    train: tuple[MLRow, ...]
    calibration: tuple[MLRow, ...]
    validation: tuple[MLRow, ...]
    test: tuple[MLRow, ...]


def _market_data(candles: Sequence[Candle], end_index: int, *, source: str) -> MarketData:
    view = candles[max(0, end_index + 1 - _FEATURE_LOOKBACK) : end_index + 1]
    latest = view[-1]
    bars_per_day = max(1, int(86_400 / _TIMEFRAME_SECONDS[latest.timeframe]))
    return MarketData(
        symbol=latest.symbol,
        timeframe=latest.timeframe,
        candles=tuple(view),
        latest_price=latest.close,
        volume_24h=sum(item.volume * item.close for item in view[-bars_per_day:]),
        source=source,
        fetched_at=latest.close_time,
    )


def _validate_candles(candles: Sequence[Candle]) -> tuple[Candle, ...]:
    if not candles:
        raise ValueError("Dataset construction requires candles.")
    series = tuple(candles)
    first = series[0]
    interval = timedelta(seconds=_TIMEFRAME_SECONDS[first.timeframe])
    for index, candle in enumerate(series):
        if candle.symbol != first.symbol or candle.timeframe != first.timeframe:
            raise ValueError("Dataset candles must share symbol and timeframe.")
        if index and candle.open_time - series[index - 1].open_time != interval:
            raise ValueError("Dataset candles must be complete and chronological.")
    return series


def build_entry_dataset(
    candles: Sequence[Candle],
    *,
    label_spec: EntryLabelSpec = EntryLabelSpec(),
    warmup_bars: int = MINIMUM_CANDLES,
    source: str = "historical candles",
) -> MLDataset:
    """Build rows whose features stop at T and whose labels start after T."""

    series = _validate_candles(candles)
    first_index = max(warmup_bars, MINIMUM_CANDLES) - 1
    last_index = len(series) - label_spec.horizon_bars
    rows: list[MLRow] = []
    for index in range(first_index, last_index):
        data = _market_data(series, index, source=source)
        snapshot = build_market_snapshot(data)
        future = series[index + 1 : index + 1 + label_spec.horizon_bars]
        rows.append(
            MLRow(
                timestamp=series[index].close_time,
                label_end_timestamp=future[-1].close_time,
                symbol=series[index].symbol,
                timeframe=series[index].timeframe,
                features=entry_features_from_snapshot(snapshot),
                labels=calculate_entry_labels(series[index], future, label_spec),
                feature_version=ENTRY_FEATURE_VERSION,
                label_version=label_spec.version,
                row_kind="ENTRY",
            )
        )
    return MLDataset(
        rows=tuple(rows),
        feature_names=ENTRY_FEATURE_NAMES,
        label_names=(
            "long_tp_before_sl",
            "short_tp_before_sl",
            "future_return",
            "future_volatility",
            "future_MFE",
            "future_MAE",
        ),
        feature_version=ENTRY_FEATURE_VERSION,
        label_version=label_spec.version,
        metadata={"horizon_bars": label_spec.horizon_bars},
    )


def _state_from_entry(idea: TradeIdea, candle: Candle, trade_number: int) -> PositionState | None:
    if idea.entry is None or idea.stop is None:
        return None
    if idea.action == Action.LONG and idea.stop >= candle.open:
        return None
    if idea.action == Action.SHORT and idea.stop <= candle.open:
        return None
    return PositionState(
        trade_id=f"exit-sample-{trade_number}",
        symbol=idea.symbol,
        direction=idea.action,
        entry_time=candle.open_time,
        entry_price=candle.open,
        current_price=candle.open,
        initial_stop=idea.stop,
        current_stop=idea.stop,
        targets=idea.targets,
        initial_confidence=idea.confidence,
        current_confidence=idea.confidence,
        position_size=1.0,
        remaining_position_size=1.0,
        approved_leverage=idea.requested_leverage,
        unrealized_pnl=0.0,
        realized_pnl=0.0,
        current_r=0.0,
        mfe=0.0,
        mae=0.0,
        bars_in_trade=0,
        original_reasons=idea.reasons,
        current_reasons=idea.reasons,
        last_position_action=PositionAction.HOLD,
        last_evaluation_time=candle.open_time,
    )


def _apply_baseline_targets(state: PositionState, candle: Candle) -> PositionState | None:
    target_count = len(state.targets)
    if target_count == 0:
        return state
    direction = 1.0 if state.direction == Action.LONG else -1.0
    next_state = state
    while next_state.next_target_index < target_count:
        target = next_state.targets[next_state.next_target_index]
        touched = candle.high >= target if state.direction == Action.LONG else candle.low <= target
        if not touched:
            break
        final = next_state.next_target_index == target_count - 1
        quantity = (
            next_state.remaining_position_size
            if final
            else min(state.position_size / target_count, next_state.remaining_position_size)
        )
        realized = next_state.realized_pnl + direction * (
            target - state.entry_price
        ) * quantity
        remaining = max(0.0, next_state.remaining_position_size - quantity)
        unrealized = direction * (candle.close - state.entry_price) * remaining
        initial_risk = state.initial_dollar_risk
        next_state = replace(
            next_state,
            remaining_position_size=remaining,
            realized_pnl=realized,
            unrealized_pnl=unrealized,
            current_r=(realized + unrealized) / initial_risk if initial_risk else 0.0,
            next_target_index=next_state.next_target_index + 1,
        )
        if remaining <= state.position_size * 1e-12:
            return None
    return next_state


def build_exit_dataset(
    candles: Sequence[Candle],
    *,
    label_spec: ExitLabelSpec = ExitLabelSpec(),
    decision_maker: Callable[[MarketSnapshot], TradeIdea] = make_trade_idea,
    entry_probability_provider: Callable[[MarketSnapshot], float] | None = None,
    source: str = "historical candles",
) -> MLDataset:
    """Generate intermediate open-trade states using frozen Baseline A entries."""

    series = _validate_candles(candles)
    state: PositionState | None = None
    pending: tuple[TradeIdea, int] | None = None
    active_expiry: datetime | None = None
    cooldown_until: datetime | None = None
    trade_number = 0
    rows: list[MLRow] = []
    first_signal_index = MINIMUM_CANDLES - 1

    for index, candle in enumerate(series):
        if pending is not None and pending[1] == index:
            idea = pending[0]
            pending = None
            if idea.signal_expiry is None or candle.open_time < idea.signal_expiry:
                trade_number += 1
                state = _state_from_entry(idea, candle, trade_number)
                active_expiry = idea.signal_expiry if state is not None else None

        if state is not None and active_expiry is not None and candle.open_time >= active_expiry:
            state = None
            active_expiry = None

        if state is not None:
            stop_hit = (
                candle.low <= state.current_stop
                if state.direction == Action.LONG
                else candle.high >= state.current_stop
            )
            if stop_hit:
                state = None
                active_expiry = None
            else:
                state = update_position_state(
                    state,
                    current_price=candle.close,
                    high=candle.high,
                    low=candle.low,
                    timestamp=candle.close_time,
                )
                state = _apply_baseline_targets(state, candle)
                if state is None:
                    active_expiry = None

        if (
            state is not None
            and index >= MINIMUM_CANDLES
            and index + label_spec.horizon_bars < len(series)
        ):
            data = _market_data(series, index, source=source)
            snapshot = build_market_snapshot(data)
            probability = (
                state.current_confidence
                if entry_probability_provider is None
                else entry_probability_provider(snapshot)
            )
            future = series[index + 1 : index + 1 + label_spec.horizon_bars]
            rows.append(
                MLRow(
                    timestamp=candle.close_time,
                    label_end_timestamp=future[-1].close_time,
                    symbol=candle.symbol,
                    timeframe=candle.timeframe,
                    features=exit_features_from_state(
                        state,
                        data,
                        current_entry_probability=probability,
                    ),
                    labels=calculate_exit_labels(state, candle, future, label_spec),
                    feature_version=EXIT_FEATURE_VERSION,
                    label_version=label_spec.version,
                    row_kind="EXIT",
                    direction=state.direction,
                )
            )

        if (
            state is None
            and pending is None
            and index >= first_signal_index
            and index + 1 < len(series)
            and (cooldown_until is None or candle.close_time >= cooldown_until)
        ):
            data = _market_data(series, index, source=source)
            idea = decision_maker(build_market_snapshot(data))
            if idea.action != Action.WAIT:
                pending = (idea, index + 1)
                cooldown_until = idea.signal_expiry

    rows.sort(key=lambda row: (row.timestamp, row.symbol, row.direction.value if row.direction else ""))
    return MLDataset(
        rows=tuple(rows),
        feature_names=EXIT_FEATURE_NAMES,
        label_names=(
            "favorable_continuation",
            "material_retracement",
            "future_return_from_current_price",
            "remaining_MFE",
            "remaining_MAE",
            "next_target_before_stop",
            "profit_giveback",
        ),
        feature_version=EXIT_FEATURE_VERSION,
        label_version=label_spec.version,
        metadata={"horizon_bars": label_spec.horizon_bars, "entry_policy": "Baseline A"},
    )


def combine_datasets(datasets: Iterable[MLDataset]) -> MLDataset:
    items = tuple(datasets)
    if not items:
        raise ValueError("At least one dataset is required.")
    first = items[0]
    for item in items[1:]:
        if (
            item.feature_names != first.feature_names
            or item.label_names != first.label_names
            or item.feature_version != first.feature_version
            or item.label_version != first.label_version
        ):
            raise ValueError("Only identically versioned datasets can be combined.")
    rows = sorted(
        (row for item in items for row in item.rows),
        key=lambda row: (row.timestamp, row.symbol, row.direction.value if row.direction else ""),
    )
    return MLDataset(
        rows=tuple(rows),
        feature_names=first.feature_names,
        label_names=first.label_names,
        feature_version=first.feature_version,
        label_version=first.label_version,
        metadata={"combined_datasets": len(items)},
    )


def purge_overlapping_rows(
    rows: Sequence[MLRow], *, evaluation_start: datetime
) -> tuple[MLRow, ...]:
    """Remove training rows whose future label window reaches evaluation data."""

    return tuple(row for row in rows if row.label_end_timestamp <= evaluation_start)


def _period_rows(
    rows: Sequence[MLRow],
    start: datetime,
    end: datetime,
    *,
    embargo_bars: int,
) -> tuple[MLRow, ...]:
    selected = [
        row
        for row in rows
        if start <= row.timestamp < end and row.label_end_timestamp <= end
    ]
    if embargo_bars <= 0:
        return tuple(selected)
    grouped: dict[tuple[str, str, str], list[MLRow]] = {}
    for row in selected:
        key = (row.symbol, row.timeframe, row.direction.value if row.direction else "")
        grouped.setdefault(key, []).append(row)
    embargoed = [row for group in grouped.values() for row in group[embargo_bars:]]
    embargoed.sort(key=lambda row: (row.timestamp, row.symbol))
    return tuple(embargoed)


def split_dataset_chronologically(
    dataset: MLDataset,
    periods: ExperimentPeriods,
    *,
    embargo_bars: int = 12,
) -> DatasetPartitions:
    """Create train/calibration/validation/test sets with purge and embargo."""

    if embargo_bars < 0:
        raise ValueError("embargo_bars cannot be negative.")
    rows = dataset.rows
    train = _period_rows(
        rows, periods.train_start, periods.train_end, embargo_bars=0
    )
    calibration = _period_rows(
        rows,
        periods.calibration_start,
        periods.calibration_end,
        embargo_bars=embargo_bars,
    )
    validation = _period_rows(
        rows,
        periods.validation_start,
        periods.validation_end,
        embargo_bars=embargo_bars,
    )
    test = _period_rows(
        rows, periods.test_start, periods.test_end, embargo_bars=embargo_bars
    )
    if any(row.label_end_timestamp > periods.train_end for row in train):
        raise RuntimeError("Training label leakage crossed the calibration boundary.")
    if any(row.label_end_timestamp > periods.calibration_end for row in calibration):
        raise RuntimeError("Calibration label leakage crossed the validation boundary.")
    if any(row.label_end_timestamp > periods.validation_end for row in validation):
        raise RuntimeError("Validation label leakage crossed the test boundary.")
    return DatasetPartitions(train, calibration, validation, test)


DEFAULT_EXPERIMENT_PERIODS = ExperimentPeriods(
    train_start=datetime(2023, 4, 1, tzinfo=timezone.utc),
    train_end=datetime(2023, 7, 1, tzinfo=timezone.utc),
    calibration_start=datetime(2023, 7, 1, tzinfo=timezone.utc),
    calibration_end=datetime(2023, 9, 1, tzinfo=timezone.utc),
    validation_start=datetime(2023, 9, 1, tzinfo=timezone.utc),
    validation_end=datetime(2023, 11, 1, tzinfo=timezone.utc),
    test_start=datetime(2023, 11, 1, tzinfo=timezone.utc),
    test_end=datetime(2024, 1, 1, tzinfo=timezone.utc),
)
