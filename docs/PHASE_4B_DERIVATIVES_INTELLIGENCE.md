# Phase 4B — Derivatives Intelligence Foundation

Status: **implemented as research infrastructure; not used by active Entry or
Exit models**.

Phase 4B adds a versioned, point-in-time microstructure and positioning layer
on top of the Phase 4A perpetual accounting foundation. It does not retrain
Phase 3, change Baseline A, promote a challenger, or enable real-money trading.

## Safety boundary

- Public, unauthenticated Binance USD-M market-data sources only.
- No API keys, user-data streams, account endpoints, order endpoints, margin
  borrowing, withdrawals, or exchange execution.
- Phase 3 model artifacts and feature signatures remain unchanged.
- Phase 4A accounting, Risk Engine behavior, and the Protected Constitution
  remain unchanged.
- Every new value is research-only until a separately preregistered,
  out-of-sample experiment passes the data-accumulation and promotion gates.

## Source contracts and retention

| Data | Public source | Honest availability |
|---|---|---|
| Current OI | `GET /fapi/v1/openInterest` | Current snapshot |
| Historical OI | `GET /futures/data/openInterestHist` | Latest one month |
| Taker buy/sell | `GET /futures/data/takerlongshortRatio` | Latest 30 days |
| Global account L/S | `GET /futures/data/globalLongShortAccountRatio` | Latest 30 days |
| Top-trader account/position L/S | Parser/import contract only | Current Binance documentation requires `X-MBX-APIKEY`; unavailable in ALFRED public-only mode |
| Aggregate trades | `GET /fapi/v1/aggTrades`, `{symbol}@aggTrade` | REST latest 48 hours; longer history begins with ALFRED archival |
| Depth snapshot | `GET /fapi/v1/depth` | Current snapshot |
| Diff depth | `wss://fstream.binance.com/public/ws/{symbol}@depth@100ms` | Forward archive only |
| Liquidations | `wss://fstream.binance.com/market/ws/{symbol}@forceOrder` | Forward archive only; latest event per symbol per 1000 ms, not a complete tape |

Official reference catalogs:

- <https://developers.binance.info/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data>
- <https://developers.binance.info/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/ws-streams/public>
- <https://developers.binance.info/docs/derivatives/usds-margined-futures/websocket-market-streams/All-Market-Mini-Tickers-Stream>

Absent history is represented as `UNAVAILABLE` or `SOURCE_LIMITED`, with a
`historical_coverage_reason`. It is never converted to a numeric zero and old
2023 backtests are not retrofitted with data that was not archived.

## Common event and quality contract

`DerivativesEventMetadata` separates four clocks:

- exchange/event time;
- local receive time;
- durable storage time;
- `point_in_time_available_at`, the only clock that authorizes feature use.

Every event carries source, symbol, `PERPETUAL` market type, event type,
optional sequence, dataset identity/version, and one explicit quality state:
`VALID`, `LATE`, `DUPLICATE`, `OUT_OF_ORDER`, `GAP_DETECTED`, `RESYNCED`,
`PARTIAL`, `SOURCE_LIMITED`, or `UNAVAILABLE`.

At decision timestamp `T`, a feature may only use an event when:

```text
event_time <= T
and
point_in_time_available_at <= T
```

Late historical arrival is not retroactively inserted into an earlier
decision. Realized future funding remains accounting outcome data and is not a
feature before its funding timestamp.

## Open interest, taker flow, and positioning

The low-frequency adapter supports 5m, 15m, 30m, 1h, 2h, 4h, 6h, 12h, and 1d
where Binance supports the period. Pagination runs backward because Binance
returns the latest `limit` records in a requested range. A version bump from
`derivatives-intelligence-raw-v1` to `derivatives-intelligence-raw-v2` records
that pagination correction without overwriting the incomplete v1 evidence.

Derived OI fields include current value, change, percent change,
acceleration, and rising/falling/flat state. Taker fields include aggressive
buy/sell volume, ratio, signed delta, normalized imbalance, imbalance change,
and a descriptive flow state. Global/top-account/top-position ratios remain
separate typed families; one is never substituted for another.

Positioning is context, not a direction rule:

```text
high long ratio != automatic SHORT
high short ratio != automatic LONG
```

## Aggregate trades and CVD

Binance field `m` means “buyer is maker.” ALFRED therefore maps:

```text
m = false -> aggressive BUY
m = true  -> aggressive SELL
```

This mapping is centralized and tested. Trade notional is `price × quantity`.
The deterministic aggregator produces buy/sell quantity and notional, signed
delta and imbalance, plus continuous, UTC-session-reset, and rolling CVD for
1m, 5m, 15m, and 1h bars. Empty intervals are not fabricated.

## Observed liquidations

A forced `SELL` closes/reduces LONG exposure; a forced `BUY` closes/reduces
SHORT exposure. Records retain original/fill quantity, order/average price,
status, inferred liquidated side, and observed notional. Rolling totals,
clusters, and a configurable cascade detector are transparent diagnostics.

The public `forceOrder` feed is source-limited. “No event observed” does not
mean “zero venue liquidations.” ALFRED does not create a historical liquidation
map from missing data.

## Local order-book reconstruction

`LocalOrderBook` implements the Binance snapshot-plus-buffer algorithm:

1. buffer diff events;
2. fetch a REST snapshot;
3. discard only updates older than the snapshot;
4. require the first retained update to bridge the snapshot sequence;
5. require `pu`/`U`/`u` continuity thereafter;
6. apply zero quantities as deletions;
7. invalidate and require a fresh snapshot after any gap, out-of-order update,
   crossed book, or disconnect.

It exposes best bid/ask, mid, spread and spread bps, microprice, top 5/10/20
depth and imbalance, 5/10/25/50 bps liquidity bands, bid/ask pressure,
freshness, and quality. These are observed displayed-book facts. They do not
prove intent or identify spoofing.

## Archive architecture

The layers are:

```text
RAW immutable source events
        ↓
NORMALIZED typed records
        ↓
FEATURE rows / snapshots
```

Low-frequency OI/taker/positioning rows and immutable manifests use the
dedicated SQLite database `data/alfred_derivatives_intelligence.sqlite3`.
High-volume aggregate trade/depth/liquidation records use append-only Parquet
parts with Zstandard compression under `data/derivatives_intelligence/raw/`;
SQLite stores their manifests. Derived, query-oriented rows use
`data/alfred_derivatives_features.sqlite3`.

Every layer has a schema version and SHA-256 fingerprint. Reusing a dataset
identity with different content is rejected. Corrupt/missing Parquet parts fail
fingerprint verification. The archive warns when a configurable local size
threshold is reached and never silently deletes data.

The permanent local high-frequency boundary created by this implementation is:

```text
ALFRED_DERIVATIVES_ARCHIVE_START = 2026-09-23T14:57:38.796Z
```

This does not imply that every feed had complete coverage at that instant;
per-feed manifests and health records remain authoritative.

## Manual archival

Show options:

```bash
python -m alfred_trader.derivatives.collectors --help
```

One bounded recent historical run:

```bash
python -m alfred_trader.derivatives.collectors \
  --symbols BTCUSDT ETHUSDT SOLUSDT \
  --period 15m \
  --start 2026-09-22T00:00:00Z \
  --end 2026-09-23T00:00:00Z \
  --streams oi taker global agg depth-snapshot
```

One bounded live run:

```bash
python -m alfred_trader.derivatives.collectors \
  --symbols BTCUSDT ETHUSDT SOLUSDT \
  --streams agg-live liquidation-live depth-live \
  --live-seconds 60 \
  --max-events 5000
```

The original command remains intentionally one-shot and scheduler-friendly for
reproducible Phase 4B verification. Phase 4C now wraps the same bounded public
collectors in an optional restart-safe foreground service with atomic lease,
checkpoint, heartbeat, bounded queue, persistent gap, health, daily-seal, and
readiness state. It does not change Phase 4B raw serialization or results.
WebSocket runs retain bounded retries, exponential backoff, graceful close,
outage/gap records, and explicit reconnect counts. Missed stream events are
never marked as recovered. Repeated identical historical jobs are idempotent.

Configuration:

- `ALFRED_DERIVATIVES_INTELLIGENCE_DB`
- `ALFRED_DERIVATIVES_RAW_ROOT`
- `ALFRED_DERIVATIVES_ARCHIVE_START` for a new archive only
- `--maximum-local-bytes-warning`; warning only, never automatic deletion

## Unified snapshot and feature store

`DerivativesSnapshot` has a fixed `derivatives-features-v1` contract covering
funding, basis, OI/change, taker ratio/delta, CVD/change, three positioning
families, long/short observed liquidations, book imbalance/spread, and bid/ask
liquidity. Missing values remain `None` and have a false availability mask.
Each value retains freshness, stale state, quality, source, true availability
time, and dataset lineage.

The 0–100 coverage score is a transparent data-coverage weight, not a bullish
or bearish score. `SQLiteDerivativesFeatureStore` is append-oriented and
fingerprinted; `as_of(T)` also requires `available_at <= T`.

## Intelligence and future hooks

The initial `DerivativesIntelligence` is explanatory and deterministic. It
reports separate OI, flow, crowding, liquidation, and book components and a
price/OI/CVD state string. It deliberately has no order/execution method and no
opaque combined “magic alpha” score.

Typed optional contexts exist for future:

- Adaptive Exit evidence (OI deterioration, CVD reversal, liquidation state,
  book reversal, spread expansion);
- Risk evidence (liquidity loss, cascade state, extreme OI acceleration);
- Execution evidence (spread and available bid/ask depth).

They do not change present Exit Brain, Risk Engine, or execution defaults.

## Evolution boundary

Evolution record `E-P4B-0001` is `PLANNED` with data status
`DATA_ACCUMULATING`. It compares the current technical-only feature set with a
future `derivatives-features-v1` challenger only after these non-profitability
gates pass:

- at least 90 archived days;
- at least 5,000 rows in every required source;
- at least 95% coverage;
- no more than 1% gaps;
- at least three declared regimes;
- required sources complete;
- point-in-time integrity passing.

No candidate, result, untouched test, promotion, champion, or shadow/live
deployment was created. E-0001 and E-P4A-0001 were not rewritten.

Phase 4C supersedes manual repetition as the recommended accumulation method:

```powershell
.\.venv\Scripts\python.exe -m alfred_trader.derivatives.collectors run --continuous
```

It records process downtime and unrecoverable stream intervals instead of
implying continuity. `derivatives-readiness-v2-source-cadence` evaluates the
frozen cadence-aware gates by component (while persisted v1 reports remain
immutable) and can seal only audited, overlapping, component-derived passing
evidence, but it cannot train or mutate
`E-P4B-0001`. See
[PHASE_4C_ARCHIVE_OPERATIONS.md](PHASE_4C_ARCHIVE_OPERATIONS.md).

## Dashboard

The **Derivatives** workspace shows latest archived OI, taker flow, global L/S,
CVD, observed liquidations, spread, 20-level book imbalance, source badges,
archive start/last event, row counts, gaps, and unavailable runs. It performs no
network fetch and no trading action. Every panel is labeled research-only.

## Known limitations

- The first low-frequency window is 29 days; it is development research, not an
  untouched evaluation.
- The first CVD sample is only five minutes.
- A single depth snapshot cannot measure stable liquidity or spoofing.
- No liquidation was observed in the short verification window; this is
  insufficient coverage, not a zero-liquidity conclusion.
- Top-trader ratios are unavailable under the public-only constraint.
- No historical full order book, complete liquidation tape, open-interest data
  before source retention, or aggTrade data before 48-hour retention was
  fabricated.
- OI contracts/units can differ across instruments; `open_interest_value` is
  kept separately when Binance publishes it.
- No model is trained on these features in Phase 4B.
- Correlation is not causality, and descriptive in-sample association is not
  evidence of trading expectancy.
