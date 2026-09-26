# Phase 4B Results — Recent Derivatives Data Research

Status: **completed descriptive infrastructure check; no model promotion and no
trading conclusion**.

The machine-readable evidence is
`artifacts/phase4b/recent-2026-08-25_2026-09-23/phase4b_results.json`.

- Artifact SHA-256:
  `7546b76c2c3c8ddcc3e8c4e77610c5c3aa91ab9ff08cd2c6302ec2fc4c86bdb0`
- Content fingerprint:
  `b830bf8d668e9971a6a57237d55d0530023ddf61721fe9f658cea207a6ddf628`
- Derived feature-store fingerprint:
  `15b418e52a9c2381f926206e7c4430c85860a78ac90fecdd995313164c857876`
- Feature version: `derivatives-features-v1`
- Feature rows: 8,352 (2,784 per symbol)
- Permanent local high-frequency archive start:
  `2026-09-23T14:57:38.796Z`

## Preregistered periods

Before reading results, the low-frequency interval was fixed as:

```text
2026-08-25T00:00:00Z inclusive
2026-09-23T00:00:00Z exclusive
15m
BTCUSDT / ETHUSDT / SOLUSDT
```

This is a **recent source-limited descriptive research period**, not untouched
test data. The aggregate-trade/CVD interval was fixed as:

```text
2026-09-23T14:50:00Z inclusive
2026-09-23T14:55:00Z exclusive
```

No strategy or intelligence threshold was tuned after viewing the results.

## Public data used

- `/futures/data/openInterestHist`
- `/futures/data/takerlongshortRatio`
- `/futures/data/globalLongShortAccountRatio`
- `/fapi/v1/aggTrades`
- `/fapi/v1/depth`
- `/fapi/v1/klines`
- `/fapi/v1/indexPriceKlines`
- `/fapi/v1/fundingRate`
- `wss://fstream.binance.com/public/ws/{symbol}@depth@100ms`
- `wss://fstream.binance.com/market/ws/{symbol}@forceOrder`

No authenticated route or API key was used.

## Coverage

| Symbol | OI | Taker | Global L/S | Perpetual/index candles | Funding | Agg trades | Live depth diffs |
|---|---:|---:|---:|---:|---:|---:|---:|
| BTCUSDT | 2,784 / 100% | 2,778 / 99.784% | 2,784 / 100% | 2,784 each | 87 | 14,757 | 39 |
| ETHUSDT | 2,784 / 100% | 2,778 / 99.784% | 2,784 / 100% | 2,784 each | 87 | 13,882 | 40 |
| SOLUSDT | 2,784 / 100% | 2,778 / 99.784% | 2,784 / 100% | 2,784 each | 87 | 2,285 | 40 |

The taker series has six missing expected bars per symbol (five detected
interior gaps plus the shorter end boundary), a 0.2155% row shortfall. Nothing
was forward-filled. OI, positioning, candle, index, and funding inputs were
complete for their declared ranges.

The first attempted depth connection used the wrong source family for diff
depth and was preserved as an unavailable manifest. After checking the current
Binance public-stream catalog, diff depth was collected from `/public/ws`.
Those successful runs are separate immutable datasets. This correction was not
hidden or rewritten.

The short `forceOrder` verification windows produced no observed BTC, ETH, or
SOL event. The result is stored as `SOURCE_LIMITED` with an explicit unavailable
reason. It is not reported as zero venue liquidations and is not sufficient for
liquidation analysis.

## Descriptive findings

All correlations below are ordinary Pearson correlations on the declared
sample. They are descriptive, non-causal, and not a strategy test.

| Symbol | 15m price vs OI change | Same-bar price vs taker imbalance | Funding vs latest OI change | Mean global L/S |
|---|---:|---:|---:|---:|
| BTCUSDT | +0.0126 | +0.5228 | -0.0208 | 1.2009 |
| ETHUSDT | -0.0023 | +0.5329 | -0.0353 | 2.5429 |
| SOLUSDT | +0.0090 | +0.5467 | +0.0633 | 1.9684 |

In this 29-day window, concurrent 15-minute price/OI-change relationships were
near zero for all three symbols. Same-bar price return and taker imbalance had a
moderate positive association, which is unsurprising for contemporaneous
trade-flow data and must not be interpreted as predictive performance.

Mean taker imbalance was mildly seller-heavy:

- BTC: -1.289%; 1,312 buy-dominant and 1,466 sell-dominant bars.
- ETH: -0.752%; 1,328 buy-dominant and 1,450 sell-dominant bars.
- SOL: -1.607%; 1,273 buy-dominant and 1,505 sell-dominant bars.

Realized funding versus the latest 15-minute OI change was also near zero. BTC
had 86 positive and one negative funding event; ETH 78 positive and nine
negative; SOL 56 positive and 31 negative. These realized rates were never
exposed before their funding timestamps.

Global account positioning was persistently above 1 for ETH and SOL during the
sample, while BTC crossed both sides of 1. This is recorded as crowding context,
not a contrarian trade instruction. Top-trader account and position ratios were
not collected because current Binance documentation requires `X-MBX-APIKEY` and
ALFRED is public-only.

## Five-minute aggregate-flow sample

| Symbol | Agg trades | Buy notional | Sell notional | Ending CVD notional | 1m return/delta correlation |
|---|---:|---:|---:|---:|---:|
| BTCUSDT | 14,757 | 108,933,691 | 79,039,861 | +29,893,831 | +0.5999 |
| ETHUSDT | 13,882 | 72,146,213 | 41,947,272 | +30,198,942 | +0.5712 |
| SOLUSDT | 2,285 | 13,660,865 | 8,120,962 | +5,539,902 | +0.6070 |

This five-minute sample was buy-aggressor heavy for all symbols. Five one-minute
bars are far too few for a stable inference. The calculation proves parser,
side semantics, CVD aggregation, fingerprinting, and replay behavior—not edge.

## Depth snapshot check

| Symbol | Spread (bps) | 20-level OBI | Bid depth | Ask depth |
|---|---:|---:|---:|---:|
| BTCUSDT | 0.0118 | +0.1023 | 11.905 | 9.695 |
| ETHUSDT | 0.0374 | +0.4966 | 232.178 | 78.106 |
| SOLUSDT | 0.8676 | -0.0498 | 26,415.58 | 29,186.05 |

These are isolated source snapshots. They cannot establish persistent
liquidity, execution capacity, hidden order intent, or spoofing. Live diff
archives prove forward collection and sequence parsing, but this report does
not merge separated snapshot/diff windows into invented historical books.

## Basis

Mean trade-price versus index basis was slightly negative in the period:

| Symbol | Mean | Minimum | Maximum |
|---|---:|---:|---:|
| BTCUSDT | -0.0428% | -0.1743% | +0.0680% |
| ETHUSDT | -0.0453% | -0.1944% | +0.0682% |
| SOLUSDT | -0.0489% | -0.3116% | +0.0802% |

No causal or trading conclusion is drawn from one period.

## Dataset identities

Low-frequency dataset version: `derivatives-intelligence-raw-v2`.
The v2 suffix records corrected backward pagination; incomplete v1 evidence was
not overwritten.

| Symbol/source | Dataset ID | SHA-256 |
|---|---|---|
| BTC OI | `phase4b-8ba45b45a1fea36456bacb7c` | `f0c6df26baa8a2dfa019d630b1d51544dd989c41612dc1de339f6b0c19df0b22` |
| BTC taker | `phase4b-c031e75a06cce98ffacc4dd5` | `4f7296ad479f8cf2b77c3c0c5bcf0dedab213e8ac4967143169217fa9a7cc73a` |
| BTC global L/S | `phase4b-2fae5b150125306ddd728d76` | `47ca02fd6c72daa404091534b418a31a09efed4c5f203fe5a9c59946df62d2d2` |
| ETH OI | `phase4b-b57c8887d33802cb6820327e` | `9da709983cf55ed74a6b33972d78461da3a5c7b68491cf50fd9298f4b3cdba72` |
| ETH taker | `phase4b-28f79276d398e28de7571d28` | `42695e3101f10bd0fbc1cfed1884d89b4b64da4790176d2c3f22db1b4214ec7e` |
| ETH global L/S | `phase4b-cff09a2643204f059ce695e5` | `b308446c10468eb466059f9366a4d7afed5659b2f9286dfd227815c0ab7d7532` |
| SOL OI | `phase4b-87fc6559cfbae9566db46797` | `2e48f090345df42b391d1f78b3ab5dcb85d083f40239e0ba8f4906f0986cf37a` |
| SOL taker | `phase4b-91c9a88cc72ccc862cddc36d` | `4f28720b3679e3eabb5c87ec6c136aeecf67b67df149f225101a068c730ea75c` |
| SOL global L/S | `phase4b-d92a95ca9c1fed2b2c20dbbd` | `d166e063c2432efbaa94777ba2060b78ddad704e943d36d429df41201eda3c09` |

Raw aggregate-trade version: `phase4b-public-raw-v1`.

| Symbol | Dataset ID | SHA-256 |
|---|---|---|
| BTC | `phase4b-84583fd9e0a5993899754333` | `511a3d18cd8d4b419571ac086000b00167a60e35e4589271587692ebbb42d9f6` |
| ETH | `phase4b-30ab57ca3fed45ca46fe7473` | `0c7120d4aab1e2a90791ce11fffd726328af9e2b93fee802a8170264724b6f36` |
| SOL | `phase4b-29bd006617c9344fb9481ec6` | `f5d40509456b7647f0ab8284e531b227e56c9b3ed623c21427f8a0c76a04fba8` |

The machine-readable artifact includes every candle, index, funding, depth,
feature-store, and archive-health identity/fingerprint omitted here for
readability.

## Evolution records

Real artifact evidence was registered as:

- experiment `E-P4B-0001`, status `PLANNED`;
- retention observation `P4B-O-0001`;
- archive-boundary observation `P4B-O-0002`;
- feature version `derivatives-features-v1`;
- data status `DATA_ACCUMULATING`.

No candidate, result, untouched test, promotion decision, champion, or active
model change was created. Data gates require 90 days, 5,000 rows per required
source, at least 95% coverage, at most 1% gaps, three regimes, complete required
sources, and passing point-in-time checks. Current data cannot pass those gates,
principally because the forward archive is new and liquidation coverage is
insufficient.

## Integrity

- Phase 3 results and model artifacts were not edited.
- Phase 4A result evidence was not edited.
- Protected Constitution values were not changed.
- No live trading, credentials, authenticated endpoints, model training, or
  automatic Evolution action was introduced.
- Missing source data remained missing.
- Findings were recorded before any future derivatives-model experiment.

## What could not be tested

- predictive/out-of-sample contribution to Entry or Exit models;
- historical full-book behavior;
- liquidation clusters/cascades on real observed events;
- stable CVD behavior beyond five minutes;
- top-trader ratios under the public-only rule;
- regime robustness across 90+ days;
- market impact, RPI/hidden liquidity, cross-venue flow, OI contract
  normalization across non-USDT instruments, or causal relationships.

## Single next recommended task

Run the bounded collector continuously until the 90-day Evolution data gates
can be assessed, with special attention to verified gap-free diff-depth and
source-limited liquidation coverage. Only then preregister a technical-only
versus technical-plus-derivatives walk-forward experiment; do not begin Phase 5
or retrain the current models now.

