# Changelog

This file records user-visible and research-infrastructure changes. Historical
results and immutable experiment artifacts are not rewritten when a release is
cut.

Current repository release: `v0.4c`

Next planned release: `v0.4d`

## [v0.4d] - Unreleased

- Reserved for reviewed changes accepted after the Phase 4C foundation.
- No experiment, model, strategy, or Evolution candidate is implied to be
  promoted by this placeholder.

## [v0.4c] - 2026-09-25

### Phase 4C — durable derivatives archive operations

- Added restart-safe public Binance derivatives collection with leases,
  checkpoints, heartbeats, watchdogs, typed gaps, reconnect accounting, bounded
  queues, immutable raw archives, fingerprint audits, and operational health.
- Added point-in-time incremental feature rebuilds, component-specific progress,
  daily evidence, readiness gates, regime-evidence contracts, and non-mutating
  Evolution observations. Autonomous training, promotion, deployment, and
  real-money trading remain disabled.
- Added SPOT/PERPETUAL archive and readiness visibility to the Streamlit
  workspaces and documented foreground operation and limitations.

### Phase 4B — derivatives intelligence foundation

- Added public open-interest, taker-flow, global positioning, aggregate-trade,
  liquidation-observation, and order-book data contracts with explicit
  retention and availability semantics.
- Added replayable CVD/order-book foundations, point-in-time feature lineage,
  immutable Parquet archives, and data-readiness gates without retraining the
  frozen Phase 3 models.

### Phase 4A — perpetual realism

- Added versioned Binance USD-M perpetual candles, mark/index prices, realized
  funding, basis, isolated-margin accounting, mark-to-market equity, and
  explicitly approximated maintenance-margin/liquidation foundations.
- Funding became an actual signed cash flow; execution price and mark price
  remain distinct. Public read-only data is used and no exchange execution was
  introduced.

### Phase 3 — supervised Entry and Adaptive Exit brains

- Added chronological supervised datasets, triple-barrier and
  remaining-opportunity labels, probability calibration, abstention, registry
  metadata, and leakage-controlled evaluation.
- Added typed `PositionState`/`PositionDecision`, adaptive partial exits,
  monotonic stop management, Baseline A / Challenger B / Challenger C
  attribution, and paper-mode decision logging.
- Frozen Phase 3 results remain research evidence; no model earned automatic
  promotion.

### Phase 2 — event-driven backtesting

- Added cached historical candles, chronological simulation, realistic fees,
  spread/slippage/latency assumptions, conservative intrabar ambiguity,
  risk-sized positions, journals, metrics, benchmark comparison, and
  walk-forward infrastructure.
- Frozen Baseline A preserves the fixed entry plus fixed SL/TP behavior.

### Phase 1 — paper decision system

- Added typed Binance public market data, technical features, LONG/SHORT/WAIT
  decisions, an independent Risk Engine, SQLite paper trading, and DEMO plus
  read-only LIVE DATA dashboard paths.

### Phase 0 — safe MVP foundation

- Established the package, typed domain boundaries, deterministic demo path,
  Streamlit shell, configuration hygiene, tests, and the permanent prohibition
  on implicit real-money execution.
