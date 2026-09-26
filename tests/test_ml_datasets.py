from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.domain import Action, Candle
from alfred_trader.ml.datasets import (
    ExperimentPeriods,
    MLDataset,
    MLRow,
    build_entry_dataset,
    build_exit_dataset,
    purge_overlapping_rows,
    split_dataset_chronologically,
)
from alfred_trader.ml.labels import (
    EntryLabelSpec,
    ExitLabelSpec,
    calculate_entry_labels,
    calculate_exit_labels,
)
from alfred_trader.position import PositionAction, PositionState


START = datetime(2023, 1, 1, tzinfo=timezone.utc)
BAR = timedelta(minutes=15)


def candles(count: int = 140) -> list[Candle]:
    result = []
    price = 100.0
    for index in range(count):
        open_price = price
        drift = 0.003 if index % 24 < 16 else -0.0015
        price = open_price * (1.0 + drift)
        opened = START + index * BAR
        result.append(
            Candle(
                symbol="TESTUSDT",
                timeframe="15m",
                open_time=opened,
                close_time=opened + BAR,
                open=open_price,
                high=max(open_price, price) * 1.004,
                low=min(open_price, price) * 0.996,
                close=price,
                volume=1_000 + index * 7,
            )
        )
    return result


def open_state(current: Candle) -> PositionState:
    return PositionState(
        trade_id="exit-row",
        symbol=current.symbol,
        direction=Action.LONG,
        entry_time=current.open_time - BAR * 4,
        entry_price=current.close * 0.98,
        current_price=current.close,
        initial_stop=current.close * 0.94,
        current_stop=current.close * 0.96,
        targets=(current.close * 1.02, current.close * 1.04),
        initial_confidence=0.7,
        current_confidence=0.65,
        position_size=2.0,
        remaining_position_size=2.0,
        approved_leverage=3,
        unrealized_pnl=(current.close - current.close * 0.98) * 2,
        realized_pnl=0.0,
        current_r=0.4,
        mfe=8.0,
        mae=-2.0,
        bars_in_trade=4,
        original_reasons=("entry",),
        current_reasons=("still open",),
        last_position_action=PositionAction.HOLD,
        last_evaluation_time=current.close_time,
    )


def test_point_in_time_entry_features_do_not_change_when_future_changes():
    original = candles(90)
    mutated = list(original)
    for index in range(46, 58):
        old = mutated[index]
        mutated[index] = Candle(
            old.symbol,
            old.timeframe,
            old.open_time,
            old.close_time,
            old.open * 1.5,
            old.high * 1.7,
            old.low * 0.5,
            old.close * 1.6,
            old.volume * 100,
        )
    first = build_entry_dataset(original)
    second = build_entry_dataset(mutated)
    timestamp = original[45].close_time
    row_a = next(row for row in first.rows if row.timestamp == timestamp)
    row_b = next(row for row in second.rows if row.timestamp == timestamp)
    assert row_a.features == row_b.features
    assert row_a.labels != row_b.labels


def test_entry_labels_use_future_candles_only_as_labels():
    series = candles(60)
    current = series[40]
    upward = series[41:53]
    downward = [
        Candle(
            item.symbol,
            item.timeframe,
            item.open_time,
            item.close_time,
            current.close,
            current.close * 1.001,
            current.close * 0.97,
            current.close * 0.98,
            item.volume,
        )
        for item in upward
    ]
    assert calculate_entry_labels(current, upward) != calculate_entry_labels(
        current, downward
    )


def test_exit_labels_use_only_future_after_intermediate_state():
    series = candles(70)
    current = series[45]
    state = open_state(current)
    positive = calculate_exit_labels(state, current, series[46:58])
    reversed_future = [
        Candle(
            item.symbol,
            item.timeframe,
            item.open_time,
            item.close_time,
            current.close,
            current.close * 1.001,
            current.close * 0.96,
            current.close * 0.97,
            item.volume,
        )
        for item in series[46:58]
    ]
    negative = calculate_exit_labels(state, current, reversed_future)
    assert positive["future_return_from_current_price"] > negative[
        "future_return_from_current_price"
    ]
    assert positive["material_retracement"] < negative["material_retracement"]


def test_same_bar_triple_barrier_ambiguity_uses_adverse_outcome():
    current = candles(1)[0]
    future = []
    for index in range(12):
        opened = current.close_time + index * BAR
        future.append(
            Candle(
                current.symbol,
                current.timeframe,
                opened,
                opened + BAR,
                current.close,
                current.close * 1.03,
                current.close * 0.97,
                current.close,
                1_000,
            )
        )
    labels = calculate_entry_labels(current, future)
    assert labels["long_tp_before_sl"] == 0
    assert labels["short_tp_before_sl"] == 0


def test_exit_dataset_contains_intermediate_states_not_only_entries():
    dataset = build_exit_dataset(candles(180))
    assert dataset.rows
    counts: dict[str, int] = {}
    for row in dataset.rows:
        assert row.row_kind == "EXIT"
        counts[row.symbol] = counts.get(row.symbol, 0) + 1
    assert max(counts.values()) > 1
    assert len({row.timestamp for row in dataset.rows}) > 1


def test_dataset_versions_and_fingerprint_are_reproducible():
    first = build_entry_dataset(candles(80))
    second = build_entry_dataset(candles(80))
    assert first.feature_version == "entry-features-v1"
    assert first.label_version == "entry-triple-barrier-v1"
    assert first.fingerprint == second.fingerprint


def _row(index: int, label_end_offset: int = 2) -> MLRow:
    timestamp = START + index * BAR
    return MLRow(
        timestamp=timestamp,
        label_end_timestamp=timestamp + label_end_offset * BAR,
        symbol="TESTUSDT",
        timeframe="15m",
        features={"x": float(index)},
        labels={"y": float(index % 2)},
        feature_version="f1",
        label_version="l1",
        row_kind="ENTRY",
    )


def test_purge_removes_training_rows_whose_labels_overlap_evaluation():
    rows = tuple(_row(index, 4) for index in range(12))
    evaluation_start = START + 10 * BAR
    purged = purge_overlapping_rows(rows, evaluation_start=evaluation_start)
    assert all(row.label_end_timestamp <= evaluation_start for row in purged)
    assert len(purged) < len(rows)


def test_chronological_split_purges_boundaries_and_applies_embargo():
    rows = tuple(_row(index) for index in range(80))
    dataset = MLDataset(rows, ("x",), ("y",), "f1", "l1")
    periods = ExperimentPeriods(
        START,
        START + 20 * BAR,
        START + 20 * BAR,
        START + 40 * BAR,
        START + 40 * BAR,
        START + 60 * BAR,
        START + 60 * BAR,
        START + 80 * BAR,
    )
    split = split_dataset_chronologically(dataset, periods, embargo_bars=3)
    assert split.train[-1].label_end_timestamp <= periods.train_end
    assert split.calibration[0].timestamp >= periods.calibration_start + 3 * BAR
    assert split.validation[0].timestamp >= periods.validation_start + 3 * BAR
    assert split.test[0].timestamp >= periods.test_start + 3 * BAR
    assert split.validation[-1].label_end_timestamp <= periods.validation_end
