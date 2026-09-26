# Phase 2 Baseline Backtest

This is the first untuned production-logic baseline recorded after completing the Phase 2 engine. The strategy thresholds were not changed after seeing these results.

## Run definition

- Source: Binance public spot candles
- Symbol: `BTCUSDT`
- Timeframe: `15m`
- Interval: `[2024-01-01 00:00 UTC, 2024-02-01 00:00 UTC)`
- Validated candles: 2,976
- Starting equity: 10,000.00 USDT
- Requested risk per trade: 0.50%
- Execution latency: one bar; decision at close, earliest fill at next open
- Fee assumption: taker, 5 bps per fill
- Round-trip spread assumption: 2 bps
- Slippage assumption: 1 bp per fill
- Funding: `funding_costs_not_modeled`
- Intrabar ambiguity: adverse stop first

These are generic simulation assumptions, not a statement of current Binance fees.

## Actual strategy result

| Metric | Result |
|---|---:|
| Ending equity | 9,384.999978 USDT |
| Net PnL | -615.000022 USDT |
| Total return | -6.150000% |
| Trades | 133 |
| Winning / losing | 44 / 89 |
| Win rate | 33.082707% |
| Average win | 20.931611 USDT |
| Average loss | -17.258325 USDT |
| Expectancy | -4.624060 USDT/trade |
| Profit factor | 0.599607 |
| Maximum realized-equity drawdown | 7.006820% |
| Average R multiple | -0.146143 R |
| Best / worst trade | 81.402675 / -61.689868 USDT |
| Gross PnL before fees | 21.315228 USDT |
| Fees | 636.315250 USDT |
| Estimated spread attribution | 127.263055 USDT |
| Estimated slippage attribution | 127.263055 USDT |
| Exposure time | 12.970430% |
| Sharpe / Sortino | -7.351426 / -10.389710 |

Spread and slippage are already embedded in execution-price gross PnL; their attribution values are not subtracted from gross PnL a second time. Net PnL equals gross PnL less fees because funding is explicitly unmodeled.

Exit reasons were 119 signal-expiry exits, 11 stops, and 3 completed TP3 sequences. The direction mix was 82 LONG and 51 SHORT.

## Buy-and-hold context

| Metric | Result |
|---|---:|
| Raw buy-and-hold return | +0.216532% |
| Raw buy-and-hold maximum drawdown | 20.312296% |

The benchmark is unleveraged and excludes costs.

## Optional same-period assets

The unchanged engine and assumptions were also run over the same 2,976-candle interval for ETH and SOL. No thresholds were adjusted between assets.

| Asset | Strategy return | Net PnL | Trades | Win rate | Profit factor | Max drawdown | Buy-and-hold return |
|---|---:|---:|---:|---:|---:|---:|---:|
| ETHUSDT | -6.086566% | -608.656636 USDT | 130 | 31.538462% | 0.551134 | 7.110583% | -0.590845% |
| SOLUSDT | -5.458918% | -545.891809 USDT | 151 | 38.410596% | 0.735208 | 7.012046% | -5.275498% |

ETH incurred 660.080225 USDT in fees and 132.016051 USDT in estimated slippage. SOL incurred 430.825782 USDT in fees and 86.165158 USDT in estimated slippage. Both runs reported `funding_costs_not_modeled` and reconciled exactly to their trade journals.

## Sanity inspection

- Entry timestamps were never earlier than signal timestamps.
- No position overlaps or margin violations were found.
- Fees, spread attribution, and slippage attribution were all non-negative.
- Ending equity reconciled to starting equity plus every journaled net PnL: 9,384.999978 USDT.
- The last completed trade ended on 2024-01-07. Its loss pushed realized drawdown just beyond the Risk Engine's 7% kill threshold, after which new exposure was rejected for the remainder of the interval.
- The first recorded signal was at `2024-01-01 07:29:59.999 UTC`; its next-open fill was at `07:30:00 UTC`, confirming the intended point-in-time ordering.

## Interpretation

This baseline lost money. That is a useful result: under the stated cost and time-exit assumptions, the current transparent rule set traded frequently, had a low win rate, and its small pre-fee gross profit was overwhelmed by fees. No thresholds were adjusted to make the outcome look better.

Historical performance does not guarantee future profitability. This run also omits historical funding, market impact, partial fills, liquidation, exchange outages, and mark-to-market drawdown, as disclosed by the integrity report.

## Phase 3 freeze verification

Baseline A is now permanently identified as
`baseline-a-v1-fixed-entry-fixed-sl-tp123`. After adding Phase 3, the January
2024 runs were repeated with the same cached candles and assumptions. Their
fingerprints remained unchanged:

| Asset | Net PnL | Trades | Profit factor |
|---|---:|---:|---:|
| BTCUSDT | -615.000022 USDT | 133 | 0.599607 |
| ETHUSDT | -608.656636 USDT | 130 | 0.551134 |
| SOLUSDT | -545.891809 USDT | 151 | 0.735208 |

The Phase 3 challengers run in a separate adaptive engine and do not alter this
code path. January 2024 remains known development evidence, never an untouched
ML test. See `PHASE_3_RESULTS.md` for the preregistered November–December 2023
comparison.
