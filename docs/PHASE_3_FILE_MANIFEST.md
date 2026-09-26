# Phase 3 File Manifest

This manifest records the durable files created or changed for Phase 3. Python
bytecode, pytest caches, the virtual environment, the Streamlit smoke-test
database, and the reproducible local candle cache are not deliverables.

## Changed

- `.gitignore`
- `AGENTS.md`
- `README.md`
- `app.py`
- `requirements.txt`
- `alfred_trader/__init__.py`
- `alfred_trader/paper.py`
- `alfred_trader/risk.py`
- `alfred_trader/backtest/__init__.py`
- `alfred_trader/backtest/engine.py`
- `alfred_trader/backtest/metrics.py`
- `alfred_trader/backtest/models.py`
- `docs/BASELINE_BACKTEST.md`
- `docs/MASTER_SPEC.md`
- `docs/PHASE_3_DESIGN.md`
- `docs/ROADMAP.md`
- `tests/test_backtest_metrics.py`
- `tests/test_paper.py`

## Created source, documentation, and tests

- `alfred_trader/position.py`
- `alfred_trader/backtest/adaptive.py`
- `alfred_trader/ml/__init__.py`
- `alfred_trader/ml/artifacts.py`
- `alfred_trader/ml/calibration.py`
- `alfred_trader/ml/datasets.py`
- `alfred_trader/ml/entry_model.py`
- `alfred_trader/ml/evaluation.py`
- `alfred_trader/ml/exit_model.py`
- `alfred_trader/ml/experiments.py`
- `alfred_trader/ml/features.py`
- `alfred_trader/ml/labels.py`
- `alfred_trader/ml/registry.py`
- `docs/PHASE_3_EXPERIMENT_PLAN.md`
- `docs/PHASE_3_RESULTS.md`
- `docs/PHASE_3_FILE_MANIFEST.md`
- `tests/test_adaptive_backtest.py`
- `tests/test_ml_datasets.py`
- `tests/test_ml_models.py`
- `tests/test_position.py`

## Generated, versioned research artifacts

- `artifacts/phase3/registry.json`
- `artifacts/phase3/models/entry-xgb-v1-20260921T183604Z/metadata.json`
- `artifacts/phase3/models/entry-xgb-v1-20260921T183604Z/model.joblib`
- `artifacts/phase3/models/exit-xgb-v1-20260921T183604Z/metadata.json`
- `artifacts/phase3/models/exit-xgb-v1-20260921T183604Z/model.joblib`
- `artifacts/phase3/models/phase3-bundle-v1-20260921T183604Z/metadata.json`
- `artifacts/phase3/models/phase3-bundle-v1-20260921T183604Z/model.joblib`
- `artifacts/phase3/runs/phase3-bundle-v1-20260921T183604Z/development.json`
- `artifacts/phase3/runs/phase3-bundle-v1-20260921T183604Z/diagnostic_repair.json`
- `artifacts/phase3/runs/phase3-bundle-v1-20260921T183604Z/untouched_test.json`
- `artifacts/phase3/runs/phase3-bundle-v1-20260921T183604Z/untouched_trade_journals/BTCUSDT_baseline_a.csv`
- `artifacts/phase3/runs/phase3-bundle-v1-20260921T183604Z/untouched_trade_journals/BTCUSDT_challenger_b.csv`
- `artifacts/phase3/runs/phase3-bundle-v1-20260921T183604Z/untouched_trade_journals/BTCUSDT_challenger_c.csv`
- `artifacts/phase3/runs/phase3-bundle-v1-20260921T183604Z/untouched_trade_journals/ETHUSDT_baseline_a.csv`
- `artifacts/phase3/runs/phase3-bundle-v1-20260921T183604Z/untouched_trade_journals/ETHUSDT_challenger_b.csv`
- `artifacts/phase3/runs/phase3-bundle-v1-20260921T183604Z/untouched_trade_journals/ETHUSDT_challenger_c.csv`
- `artifacts/phase3/runs/phase3-bundle-v1-20260921T183604Z/untouched_trade_journals/SOLUSDT_baseline_a.csv`
- `artifacts/phase3/runs/phase3-bundle-v1-20260921T183604Z/untouched_trade_journals/SOLUSDT_challenger_b.csv`
- `artifacts/phase3/runs/phase3-bundle-v1-20260921T183604Z/untouched_trade_journals/SOLUSDT_challenger_c.csv`

## Local runtime state, intentionally excluded from the delivery archive

- `data/alfred_historical.sqlite3` — updated Binance candle cache
- `scratch/streamlit_smoke.sqlite3` — disposable smoke-test paper database
- `scratch/streamlit_smoke_final.sqlite3` — final disposable smoke-test paper database
