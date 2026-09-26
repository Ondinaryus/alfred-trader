# Phase 4A Perpetual Foundation Results

## Result in one sentence

The versioned Binance USD-M perpetual pipeline and futures accounting completed
the December 2023 known-research evaluation without leakage, journal
reconciliation failures, or liquidations. All three Baseline A-Perp runs lost
money. Funding was small relative to fees and total losses in this one interval;
BTC improved slightly versus the same-period spot/synthetic baseline, while ETH
and SOL were worse. No model or strategy is promoted.

This is infrastructure evidence, not an untouched test and not a profitability
claim. No threshold was changed after observing the results.

## Frozen known-research definition

- Evaluation label: `KNOWN_RESEARCH_PERIOD`
- Half-open interval: `[2023-12-01 00:00 UTC, 2024-01-01 00:00 UTC)`
- Symbols: `BTCUSDT`, `ETHUSDT`, `SOLUSDT`
- Timeframe: `15m`
- Starting equity: 10,000 USDT per run
- Requested account risk: 0.50% per trade, subject to the unchanged Risk Engine
- Allowed leverage set: 1x, 2x, 3x, 5x, 7x, 10x
- Execution delay: one whole bar
- Taker fee assumption: 5 bps per fill
- Spread assumption: 2 bps
- Directional slippage assumption: 1 bp per fill
- Margin mode: isolated
- Maintenance margin: flat 0.50% `APPROXIMATED` model
- Minimum stop-to-liquidation buffer: 1.00% of entry
- Liquidation fee assumption: 0.50%, conservative approximation
- Strategy: frozen Baseline A entry + fixed SL/TP1/TP2/TP3

December 2023 was already visible in Phase 3 work, so it cannot be called
untouched. The initially preferred November-December interval was rejected
before strategy evaluation because Binance mark-price history had a missing
15-minute bar at `2023-11-10 03:45 UTC`. No replacement bar was fabricated.
The complete December interval was selected and then kept unchanged.

## Public data and fingerprints

Each symbol contained 2,976 perpetual trade candles, 2,976 mark-price candles,
2,976 index-price candles, and 93 realized funding events. The cache persists
each exact range as an immutable, versioned dataset with a SHA-256 fingerprint.

| Symbol | Dataset | SHA-256 fingerprint |
|---|---|---|
| BTCUSDT | Perpetual candles | `b0dc6278f833f87e6b7c2108cc75d6ec171b6f6fe0f38c9116e6c0a98ef31092` |
| BTCUSDT | Mark-price candles | `2c8b5970b6c5142d1e8a2a8b9b518d43933857d3039954dd0aa7416387afac9f` |
| BTCUSDT | Index-price candles | `7bed266572fbb29d82eabf6dd654260f242ddb26afab35d836c0bba9bd15fcd7` |
| BTCUSDT | Funding events | `a6d09d9882a4523d5639f518299de15948dd5787c4d2c94dd8b36f830de5a3d1` |
| ETHUSDT | Perpetual candles | `2bc3714fb2d7c2d471e0a9e44c786c07915d880f56dece1ebae25309d4cce843` |
| ETHUSDT | Mark-price candles | `856a28b89ec6bfa824cbf6e9b0bfb667b280a48a735f224179ad91c1081f7c82` |
| ETHUSDT | Index-price candles | `c56b67772512d6535c7660c83e1fa69c8fb4e0a6734c8e5db478024c64640d50` |
| ETHUSDT | Funding events | `0c5f7d805c8d2c98dcbd8241ef6c412dd9e221f263828be22c86026b2f41eda8` |
| SOLUSDT | Perpetual candles | `44265f1ef52dbe5de4c2abb39d269e20276d7f202fbac71176c74025c3468aa0` |
| SOLUSDT | Mark-price candles | `87cb4666c3686bfd1410f3eebda64b69810ae39796d7205f7bbcd573abe785e9` |
| SOLUSDT | Index-price candles | `6e9a36acd8ade1f1369b225f91aa0c3459ca258c44a415fd1044bb6c2b173a22` |
| SOLUSDT | Funding events | `1aa1ebe513be77bcacde2aa1e9e4b2a580c0a1ff3558a89a3d9293519662fc78` |

The result artifact is
`artifacts/phase4/known-research-2023-12/phase4_results.json`, SHA-256
`f00ecaffc2201cc7d14f293e730f45dbacd821020ae6ebf07150f8d6bd392bb9`.
Full dataset IDs, spot fingerprints, cost assumptions, audits, metrics, and CSV
journals are stored beside it.

## Baseline A-Perp results

| Symbol | Return | Net PnL | Trades | Win rate | Profit factor | MTM max DD | Avg R | Fees | Slippage | Net funding | Liquidations |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| BTCUSDT | -6.7897% | -678.97 | 82 | 18.29% | 0.2637 | 7.0163% | -0.2415 | 399.35 | 79.87 | -1.19 | 0 |
| ETHUSDT | -7.2684% | -726.84 | 183 | 37.70% | 0.5890 | 7.2684% | -0.1105 | 869.12 | 173.82 | -4.03 | 0 |
| SOLUSDT | -7.1790% | -717.90 | 231 | 41.99% | 0.7092 | 7.1790% | -0.0853 | 666.55 | 133.31 | +3.60 | 0 |

All results are losses. Maximum margin utilization was 20.89% for BTC, 20.94%
for ETH, and 19.51% for SOL. The minimum observed normalized
stop-to-liquidation buffers were 13.22%, 12.65%, and 12.64%, respectively. No
setup or model bypassed the Risk Engine.

### Funding attribution

| Symbol | Funding paid | Funding received | Net funding |
|---|---:|---:|---:|
| BTCUSDT | 3.34 | 2.15 | -1.19 |
| ETHUSDT | 7.50 | 3.47 | -4.03 |
| SOLUSDT | 3.08 | 6.68 | +3.60 |

Positive funding makes LONG pay and SHORT receive; negative funding reverses
the direction. Each funding event used the remaining quantity and the event's
historical mark price. Funding changed wallet balance, equity, journal net PnL,
and estimated isolated liquidation distance. It was never exposed as a future
decision-time feature.

## Same-period descriptive spot comparison

The comparison uses the same dates, costs, starting equity, Risk Engine, and
frozen strategy logic. The sources are not identical: one side uses Binance
spot candles and the other uses Binance USD-M perpetual candles plus futures
accounting. Differences therefore cannot be attributed to funding alone.

| Symbol | Spot/synthetic return | Perpetual return | Spot PnL | Perpetual PnL | Spot trades | Perpetual trades |
|---|---:|---:|---:|---:|---:|---:|
| BTCUSDT | -6.9483% | -6.7897% | -694.83 | -678.97 | 78 | 82 |
| ETHUSDT | -7.0813% | -7.2684% | -708.13 | -726.84 | 116 | 183 |
| SOLUSDT | -7.1416% | -7.1790% | -714.16 | -717.90 | 146 | 231 |

The large ETH and SOL trade-count differences show why this is a complete
market-source/accounting comparison rather than a funding-only counterfactual.

## Mark, basis, event ordering, and audit

- Trade candles determine simulated execution prices.
- Mark-price candles determine mark-to-market equity and liquidation checks.
- Trade price is never silently substituted for missing mark history.
- Basis is a post-run point-in-time research diagnostic:
  `(perpetual close - index close) / index close`.
- Mean basis was +0.0534% for BTC, +0.0567% for ETH, and +0.0700% for SOL.
- A carried position receives mark and realized funding at a funding boundary
  before risk exits and before a new entry can fill at that boundary.
- Binance funding timestamps within one second of the UTC boundary are mapped
  deterministically to that boundary for event ordering while their original
  source timestamp is preserved. No rate or event is invented.

The six spot/perpetual CSV journals were inspected programmatically. Across 496
completed perpetual trades the audit found no entry before its signal, no
overlapping position, no required margin above equity, no invalid timestamp,
no PnL/funding/fee reconciliation error, and no missing perpetual journal field.
Representative BTC rows were manually inspected: signal-close, next-open fill,
execution price, mark price, margin, liquidation estimate, funding attribution,
and exit fields were internally plausible and distinct where expected.

## Exact versus approximated behavior

Modeled from public historical records:

- USD-M perpetual trade OHLCV;
- mark-price OHLC;
- index-price OHLC;
- realized funding rates and funding-event mark price;
- linear USDT contract quantity and LONG/SHORT PnL;
- explicit funding wallet cash flows;
- fees, spread, slippage, isolated initial-margin reservation;
- mark-to-market unrealized PnL, equity, drawdown, and margin utilization.

Approximated rather than claimed as exact Binance behavior:

- a flat 0.50% maintenance-margin rate instead of point-in-time risk tiers;
- estimated liquidation price from isolated collateral and the flat rate;
- a 0.50% liquidation charge;
- candle-level liquidation ordering without tick paths;
- whole-bar execution delay, generic fees/spread/slippage, and no market impact.

## Evolution Memory

The placeholder `E-0001` remains unchanged and `PLANNED`. Its original narrow
manifest was not mutated. This completed known-research evidence is registered
separately as `E-P4A-0001`, with an exact frozen manifest, dataset and result
fingerprints, factual observations, and an inactive candidate. No untouched
test was opened, no promotion decision was made, and no champion was installed.
The experiment remains in `VALIDATING`; result `R-P4A-0001` has status
`PHASE4A_KNOWN_RESEARCH_COMPLETE`. The frozen manifest fingerprint is
`fecebd8cfd1096be0b6ebeea4e6521b3bfa3a06189a67d2f8087398c53ae116c`.
Running `python scratch/register_phase4_evidence.py` again is idempotent for
this exact evidence and refuses conflicting reuse of the identifiers.

## Known limitations

- Historical Binance maintenance-margin tier changes are not reproduced.
- Liquidation, insurance-fund, ADL, bankruptcy-price, and forced-order details
  are not exact exchange mechanics.
- Mark/trade OHLC cannot establish the true intrabar path.
- Funding interval validation supports explicit schedules and one-second
  settlement offsets, but does not fabricate a missing event.
- Order-book depth, queue position, partial exchange fills, market impact,
  outages, and sub-bar latency are not modeled.
- Isolated margin only; cross-margin capital sharing is not implemented.
- The basis diagnostic uses aligned candle closes, not tick-level premium data.
- Phase 3 models were not retrained and do not consume derivatives features.
- Perpetual paper execution is not yet persisted as a separate paper ledger.
- One already-known bullish month across three surviving symbols is not enough
  to establish generalization or causation.

Historical performance does not guarantee future profitability.

## Single best Phase 4B task

Add a versioned, point-in-time **open-interest history** layer and evaluate its
incremental information out of sample before adding flow, order-book, or
liquidation-stream complexity. Open interest is the best single next task
because it adds positioning context while remaining auditable at candle
resolution.
