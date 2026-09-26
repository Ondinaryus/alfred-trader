from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.domain import Action, MarketSnapshot
from alfred_trader.ml.artifacts import ArtifactStore
from alfred_trader.ml.calibration import SigmoidCalibrator
from alfred_trader.ml.datasets import MLRow
from alfred_trader.ml.entry_model import (
    EntryModelConfig,
    EntryPolicy,
    EntryPrediction,
    XGBoostEntryModel,
)
from alfred_trader.ml.evaluation import exit_efficiency, mfe_capture_ratio, profit_giveback
from alfred_trader.ml.exit_model import (
    AdaptiveExitBrain,
    ExitPrediction,
)
from alfred_trader.ml.features import ENTRY_FEATURE_NAMES
from alfred_trader.ml.registry import ModelMetadata, ModelRegistry
from alfred_trader.position import PositionAction, PositionState


START = datetime(2023, 1, 1, tzinfo=timezone.utc)


def entry_row(index: int, *, calibration: bool = False) -> MLRow:
    timestamp = START + timedelta(minutes=15 * index)
    values = {
        name: (index + offset) / 100.0
        for offset, name in enumerate(ENTRY_FEATURE_NAMES)
    }
    values["rsi"] = 30.0 + index % 40
    values["technical_score"] = (index % 100) / 100.0
    long_label = 1.0 if index % 4 in (0, 1) else 0.0
    short_label = 1.0 if index % 4 in (2, 3) else 0.0
    return MLRow(
        timestamp=timestamp,
        label_end_timestamp=timestamp + timedelta(hours=3),
        symbol="TESTUSDT",
        timeframe="15m",
        features=values,
        labels={
            "long_tp_before_sl": long_label,
            "short_tp_before_sl": short_label,
            "future_return": 0.01 if long_label else -0.01,
            "future_volatility": 0.02,
            "future_MFE": 0.02,
            "future_MAE": -0.01,
        },
        feature_version="entry-features-v1",
        label_version="entry-triple-barrier-v1",
        row_kind="ENTRY",
    )


def test_probability_calibration_uses_only_supplied_chronological_rows():
    timestamps = [START + timedelta(days=index) for index in range(6)]
    calibrator = SigmoidCalibrator().fit(
        [0.1, 0.2, 0.4, 0.6, 0.8, 0.9],
        [0, 0, 0, 1, 1, 1],
        timestamps,
    )
    untouched_test_time = START + timedelta(days=100)
    assert untouched_test_time not in calibrator.fitted_timestamps
    assert calibrator.fitted_start == timestamps[0]
    assert calibrator.fitted_end == timestamps[-1]


def test_calibrated_probability_is_always_within_unit_interval():
    timestamps = [START + timedelta(days=index) for index in range(4)]
    calibrator = SigmoidCalibrator().fit([0.0, 0.2, 0.8, 1.0], [0, 0, 1, 1], timestamps)
    values = calibrator.predict([0.0, 0.5, 1.0])
    assert all(0.0 <= value <= 1.0 for value in values)


def test_entry_model_trains_two_calibrated_probabilities():
    train = [entry_row(index) for index in range(40)]
    calibration = [entry_row(index) for index in range(40, 56)]
    model = XGBoostEntryModel(
        "entry-test-v1",
        "entry-triple-barrier-v1",
        config=EntryModelConfig(n_estimators=5, max_depth=2, n_jobs=1),
    ).fit(train, calibration)
    prediction = model.predict_features(calibration[0].features)
    assert 0 <= prediction.calibrated_long_probability <= 1
    assert 0 <= prediction.calibrated_short_probability <= 1
    assert prediction.model_version == "entry-test-v1"
    assert prediction.primary_features


def test_entry_policy_keeps_wait_as_first_class_outcome():
    prediction = EntryPrediction(
        raw_long_probability=0.5,
        raw_short_probability=0.5,
        calibrated_long_probability=0.45,
        calibrated_short_probability=0.44,
        uncertainty=0.98,
        ood_fraction=0.0,
        model_version="entry-v1",
        feature_version="entry-features-v1",
        primary_features=(),
    )
    result = EntryPolicy().decide(prediction)
    assert result.action == Action.WAIT
    assert any("WAIT" in reason for reason in result.reasons)


def position(*, price: float, unrealized: float, current_r: float) -> PositionState:
    return PositionState(
        trade_id="position-1",
        symbol="SOLUSDT",
        direction=Action.LONG,
        entry_time=START,
        entry_price=100.0,
        current_price=price,
        initial_stop=95.0,
        current_stop=95.0,
        targets=(108.0, 112.0, 120.0),
        initial_confidence=0.7,
        current_confidence=0.7,
        position_size=10.0,
        remaining_position_size=10.0,
        approved_leverage=3,
        unrealized_pnl=unrealized,
        realized_pnl=0.0,
        current_r=current_r,
        mfe=max(unrealized, 0.0),
        mae=min(unrealized, 0.0),
        bars_in_trade=8,
        original_reasons=("entry",),
        current_reasons=("current",),
        last_position_action=PositionAction.HOLD,
        last_evaluation_time=START + timedelta(hours=2),
    )


def snapshot(price: float) -> MarketSnapshot:
    return MarketSnapshot(
        symbol="SOLUSDT",
        price=price,
        technical_score=60,
        derivatives_score=50,
        news_score=50,
        social_score=50,
        volatility=0.02,
        timestamp=START + timedelta(hours=2),
        timeframe="15m",
        return_1=0.001,
        ema_fast=price,
        ema_slow=price * 0.999,
        rsi=55,
        atr=1.0,
        candle_count=100,
    )


def prediction(*, continuation: float, retracement: float, expected: float) -> ExitPrediction:
    return ExitPrediction(
        raw_continuation_probability=continuation,
        raw_retracement_probability=retracement,
        continuation_probability=continuation,
        retracement_probability=retracement,
        expected_remaining_return=expected,
        uncertainty=0.3,
        ood_fraction=0.0,
        model_version="exit-test-v1",
        feature_version="exit-features-v1",
        primary_features=(("momentum_change", 0.4),),
    )


def test_exit_brain_can_exit_profitable_position_before_fixed_tp():
    brain = AdaptiveExitBrain(model=object())
    state = position(price=110.0, unrealized=100.0, current_r=2.0)
    result = brain._policy_decision(
        state,
        snapshot(110.0),
        prediction(continuation=0.30, retracement=0.75, expected=-0.004),
    )
    assert result.action == PositionAction.EXIT_FULL
    assert state.targets[-1] > state.current_price


def test_exit_brain_can_hold_profitable_position_when_edge_remains_positive():
    brain = AdaptiveExitBrain(model=object())
    state = position(price=103.0, unrealized=30.0, current_r=0.6)
    result = brain._policy_decision(
        state,
        snapshot(103.0),
        prediction(continuation=0.72, retracement=0.20, expected=0.008),
    )
    assert result.action == PositionAction.HOLD


def test_negative_pnl_alone_does_not_force_exit():
    brain = AdaptiveExitBrain(model=object())
    state = position(price=98.0, unrealized=-20.0, current_r=-0.4)
    result = brain._policy_decision(
        state,
        snapshot(98.0),
        prediction(continuation=0.70, retracement=0.25, expected=0.006),
    )
    assert result.action == PositionAction.HOLD


def test_mfe_capture_and_profit_giveback_do_not_hide_negative_outcome():
    assert mfe_capture_ratio(300, 400) == pytest.approx(0.75)
    assert mfe_capture_ratio(-100, 400) == pytest.approx(-0.25)
    assert profit_giveback(260, 400) == pytest.approx(140)
    assert profit_giveback(-100, 400) == pytest.approx(500)
    assert mfe_capture_ratio(10, 0) is None


def test_exit_efficiency_is_explicit_post_trade_ratio():
    assert exit_efficiency(0.03, 0.04) == pytest.approx(0.75)
    assert exit_efficiency(-0.01, 0.04) == pytest.approx(-0.25)
    assert exit_efficiency(-0.01, 0.0) is None


def test_model_registry_and_artifact_are_append_only(tmp_path):
    store = ArtifactStore(tmp_path / "artifacts")
    registry = ModelRegistry(tmp_path / "registry.json")
    metadata = ModelMetadata(
        model_id="entry-v1",
        model_type="xgboost_entry",
        training_period="2023-01-01/2023-07-01",
        calibration_period="2023-07-01/2023-09-01",
        feature_version="entry-features-v1",
        label_version="entry-triple-barrier-v1",
        hyperparameters={"n_estimators": 5},
        metrics={"brier": 0.2},
        created_at=START,
        code_data_configuration={"fingerprint": "abc"},
        artifact_path="entry-v1/model.joblib",
    )
    path = store.save("entry-v1", {"trained": True}, metadata, registry=registry)
    assert path.exists()
    assert store.load("entry-v1") == {"trained": True}
    assert registry.get("entry-v1").feature_version == "entry-features-v1"
    with pytest.raises(FileExistsError):
        store.save("entry-v1", {}, metadata, registry=registry)
