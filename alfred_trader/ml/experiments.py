"""Reproducible two-stage Phase 3 research runner.

Run ``develop`` first. It downloads/builds only data strictly before the
pre-registered untouched test, trains on TRAIN, calibrates on CALIBRATION, and
reports VALIDATION. Only after the artifact is frozen should ``test`` be run;
that command opens the untouched interval and writes final A/B/C results.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from ..backtest import (
    BacktestConfig,
    BacktestEngine,
    ChallengerBEngine,
    ChallengerCEngine,
    trades_to_csv,
)
from ..domain import Candle
from ..historical import HistoricalDataService
from .artifacts import ArtifactStore, Phase3ModelBundle
from .datasets import (
    DEFAULT_EXPERIMENT_PERIODS,
    MLDataset,
    build_entry_dataset,
    build_exit_dataset,
    combine_datasets,
    split_dataset_chronologically,
)
from .entry_model import EntryPolicy, MLEntryDecisionMaker, XGBoostEntryModel
from .exit_model import AdaptiveExitBrain, XGBoostExitModel
from .labels import ENTRY_LABEL_VERSION, EXIT_LABEL_VERSION
from .registry import ModelMetadata, ModelRegistry


PHASE3_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
PHASE3_TIMEFRAME = "15m"


def _metric_payload(metrics) -> dict[str, object]:
    return metrics.to_dict() if hasattr(metrics, "to_dict") else asdict(metrics)


def _period(start: datetime, end: datetime) -> str:
    return f"[{start.isoformat()}, {end.isoformat()})"


def _load_ranges(
    database: str | Path,
    *,
    start: datetime,
    end: datetime,
    symbols: Sequence[str] = PHASE3_SYMBOLS,
) -> dict[str, tuple[Candle, ...]]:
    service = HistoricalDataService(database)
    return {
        symbol: service.get_candles(symbol, PHASE3_TIMEFRAME, start, end)
        for symbol in symbols
    }


def _summary(dataset: MLDataset, partitions) -> dict[str, object]:
    return {
        "rows": len(dataset.rows),
        "train_rows": len(partitions.train),
        "calibration_rows": len(partitions.calibration),
        "validation_rows": len(partitions.validation),
        "test_rows": len(partitions.test),
        "feature_version": dataset.feature_version,
        "label_version": dataset.label_version,
        "fingerprint": dataset.fingerprint,
    }


def run_development(
    *,
    database: str | Path,
    artifact_root: str | Path,
) -> dict[str, object]:
    """Train/calibrate/freeze models without loading untouched-test candles."""

    periods = DEFAULT_EXPERIMENT_PERIODS
    candles = _load_ranges(
        database, start=periods.train_start, end=periods.test_start
    )
    entry_dataset = combine_datasets(
        build_entry_dataset(values, source="Binance public historical candles")
        for values in candles.values()
    )
    entry_partitions = split_dataset_chronologically(entry_dataset, periods)
    if not (
        entry_partitions.train
        and entry_partitions.calibration
        and entry_partitions.validation
    ):
        raise RuntimeError("Pre-test entry partitions are incomplete.")

    created_at = datetime.now(timezone.utc)
    suffix = created_at.strftime("%Y%m%dT%H%M%SZ")
    entry_id = f"entry-xgb-v1-{suffix}"
    exit_id = f"exit-xgb-v1-{suffix}"
    bundle_id = f"phase3-bundle-v1-{suffix}"

    entry_model = XGBoostEntryModel(entry_id, ENTRY_LABEL_VERSION).fit(
        entry_partitions.train, entry_partitions.calibration
    )
    entry_validation = entry_model.evaluate(entry_partitions.validation)

    exit_dataset = combine_datasets(
        build_exit_dataset(
            values,
            entry_probability_provider=entry_model.current_direction_probability,
            source="Binance public historical candles",
        )
        for values in candles.values()
    )
    exit_partitions = split_dataset_chronologically(exit_dataset, periods)
    if not (
        exit_partitions.train
        and exit_partitions.calibration
        and exit_partitions.validation
    ):
        raise RuntimeError("Pre-test exit partitions are incomplete.")
    exit_model = XGBoostExitModel(exit_id, EXIT_LABEL_VERSION).fit(
        exit_partitions.train, exit_partitions.calibration
    )
    exit_validation = exit_model.evaluate(exit_partitions.validation)
    bundle = Phase3ModelBundle(bundle_id, entry_model, exit_model)

    root = Path(artifact_root)
    store = ArtifactStore(root / "models")
    registry = ModelRegistry(root / "registry.json")
    training_period = _period(periods.train_start, periods.train_end)
    calibration_period = _period(
        periods.calibration_start, periods.calibration_end
    )
    common_config = {
        "symbols": list(PHASE3_SYMBOLS),
        "timeframe": PHASE3_TIMEFRAME,
        "validation_period": _period(
            periods.validation_start, periods.validation_end
        ),
        "untouched_test_period": _period(periods.test_start, periods.test_end),
        "embargo_bars": 12,
        "hyperparameter_trials": 0,
    }
    entry_metrics = {
        key: _metric_payload(value) for key, value in entry_validation.items()
    }
    exit_metrics = {
        key: _metric_payload(value) for key, value in exit_validation.items()
    }
    entry_metadata = ModelMetadata(
        model_id=entry_id,
        model_type="xgboost_entry_brain",
        training_period=training_period,
        calibration_period=calibration_period,
        feature_version=entry_dataset.feature_version,
        label_version=entry_dataset.label_version,
        hyperparameters=entry_model.config.as_xgboost_params(),
        metrics=entry_metrics,
        created_at=created_at,
        code_data_configuration={
            **common_config,
            "dataset_fingerprint": entry_dataset.fingerprint,
            "sample_counts": _summary(entry_dataset, entry_partitions),
        },
        artifact_path=f"models/{entry_id}/model.joblib",
        tuning_trials=0,
    )
    exit_metadata = ModelMetadata(
        model_id=exit_id,
        model_type="xgboost_exit_brain",
        training_period=training_period,
        calibration_period=calibration_period,
        feature_version=exit_dataset.feature_version,
        label_version=exit_dataset.label_version,
        hyperparameters=asdict(exit_model.config),
        metrics=exit_metrics,
        created_at=created_at,
        code_data_configuration={
            **common_config,
            "dataset_fingerprint": exit_dataset.fingerprint,
            "sample_counts": _summary(exit_dataset, exit_partitions),
        },
        artifact_path=f"models/{exit_id}/model.joblib",
        tuning_trials=0,
    )
    bundle_metadata = ModelMetadata(
        model_id=bundle_id,
        model_type="phase3_entry_exit_bundle",
        training_period=training_period,
        calibration_period=calibration_period,
        feature_version=(
            f"{entry_dataset.feature_version}+{exit_dataset.feature_version}"
        ),
        label_version=f"{entry_dataset.label_version}+{exit_dataset.label_version}",
        hyperparameters={
            "entry_policy": asdict(bundle.entry_policy),
            "exit_policy": asdict(bundle.exit_policy),
        },
        metrics={"entry": entry_metrics, "exit": exit_metrics},
        created_at=created_at,
        code_data_configuration={
            **common_config,
            "entry_model_id": entry_id,
            "exit_model_id": exit_id,
        },
        artifact_path=f"models/{bundle_id}/model.joblib",
        tuning_trials=0,
    )
    store.save(entry_id, entry_model, entry_metadata, registry=registry)
    store.save(exit_id, exit_model, exit_metadata, registry=registry)
    store.save(bundle_id, bundle, bundle_metadata, registry=registry)

    report = {
        "stage": "development_only_test_not_opened",
        "created_at": created_at.isoformat(),
        "bundle_id": bundle_id,
        "entry_model_id": entry_id,
        "exit_model_id": exit_id,
        "entry_dataset": _summary(entry_dataset, entry_partitions),
        "exit_dataset": _summary(exit_dataset, exit_partitions),
        "entry_validation_metrics": entry_metrics,
        "exit_validation_metrics": exit_metrics,
        "periods": common_config,
    }
    run_directory = root / "runs" / bundle_id
    run_directory.mkdir(parents=True, exist_ok=False)
    (run_directory / "development.json").write_text(
        json.dumps(report, indent=2, sort_keys=True), encoding="utf-8"
    )
    return report


def _backtest_payload(result) -> dict[str, object]:
    metrics = result.metrics
    return {
        "variant": result.strategy_variant,
        "model_versions": list(result.model_versions),
        "net_return": metrics.total_return_pct,
        "net_pnl": metrics.net_pnl,
        "trade_count": metrics.trade_count,
        "win_rate": metrics.win_rate,
        "profit_factor": metrics.profit_factor,
        "max_drawdown": metrics.max_drawdown,
        "average_r": metrics.average_r_multiple,
        "average_win": metrics.average_win,
        "average_loss": metrics.average_loss,
        "sharpe": metrics.sharpe_ratio,
        "sortino": metrics.sortino_ratio,
        "fees": metrics.total_fees,
        "slippage": metrics.total_estimated_slippage,
        "turnover": metrics.turnover,
        "average_trade_duration_seconds": metrics.average_trade_duration_seconds,
        "mfe_capture_ratio": metrics.average_mfe_capture_ratio,
        "profit_giveback": metrics.total_profit_giveback,
        "exit_action_counts": dict(metrics.exit_action_counts),
        "partial_exit_count": metrics.partial_exit_count,
        "stop_move_count": metrics.stop_move_count,
        "risk_engine_veto_count": metrics.risk_engine_veto_count,
        "average_exit_efficiency": metrics.average_exit_efficiency,
        "trade_sample": [
            {
                "id": trade.id,
                "direction": trade.direction.value,
                "entry": trade.entry_timestamp.isoformat(),
                "exit": trade.exit_timestamp.isoformat() if trade.exit_timestamp else None,
                "exit_reason": trade.exit_reason,
                "net_pnl": trade.net_pnl,
                "mfe": trade.mfe,
                "mae": trade.mae,
                "actions": list(trade.position_actions),
            }
            for trade in result.trades[:5]
        ],
    }


def run_untouched_test(
    *,
    database: str | Path,
    artifact_root: str | Path,
    bundle_id: str,
) -> dict[str, object]:
    """Open the frozen untouched interval and evaluate A/B/C without tuning."""

    periods = DEFAULT_EXPERIMENT_PERIODS
    root = Path(artifact_root)
    run_directory = root / "runs" / bundle_id
    test_path = run_directory / "untouched_test.json"
    if test_path.exists():
        raise FileExistsError(
            "Untouched-test results already exist for this bundle and will not be overwritten."
        )
    bundle = ArtifactStore(root / "models").load_bundle(bundle_id)
    candles = _load_ranges(database, start=periods.test_start, end=periods.test_end)

    entry_test_dataset = combine_datasets(
        build_entry_dataset(values, source="Binance public historical candles")
        for values in candles.values()
    )
    exit_test_dataset = combine_datasets(
        build_exit_dataset(
            values,
            entry_probability_provider=bundle.entry_model.current_direction_probability,
            source="Binance public historical candles",
        )
        for values in candles.values()
    )
    entry_test_metrics = {
        key: _metric_payload(value)
        for key, value in bundle.entry_model.evaluate(entry_test_dataset.rows).items()
    }
    exit_test_metrics = {
        key: _metric_payload(value)
        for key, value in bundle.exit_model.evaluate(exit_test_dataset.rows).items()
    }

    comparisons: dict[str, dict[str, object]] = {}
    journals = run_directory / "untouched_trade_journals"
    journals.mkdir(parents=True, exist_ok=False)
    for symbol, values in candles.items():
        config = BacktestConfig(
            symbol=symbol,
            timeframe=PHASE3_TIMEFRAME,
            start=periods.test_start,
            end=periods.test_end,
        )
        baseline = BacktestEngine(config).run(values)
        exit_brain_b = AdaptiveExitBrain(
            bundle.exit_model,
            config=bundle.exit_policy,
            current_entry_probability_provider=bundle.entry_model.current_direction_probability,
        )
        challenger_b = ChallengerBEngine(
            config, position_manager=exit_brain_b
        ).run(values)
        exit_brain_c = AdaptiveExitBrain(
            bundle.exit_model,
            config=bundle.exit_policy,
            current_entry_probability_provider=bundle.entry_model.current_direction_probability,
        )
        ml_entry = MLEntryDecisionMaker(
            bundle.entry_model,
            policy=EntryPolicy(bundle.entry_policy),
        )
        challenger_c = ChallengerCEngine(
            config,
            position_manager=exit_brain_c,
            ml_entry_decision_maker=ml_entry,
        ).run(values)
        variants = {
            "Baseline A": baseline,
            "Challenger B": challenger_b,
            "Challenger C": challenger_c,
        }
        comparisons[symbol] = {
            name: _backtest_payload(result) for name, result in variants.items()
        }
        for name, result in variants.items():
            safe_name = name.lower().replace(" ", "_")
            (journals / f"{symbol}_{safe_name}.csv").write_text(
                trades_to_csv(result.trades), encoding="utf-8", newline=""
            )

    report = {
        "stage": "untouched_test_opened_once",
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "bundle_id": bundle_id,
        "test_period": _period(periods.test_start, periods.test_end),
        "symbols": list(PHASE3_SYMBOLS),
        "entry_test_samples": len(entry_test_dataset.rows),
        "exit_test_samples": len(exit_test_dataset.rows),
        "entry_test_metrics": entry_test_metrics,
        "exit_test_metrics": exit_test_metrics,
        "comparisons": comparisons,
        "post_test_tuning": False,
    }
    test_path.write_text(
        json.dumps(report, indent=2, sort_keys=True), encoding="utf-8"
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run pre-registered Phase 3 research.")
    parser.add_argument("stage", choices=("develop", "test"))
    parser.add_argument("--database", default="data/alfred_historical.sqlite3")
    parser.add_argument("--artifact-root", default="artifacts/phase3")
    parser.add_argument("--bundle-id")
    args = parser.parse_args()
    if args.stage == "develop":
        result = run_development(
            database=args.database, artifact_root=args.artifact_root
        )
    else:
        if not args.bundle_id:
            parser.error("--bundle-id is required for the test stage")
        result = run_untouched_test(
            database=args.database,
            artifact_root=args.artifact_root,
            bundle_id=args.bundle_id,
        )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
