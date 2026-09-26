# Phase 3 Pre-Registered Experiment Plan

Status: **frozen before loading or evaluating the untouched test interval**.

Data-integrity amendment, recorded before model training and before the untouched
test was opened: the originally proposed January 1 training start was moved to
April 1. Binance's public archive contains a shortened candle at
`2023-03-24 12:30 UTC` during an exchange outage, followed by absent 15-minute
boundaries. ALFRED correctly rejected that interval instead of inventing bars or
silently changing timestamps. The April start was selected as the first clean
month boundary after that source outage; no model or trading result informed the
change.

This plan was written before Phase 3 untouched-test results were opened. January 2024 is already-known development evidence and is excluded from every Phase 3 split below. It remains available only as the frozen Phase 2 reproducibility check.

## Data and chronology

- Source: Binance public spot candles
- Symbols: `BTCUSDT`, `ETHUSDT`, `SOLUSDT`
- Timeframe: `15m`
- Complete research interval: `[2023-04-01 00:00 UTC, 2024-01-01 00:00 UTC)`
- Training: `[2023-04-01 00:00 UTC, 2023-07-01 00:00 UTC)`
- Calibration: `[2023-07-01 00:00 UTC, 2023-09-01 00:00 UTC)`
- Validation: `[2023-09-01 00:00 UTC, 2023-11-01 00:00 UTC)`
- Untouched test: `[2023-11-01 00:00 UTC, 2024-01-01 00:00 UTC)`
- Feature warm-up: 30 candles
- Label horizon: 12 candles (3 hours)
- Purge: discard any sample whose label window crosses the end of its assigned split
- Embargo: exclude the first 12 samples of calibration, validation, and test
- Random splitting or shuffling: prohibited

The untouched interval may be read exactly once for the final evaluation. If implementation defects are discovered after opening it, corrected code must be reported as a post-test repair and the interval can no longer be described as untouched for further tuning.

## Versioned labels

Entry label version: `entry-triple-barrier-v1`

- favorable barrier: `+1.50%` from the current close
- adverse barrier: `-1.00%` from the current close
- LONG and SHORT barriers are mirrored
- same-candle favorable/adverse ambiguity: adverse barrier wins
- additional labels: horizon return, horizon volatility, future MFE, future MAE

Exit label version: `exit-remaining-opportunity-v1`

- horizon: 12 candles
- continuation threshold: `+0.50%` direction-adjusted remaining MFE
- material retracement: direction-adjusted adverse move from the current price of at least the greater of `0.50%` or `50%` of favorable excursion accumulated at the sample time
- next target versus current stop: adverse stop wins a same-candle ambiguity
- profit giveback: peak direction-adjusted favorable excursion from entry through the label window minus direction-adjusted horizon-end return from entry, floored at zero

These definitions are research conventions, not claims of objective truth. They may be replaced only under a new label-version identifier.

## Fixed model baselines

Implementation: XGBoost scikit-learn adapters with deterministic seed `42`.

Classifier parameters:

- estimators: `120`
- depth: `3`
- learning rate: `0.05`
- row subsample: `0.80`
- column subsample: `0.80`
- objective: binary logistic
- evaluation metric: log loss
- tuning trials: `0`

Regressor parameters are identical except for a squared-error objective. Raw classifier probabilities are calibrated with chronological sigmoid/Platt calibration fit only on the calibration split.

## Frozen policy thresholds

Entry Brain:

- minimum calibrated directional success probability: `0.44`
- minimum LONG-versus-SHORT probability gap: `0.05`
- maximum uncertainty score: `0.95`
- maximum out-of-distribution feature fraction: `0.35`
- otherwise: `WAIT`

The `0.44` threshold is a pre-registered base-rate-aware starting point for the declared 1.5-to-1 gross barrier ratio; it was not selected from an equity curve.

Exit Brain:

- full exit: expected remaining return `<= -0.10%`, retracement probability `>= 0.60`, and continuation probability `<= 0.45`
- partial profit: profitable position, expected remaining return `<= 0`, and retracement probability `>= 0.55`; close `40%` of remaining size
- risk reduction: materially adverse forecast on a non-profitable position; close `25%` of remaining size
- move stop: at least `+1.0R` with retracement probability `>= 0.50`
- trail stop: at least `+1.5R`, continuation probability `>= 0.55`, and positive expected remaining return
- deterministic trailing distance: `2.0 × ATR`
- otherwise: `HOLD`

Model uncertainty or out-of-distribution state cannot justify widening risk. The conservative fallback is `HOLD` unless hard risk rules require exposure reduction or exit.

## Trading comparison

- Baseline A: frozen Phase 2 entry and fixed SL/TP1/TP2/TP3
- Challenger B: frozen Baseline A entries and Adaptive Exit Brain
- Challenger C: ML Entry Brain and the same Adaptive Exit Brain
- starting equity: `10,000 USDT`
- requested risk: `0.50%` per trade
- execution latency: one whole bar
- fee: taker `5 bps` per fill
- round-trip spread: `2 bps`
- slippage: `1 bp` per fill
- funding: explicitly not modeled
- Risk Engine: identical production implementation for A, B, and C

No threshold, feature, label, model parameter, or execution assumption may be modified after viewing the untouched-test comparison to make a result look profitable.
