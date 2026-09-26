# Phase 3 Research Results

## Result in one sentence

The first supervised Entry and Exit Brains were implemented without look-ahead
data or post-test tuning, but every Baseline A / Challenger B / Challenger C run
lost money on the untouched November–December 2023 interval. Challenger B
improved ETH but degraded BTC and SOL; Challenger C greatly reduced BTC and ETH
losses by trading only 3 and 5 times, then performed worse than both alternatives
on SOL. No challenger is promoted.

This is a research result, not a profitability claim. January 2024 remained
development-known evidence and was not used for model selection.

## Frozen experiment identity

- Bundle: `phase3-bundle-v1-20260921T183604Z`
- Entry model: `entry-xgb-v1-20260921T183604Z`
- Exit model: `exit-xgb-v1-20260921T183604Z`
- Entry features: `entry-features-v1`
- Exit features: `exit-features-v1`
- Entry labels: `entry-triple-barrier-v1`
- Exit labels: `exit-remaining-opportunity-v1`
- Hyperparameter trials: `0`
- Random seed: `42`
- Calibration: chronological sigmoid/Platt calibration
- Test opened: `2026-09-21T18:41:25.009469+00:00`
- Post-test model, feature, label, or policy tuning: none

Artifacts and the append-only registry identify the exact models used for every
adaptive decision. The full preregistration is in
`docs/PHASE_3_EXPERIMENT_PLAN.md`.

## Data and chronological periods

Source data was Binance public spot OHLCV at 15-minute resolution for BTCUSDT,
ETHUSDT, and SOLUSDT.

| Split | Half-open UTC interval | Purpose |
|---|---|---|
| Train | 2023-04-01 to 2023-07-01 | Fit XGBoost estimators |
| Calibration | 2023-07-01 to 2023-09-01 | Fit Platt calibrators only |
| Validation | 2023-09-01 to 2023-11-01 | Pre-test model evaluation |
| Untouched test | 2023-11-01 to 2024-01-01 | Final A/B/C comparison |

The original preregistration proposed a January training start. Before training
and before opening the untouched test, ALFRED rejected a real shortened Binance
candle at `2023-03-24 12:30 UTC` and the absent interval boundaries that followed
during an exchange outage. The training start was moved to the first clean month
boundary, April 1. No candle was fabricated or timestamp-normalized, and no model
or trading result informed this data-integrity amendment.

The test contained 5,856 candles per symbol. January 2024 is excluded because its
BTC, ETH, and SOL Baseline A losses were already known.

## Dataset construction

Every feature row ends at timestamp T. The label window begins after T and may
use future candles only for the offline target. A 12-bar label horizon, boundary
purge, and 12-sample per-series embargo prevent overlapping label windows from
crossing split boundaries. Time-series rows are never shuffled.

| Dataset | All pre-test rows | Train | Calibration | Validation | Fingerprint |
|---|---:|---:|---:|---:|---|
| Entry | 61,509 | 26,085 | 17,784 | 17,496 | `37ea9953…9b19c6a` |
| Exit intermediate states | 39,352 | 16,901 | 11,178 | 11,079 | `c450261d…5caf77` |

The untouched test produced 17,445 Entry rows and 11,493 intermediate open-trade
Exit rows.

### Entry labels

For both hypothetical LONG and SHORT states, the primary binary label asks
whether a 1.50% favorable barrier occurred before a 1.00% adverse barrier within
12 bars. An ambiguous same candle is labeled adverse-first. The same rows also
record future return, volatility, MFE, and MAE.

### Exit labels

Exit rows are generated at intermediate states of Baseline A trades, not only at
entry. Targets include favorable continuation, material retracement, return from
the current price, remaining MFE/MAE, next target before stop, and profit
giveback. Material retracement means an adverse move of at least the greater of
0.50% or 50% of favorable excursion accumulated at T.

These definitions are declared research conventions, not objectively correct
targets.

## Model and calibration configuration

The transparent baseline uses two `XGBClassifier` models for LONG/SHORT entry,
two classifiers for continuation/retracement, and one `XGBRegressor` for expected
remaining return. Each uses 120 trees, depth 3, learning rate 0.05, 0.80 row and
column subsampling, histogram trees, and seed 42. No hyperparameter search was
performed.

Entry and Exit policies are explicit code outside the estimators. `WAIT` and
model abstention are first-class outcomes. ATR stop placement is deterministic;
the model cannot invent an unconstrained stop. The frozen thresholds are listed
in the experiment plan and model metadata.

## Predictive metrics

### Validation, before opening the test

| Target | Samples | Brier | Log loss | ECE | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Entry LONG | 17,496 | 0.0863 | 0.2968 | 0.0266 | 0.4444 | 0.0065 | 0.0127 |
| Entry SHORT | 17,496 | 0.0720 | 0.2570 | 0.0198 | 0.4500 | 0.0061 | 0.0120 |
| Exit continuation | 11,079 | 0.2157 | 0.6206 | 0.0370 | 0.6405 | 0.4284 | 0.5134 |
| Exit retracement | 11,079 | 0.2015 | 0.5876 | 0.0185 | 0.6451 | 0.4704 | 0.5441 |

Validation expected-remaining-return MAE was 0.005712, with mean error
`-0.000037`.

### Untouched test

| Target | Samples | Brier | Log loss | ECE | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Entry LONG | 17,445 | 0.1311 | 0.4168 | 0.0398 | 0.3810 | 0.0206 | 0.0391 |
| Entry SHORT | 17,445 | 0.1189 | 0.3825 | 0.0107 | 0.3423 | 0.0140 | 0.0270 |
| Exit continuation | 11,493 | 0.2139 | 0.6165 | 0.0294 | 0.7234 | 0.6274 | 0.6720 |
| Exit retracement | 11,493 | 0.2191 | 0.6285 | 0.0435 | 0.7011 | 0.6169 | 0.6563 |

Test expected-remaining-return MAE was 0.009597, with mean error `-0.000294`.
The Entry classifier's very low recall is a material failure, even though its
calibration scores are finite. High accuracy mainly reflects imbalanced labels
and is not evidence of a useful trading model.

## Trading assumptions

All A/B/C comparisons use 10,000 USDT starting equity, 0.50% requested account
risk, the same production Risk Engine, one-bar execution latency, 5 bps taker
fees, a 2 bps round-trip spread, and 1 bp directional slippage per fill. Funding,
borrow availability, liquidation, market impact, and partial order fills are not
modeled. Adaptive partial position exits are modeled and costed.

## Untouched trading comparison

Return, drawdown, and PnL are realized-account results. Turnover is gross
round-trip notional divided by starting equity.

| Symbol / variant | Return | Net PnL | Trades | Win rate | PF | Max DD | Avg R | Avg win | Avg loss | Sharpe | Sortino | Fees | Slippage | Turnover | Avg duration |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| BTC A | -6.8358% | -683.58 | 95 | 30.53% | 0.3956 | 7.0465% | -0.2210 | 15.43 | -17.14 | -7.6959 | -9.5548 | 512.29 | 102.46 | 102.44x | 44.84m |
| BTC B | -7.0854% | -708.54 | 92 | 31.52% | 0.3663 | 7.0854% | -0.2284 | 14.12 | -17.75 | -8.0419 | -9.5898 | 487.54 | 97.51 | 97.50x | 44.84m |
| BTC C | -0.4373% | -43.73 | 3 | 0.00% | 0.0000 | 0.4373% | -0.5836 | N/A | -14.58 | N/A | N/A | 6.39 | 1.28 | 1.28x | 35.00m |
| ETH A | -7.1130% | -711.30 | 76 | 26.32% | 0.3322 | 7.1130% | -0.2681 | 17.69 | -19.02 | -8.0438 | -9.4676 | 402.56 | 80.51 | 80.53x | 44.01m |
| ETH B | -6.0565% | -605.65 | 79 | 29.11% | 0.4042 | 7.0025% | -0.2253 | 17.86 | -18.15 | -6.7190 | -8.4319 | 433.50 | 86.70 | 86.70x | 44.24m |
| ETH C | -0.3867% | -38.67 | 5 | 40.00% | 0.3522 | 0.5097% | -0.3092 | 10.51 | -19.90 | -2.2425 | -2.4018 | 8.97 | 1.79 | 1.79x | 39.00m |
| SOL A | -5.3893% | -538.93 | 128 | 39.84% | 0.6851 | 7.2035% | -0.1241 | 22.99 | -22.23 | -4.1779 | -5.6009 | 335.20 | 67.04 | 67.03x | 43.59m |
| SOL B | -6.1641% | -616.41 | 147 | 42.18% | 0.6393 | 7.0260% | -0.1229 | 17.62 | -20.10 | -5.2342 | -6.5690 | 380.71 | 76.14 | 76.14x | 43.78m |
| SOL C | -6.7481% | -674.81 | 150 | 38.67% | 0.4301 | 7.1296% | -0.1834 | 8.78 | -12.87 | -9.3803 | -10.8314 | 163.94 | 32.79 | 32.81x | 41.70m |

Buy-and-hold, shown only as raw unleveraged context, returned +22.2504% for BTC,
+25.7721% for ETH, and +166.4222% for SOL. Its maximum drawdowns were 9.0733%,
11.3335%, and 23.8201%, respectively. No strategy variant beat buy-and-hold return
in this strongly rising interval.

## Adaptive-exit diagnostics

Portfolio MFE capture is `sum(net PnL) / sum(MFE)` over trades that had positive
MFE. Losing PnL remains in the numerator; trades with no favorable excursion are
not mathematically applicable. Negative values therefore expose failure to retain
available favorable movement rather than hiding losses.

| Symbol / variant | MFE capture | Profit giveback | Exit efficiency | Position actions | Partial / reduce fills | Stop moves | Risk vetoes |
|---|---:|---:|---:|---|---:|---:|---:|
| BTC A | -20.68% | 1,787.62 | -0.9850 | fixed baseline | 0 | 0 | 0 |
| BTC B | -23.42% | 1,784.19 | -1.0193 | HOLD 267; REDUCE 1; PARTIAL 2 | 3 | 0 | 0 |
| BTC C | -94.20% | 32.28 | -0.8194 | HOLD 5; PARTIAL 1 | 1 | 0 | 0 |
| ETH A | -47.70% | 1,715.62 | -0.4797 | fixed baseline | 0 | 0 | 0 |
| ETH B | -32.42% | 1,708.18 | -0.4094 | HOLD 222; MOVE STOP 2; PARTIAL 2 | 2 | 2 | 0 |
| ETH C | -13.11% | 96.70 | 0.4454 | HOLD 7; REDUCE 1; PARTIAL 3 | 4 | 0 | 0 |
| SOL A | -15.93% | 3,722.41 | -0.5100 | fixed baseline | 0 | 0 | 0 |
| SOL B | -16.92% | 4,089.85 | -0.4153 | HOLD 295; MOVE STOP 4; REDUCE 30; PARTIAL 73; TRAIL 3 | 103 | 7 | 0 |
| SOL C | -22.94% | 2,101.23 | -2.5631 | HOLD 208; MOVE STOP 4; REDUCE 86; PARTIAL 83 | 169 | 4 | 0 |

The first immutable test report used an arithmetic mean of per-trade capture
ratios. Near-zero denominators made that aggregate unstable. The raw report was
preserved under its original SHA-256; `diagnostic_repair.json` records the
opportunity-weighted values above. This repair changed no feature, decision,
fill, PnL, policy, or model and did not replay test candles.

The real model did not emit `EXIT_FULL` on this test. It did protect profit with
partial exits and held profitable positions when its remaining-edge estimate was
positive. Across the real adaptive journals, profitable trades containing HOLD
evaluations numbered 29/23/61 for BTC/ETH/SOL Challenger B and 0/2/58 for
Challenger C. A deterministic point-in-time integration test separately verifies
that `EXIT_FULL` can secure a profitable position at the delayed next open before
its fixed target; this is capability evidence, not a claim that the fitted model
used that action in the untouched run.

## Integrity and manual journal audit

All nine journals were inspected programmatically and representative rows were
reviewed manually. Across 775 completed trades, the audit found:

- no entry before its signal;
- no overlapping position in a single-symbol run;
- no broken equity chain or PnL reconciliation;
- no negative fee or slippage attribution;
- no required margin above available equity;
- no approved leverage above the request or hard cap;
- no LONG stop moved downward and no SHORT stop moved upward;
- model IDs present on adaptive decisions;
- Baseline A free of adaptive actions.

The immutable January 2024 Baseline A fingerprint was rerun separately and
remained unchanged. Future-candle mutation, post-trade diagnostic separation,
hard-stop priority, conservative same-bar ambiguity, risk vetoes, delayed fills,
partial-exit accounting, profitable HOLD, and early pre-TP full exit all have
dedicated tests.

## Known limitations and failures

- All models use only technical OHLCV features and three assets; no BTC cross-
  market feature is yet used for ETH/SOL despite the design allowing one.
- Exit training uses historical Baseline A intermediate states. It does not yet
  use cross-fitted Entry probabilities, which can make stacked training features
  more optimistic than a fully out-of-fold design.
- Exit dataset states use unit-sized gross fills, while inference states include
  execution-price costs and entry fees. This creates small train/serve skew in
  PnL- and R-based features and requires a new feature version to correct.
- `current_entry_probability` v1 records the strongest current directional
  probability rather than the probability matching the open position's side.
  A side-specific, cross-fitted replacement should be versioned rather than
  silently changing the frozen artifact.
- The single final holdout covers only two bullish months. One interval cannot
  establish generalization, and it must not be reused for tuning.
- Entry labels are strongly imbalanced; the frozen Entry policy produced only
  three BTC and five ETH Challenger C trades but 150 SOL trades. That unstable
  selectivity is a failure, not evidence of robust abstention.
- Exit expected-return test MAE worsened to about 0.96%, large relative to the
  short 3-hour horizon.
- The adaptive model did not issue a real untouched-test full exit. Partial exits
  were frequent on SOL and raised turnover without improving returns.
- Baseline signal expiry limits most trades to roughly 45 minutes, constraining
  what adaptive management can learn and express.
- Funding is not modeled; SHORTs are synthetic spot-price simulations without
  borrow, mark price, liquidation, or perpetual-contract mechanics.
- No market impact, queue position, partial order fill, order-book depth, or
  exchange latency beyond whole-bar delay is modeled.
- Drawdown and Sharpe/Sortino use realized equity, not mark-to-market equity.
- OHLC cannot reveal the true intrabar path. Hard stops use the declared
  conservative policy, and adaptive decisions occur only after a candle closes.
- Exit efficiency is retrospective and uses later prices only after simulation;
  it is not a decision feature and is not causal evidence.
- Feature importance is global tree importance, not causal attribution or local
  SHAP explanation.
- Survivorship bias, delistings, news, social, on-chain, derivatives, and regime-
  complete evaluation are not addressed.
- Paper mode logs recommendations and model inputs but remains manual; it does
  not silently execute adaptive actions or any real order.

Historical profitability would not guarantee future profitability. Here, no
variant was profitable even historically.

## Conclusion and next experiment

Adaptive management did not earn promotion. Challenger B helped ETH but hurt BTC
and SOL; Challenger C's lower BTC/ETH losses came from near-total abstention and
did not generalize to SOL. The correct response is not to tune against this now-
known holdout.

The single best Phase 4 task is to build a versioned, point-in-time Binance
perpetual data layer for historical funding and mark prices, then feed those
costs into the existing simulator before adding richer derivatives features.
This removes a known accounting blind spot for both LONG and synthetic SHORT
research and creates trustworthy inputs for later open-interest and liquidation
models.
