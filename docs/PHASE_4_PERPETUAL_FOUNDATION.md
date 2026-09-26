# Phase 4A — Perpetual Realism Foundation

## Status and scope

Phase 4A adds a versioned, point-in-time foundation for Binance USD-M linear
perpetual research. It does not change the frozen Phase 3 models, promote a
candidate, start autonomous Evolution work, or enable exchange execution.

The new `Baseline A-Perp` keeps Baseline A's fixed entry, stop, and TP1/TP2/TP3
logic. Only the market-data source and accounting model change. This separation
allows a descriptive spot/synthetic-versus-perpetual comparison without
retuning the strategy after seeing a result.

## Public data sources

All network requests are anonymous, read-only requests to
`https://fapi.binance.com`. No API key, account route, order route, margin
borrowing, withdrawal route, or live-position route exists in this package.

| Internal dataset | Binance public endpoint | Purpose |
|---|---|---|
| perpetual trade candles | `GET /fapi/v1/klines` | signals and simulated execution |
| mark-price candles | `GET /fapi/v1/markPriceKlines` | mark-to-market equity and liquidation checks |
| index-price candles | `GET /fapi/v1/indexPriceKlines` | point-in-time basis research |
| realized funding history | `GET /fapi/v1/fundingRate` | timestamped funding cash-flow accounting |

The first supported symbols are `BTCUSDT`, `ETHUSDT`, and `SOLUSDT`; supported
intervals are `5m`, `15m`, `1h`, and `4h`. Spot and perpetual candles use
different typed contracts and storage. A perpetual run never silently falls
back to spot candles or substitutes the trade price for a missing mark price.

The downloader paginates chronologically, honors retryable rate-limit/server
responses with bounded backoff, normalizes timestamps to UTC, and rejects
malformed responses. Validation covers chronological order, duplicates, gaps,
symbol/timeframe/market mismatches, invalid OHLC, negative volume, malformed or
implausible funding rates, and funding timestamp inversions. Missing serious
data remains an explicit error; the system never fabricates a bar or funding
event.

## Immutable local datasets

Derivatives research uses its own SQLite database, separate from the spot
history cache and paper journal. The default is
`data/alfred_derivatives.sqlite3`; set `ALFRED_DERIVATIVES_DB` to change it.

Each complete dataset records:

- dataset ID and schema version;
- source, symbol, explicit `PERPETUAL` market type, and timeframe;
- requested start/end and retrieval timestamp;
- row count;
- a stable SHA-256 fingerprint over ordered typed records.

Rows and metadata are immutable for an ID/version pair. Saving an identical
dataset is idempotent; reusing an ID/version with different metadata or rows is
an error. Exact-range requests reuse the cache and do not redownload identical
history. Candle, mark, index, funding, published-estimate, and basis dataset
kinds remain distinguishable.

## Point-in-time boundary

Actual realized future funding is accounting outcome data, never a
decision-time feature. A realized funding record becomes usable only when the
simulation clock reaches its `funding_time`. A separately typed
`PublishedFundingEstimate` may be used by a future feature version only when
its `published_at <= T`; a later realized rate cannot be relabeled as an
earlier prediction.

Basis is calculated only from perpetual and index observations with the same
known timestamp:

```text
basis = perpetual_price - index_price
basis_pct = basis / index_price
```

Future basis and future mark/index candles are excluded from historical
decisions. Phase 3 feature signatures and artifacts remain unchanged. The new
derivatives feature hook is a separate versioned contract for a later Phase 4B
experiment; Phase 4A does not retrain Entry or Exit models.

## Linear USDT perpetual accounting

Quantity is explicit and direction-aware:

```text
quantity = position_notional / entry_execution_price
```

Fill-to-fill gross trading PnL excludes fees and funding:

```text
LONG  gross PnL = quantity * (exit_execution_price - entry_execution_price)
SHORT gross PnL = quantity * (entry_execution_price - exit_execution_price)
```

Entry and exit fees remain separate. Spread and slippage are embedded in the
simulated execution prices and are also retained as diagnostic attribution;
they are not subtracted a second time.

Funding is a signed wallet cash flow calculated at every supplied funding
event from the remaining quantity and the event mark price:

```text
funding_cash_flow = -direction_sign * quantity * mark_price * funding_rate

direction_sign = +1 for LONG
direction_sign = -1 for SHORT
```

Therefore positive funding is paid by a LONG and received by a SHORT; negative
funding reverses those roles. Multiple events accumulate. The journal reports
funding paid, funding received, net funding, and:

```text
net PnL = gross trading PnL - fees + net funding - liquidation fee
```

## Mark-to-market equity

Execution price and mark price remain separate concepts. Perpetual trade
candles drive fills and trading PnL. Mark-price candles drive unrealized PnL,
equity, maintenance margin, and liquidation monitoring.

At each bar:

```text
equity = wallet_balance + unrealized_pnl_at_mark
available_balance = equity - margin_used
margin_utilization = margin_used / equity
```

The preferred futures drawdown is calculated from this mark-to-market equity
curve. The legacy realized-only fields remain available for historical
comparability and are labeled separately.

## Isolated margin and Risk Engine

Phase 4A supports `ISOLATED` margin only. Position notional is still determined
by the Risk Engine's allowed dollar loss divided by stop distance. Leverage
does not redefine the account-loss budget. The permitted leverage set remains
`1x`, `2x`, `3x`, `5x`, `7x`, and `10x`, with the existing hard 10x cap.

Initial margin is modeled as:

```text
initial_margin = position_notional / approved_leverage
```

The account rejects an entry when initial margin plus the entry fee exceeds
available capital. The Risk Engine also validates leverage, maintenance-margin
buffer, and that the intended stop is safely before estimated liquidation.
Neither a model nor an adaptive position action can override this veto.

## Maintenance margin and liquidation: approximations

Historical Binance risk-tier ladders are not reconstructed point in time in
Phase 4A. The replaceable default model is explicitly labeled
`APPROXIMATED`, version `maintenance-margin-approx-v1`, and uses a flat
maintenance-margin rate of `0.5%` of mark notional.

With quantity `q`, entry `E`, isolated collateral `M`, and flat maintenance
rate `r`, the estimated liquidation mark is:

```text
LONG  liquidation = (qE - M) / (q * (1 - r))
SHORT liquidation = (qE + M) / (q * (1 + r))
```

The intended stop must satisfy both ordering and the configured stop-to-
liquidation buffer. Defaults are a minimum buffer of `1%` of entry price and a
conservative liquidation fee of `0.5%` of liquidation notional. These are
simulation assumptions, not claims about exact current or historical Binance
behavior.

If the supplied mark OHLC crosses the estimated liquidation level, the journal
records `LIQUIDATION`, its fee, loss, and metrics. If the same OHLC bar could
contain both a normal favorable exit and liquidation, liquidation is processed
first. This avoids choosing an unknowable profitable intrabar path.

## Deterministic event order

At each candle-open timestamp, a position carried from the previous bar is
processed in this order:

1. apply the current mark-price open;
2. settle a realized funding event at that timestamp;
3. enforce mark-open liquidation and trade-open hard-stop gaps;
4. fill an already approved delayed Exit Brain action;
5. enforce time/signal expiry;
6. fill an already approved delayed entry;
7. process intrabar liquidation, hard stop, and fixed target events;
8. at the fully closed bar, update point-in-time position state and, when
   configured, run the Exit Brain behind the Risk Engine;
9. only when flat, evaluate a new entry and queue it for a future open;
10. record mark-to-market account/equity state at the mark close.

A carried position exiting at a funding timestamp receives that funding event;
a new position filled after settlement at the same timestamp does not. This is
the simulator's explicit deterministic convention. Bar data cannot reproduce
the venue's tick-level event path.

## Adaptive Exit compatibility

`PositionState` can carry mark price, mark-to-market PnL, funding paid/received,
initial and maintenance margin, estimated liquidation, liquidation distance,
stop buffer, and margin utilization. Existing Phase 3 features ignore those
new optional fields, so old model signatures and artifacts do not change.

`Challenger B-Perp` reuses frozen Baseline A entries plus the existing adaptive
Exit Brain. Stop movement still must reduce or preserve risk and also pass the
liquidation-safety check. Phase 4A does not create a perpetual Challenger C or
retrain the Entry/Exit models on derivatives inputs.

## Streamlit and reporting

Historical Backtest has explicit `SPOT` and `PERPETUAL` modes. Perpetual mode
shows funding paid/received/net, liquidation count, mark-to-market drawdown,
margin utilization, liquidation buffers, perpetual journal fields, and the
exact immutable dataset versions/fingerprints used. Dataset or mark/funding
failure is shown as an error; there is no hidden spot fallback.

The perpetual journal adds market type, quantity, entry/exit mark, initial
margin, maintenance estimate, estimated liquidation, funding attribution,
liquidation fee, and margin/buffer diagnostics while preserving the spot
journal fields.

## Exact behavior versus simulation assumptions

| Item | Status |
|---|---|
| Binance public perpetual, mark, index, and funding payloads | source data, validated and fingerprinted |
| Linear LONG/SHORT fill-to-fill PnL | exact formula for the declared contract model |
| Realized funding sign and timestamped wallet cash flow | modeled directly from supplied event rate, quantity, and mark |
| Entry/exit fills, fees, spread, slippage, bar delay | configurable simulation |
| Historical maintenance tier | **APPROXIMATED**, flat 0.5% default |
| Liquidation price and liquidation fee | **APPROXIMATED**, not a venue quote |
| Same-bar event path | unknowable from OHLC; conservative ordering |
| Isolated margin | implemented foundation |
| Cross margin, ADL, insurance-fund behavior | not modeled |

## Known limitations and exclusions

- Historical venue risk tiers, tier changes, and exact liquidation-engine
  mechanics are unavailable to this simulator and are not claimed as exact.
- Mark-price candles are not tick-level liquidation paths.
- Order-book depth, market impact, partial venue fills, queue position, ADL,
  insurance-fund behavior, and cross-margin capital sharing are not modeled.
- Published/predicted funding history is represented by a contract but is not
  reconstructed from realized funding.
- Basis uses aligned perpetual/index bars; it is research data, not a trading
  signal in this phase.
- The Phase 3 ML bundle is not retrained with funding, basis, margin, or
  liquidation inputs.
- Real-money orders, API keys, live futures positions, borrowing, and
  withdrawals remain absent.
- Phase 4B derivatives intelligence—open interest, liquidation streams, taker
  flow, CVD, order-book imbalance, and derivatives ML—is explicitly out of
  scope.

Correct accounting and point-in-time integrity take priority over profitable
historical results. Historical performance, including any improvement from
perpetual accounting, does not guarantee future profitability.
