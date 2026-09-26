# Phase 4C — Durable Derivatives Archive Operations

Phase 4C turns the Phase 4B bounded public collector into a restart-safe,
observable foreground archive service. Its objective is data reliability, not
profitability. It does not retrain a model, create a challenger, promote a
candidate, or place an order.

The permanent high-frequency archive began at
`2026-09-23T14:57:38.796Z`. Earlier bounded low-frequency history does not move
that start backward and opening the dashboard never creates an earlier start.

## Safety boundary

- Sources are unauthenticated Binance USD-M public REST and market-data
  WebSocket endpoints only.
- No API key, account endpoint, order endpoint, margin action, or real-money
  permission exists.
- Importing `alfred_trader.derivatives` and opening Streamlit do not start a
  collector.
- `E-P4B-0001` remains `PLANNED`, `DATA_ACCUMULATING`, and
  `training_permitted=false` even if a data-readiness report eventually passes.
  A later explicit task must create a new versioned experiment.
- The Protected Constitution is unchanged.

## Exact public sources

All REST calls use `https://fapi.binance.com` and no authentication headers:

- `/futures/data/openInterestHist`
- `/futures/data/takerlongshortRatio`
- `/futures/data/globalLongShortAccountRatio`
- `/fapi/v1/aggTrades`
- `/fapi/v1/depth`
- `/fapi/v1/markPriceKlines`
- `/fapi/v1/indexPriceKlines`
- `/fapi/v1/fundingRate`

Public WebSocket inputs are:

- `wss://fstream.binance.com/market/ws/<symbol>@aggTrade`
- `wss://fstream.binance.com/market/ws/<symbol>@forceOrder`
- `wss://fstream.binance.com/public/ws/<symbol>@depth@100ms`

The global positioning route is public. Top-trader account/position routes are
not collected because their current contract requires an API key.

## Exact Windows commands

Run commands from the repository root in PowerShell. Use the repository virtual
environment so the installed `pyarrow` and `websockets` versions are known.

Show commands:

```powershell
.\.venv\Scripts\python.exe -m alfred_trader.derivatives.collectors --help
```

Run one complete cycle:

```powershell
.\.venv\Scripts\python.exe -m alfred_trader.derivatives.collectors once
```

Run for one hour in the foreground:

```powershell
.\.venv\Scripts\python.exe -m alfred_trader.derivatives.collectors run --duration 3600
```

The command that should remain running to accumulate the 90-day archive is:

```powershell
.\.venv\Scripts\python.exe -m alfred_trader.derivatives.collectors run --continuous
```

It intentionally remains attached to the terminal. Phase 4C does not silently
install a Windows service or background daemon.

Check process state and the last durable checkpoint:

```powershell
.\.venv\Scripts\python.exe -m alfred_trader.derivatives.collectors status
```

Inspect human-readable health:

```powershell
.\.venv\Scripts\python.exe -m alfred_trader.derivatives.health
```

Inspect machine-readable health:

```powershell
.\.venv\Scripts\python.exe -m alfred_trader.derivatives.collectors health --json
```

Request a graceful stop from another terminal:

```powershell
.\.venv\Scripts\python.exe -m alfred_trader.derivatives.collectors stop
```

`Ctrl+C` in the collector terminal is also graceful. The collector stops
ingress, finishes its current small immutable batch, writes a checkpoint and
shutdown heartbeat, closes sockets, and releases its lease. Restart with the
continuous command. A stale lease from an abrupt crash expires and can be
recovered by the next process.

## Operating modes

| Mode | Command | Behavior |
|---|---|---|
| `ONCE` | `collectors once` | One low-frequency/backfill pass plus short concurrent public-stream sessions |
| `BOUNDED` | `collectors run --duration N` | Repeats bounded sessions for at most `N` seconds |
| `CONTINUOUS` | `collectors run --continuous` | Repeats bounded sessions until `Ctrl+C` or a persisted stop request |

The continuous service deliberately wraps the already-tested bounded stream
collector. Each high-volume session is capped by time, queue capacity, and a
500-event default durable batch. The default live chunk is 60 seconds, with a
50,000-event per-chunk ceiling and a 50,000-event bounded queue. Every full
batch is synchronously committed as a separate immutable Parquet part during
the session; the final partial batch is committed before the zero-row coverage
summary and checkpoint. A crash can lose the not-yet-committed current batch;
restart records the downtime as a `LOCAL_PROCESS_DOWN` gap rather than
pretending that it was archived. Consecutive bounded WebSocket sessions are not
treated as continuously connected: any positive handoff interval is persisted
as `DISCONNECTED` runtime, a `BOUNDED_SESSION_HANDOFF` outage, and a typed
`LOCAL_PROCESS_DOWN` gap. Aggregate-trade handoffs remain eligible for exact
REST recovery; liquidation and depth handoffs are terminally unrecoverable.

## Durable state

Mutable operational state is separate from immutable research evidence:

```text
data/alfred_derivatives_intelligence.sqlite3     low-frequency evidence
data/alfred_derivatives.sqlite3                  mark/index/funding evidence
data/derivatives_intelligence/manifest.sqlite3  immutable raw manifests
data/derivatives_intelligence/raw/...            immutable Parquet parts
data/derivatives_intelligence/operations.sqlite3 leases/checkpoints/health
```

`operations.sqlite3` persists:

- collector owner, lease heartbeat, and expiry;
- last successful source timestamps;
- last OI/taker observation, aggregate-trade ID, and book sequence;
- last durable raw partition and shutdown reason;
- append-only heartbeats, runtime intervals, outages, metrics, and local alerts;
- `DataGap` records and recovery state;
- fingerprint audits, daily summaries, daily seals, feature cursors, and
  readiness reports.

On startup, checkpoint reconciliation first requires a passing raw
file/manifest fingerprint audit. It may advance a stale cursor from verified
durable manifests, but never from corrupt, quarantined, or unregistered bytes.

Only one active owner may hold an archive lease. Lease acquisition uses an
atomic SQLite write transaction. Another live owner is rejected; an expired
owner is recorded as stale and its unobserved interval becomes an explicit gap.
Every operations-store and raw-manifest SQLite access uses a scoped connection
that is explicitly closed after the transaction or read completes. Health and
dashboard polling therefore do not rely on garbage collection to release file
handles.

Every normal cycle also checkpoints completed 15m public mark-price and
index-price bars plus realized-funding ranges through the immutable Phase 4A
dataset store. A zero-row funding range means no funding timestamp fell in that
range; it is still fingerprinted evidence and is never exposed as a future
decision-time rate. Routine funding polling uses stable completed UTC
eight-hour boundaries with one-period overlap rather than creating a new empty
dataset on every service cycle. When recovering an elapsed process-down gap,
the bounded historical query extends only through that gap's end (capped at
the current time), so Binance's empty response can prove the post-settlement
tail without fabricating a funding event or revealing a future rate.
Mark/index collection advances only at completed bar boundaries.

## Gap semantics

Every gap includes source, symbol, stream, start/end, reason, recoverability,
attempt state, recovery state, creation time, and resolution time. Reasons are:

```text
NETWORK_OUTAGE
BINANCE_DISCONNECT
SOURCE_RETENTION_LIMIT
ORDERBOOK_SEQUENCE_BREAK
LOCAL_PROCESS_DOWN
STORAGE_FAILURE
BACKPRESSURE_DROP
UNKNOWN
```

Recovery states are `OPEN`, `RECOVERED`, `PARTIALLY_RECOVERED`, and
`UNRECOVERABLE`.

- A recent low-frequency or aggregate-trade gap may be recovered from a public
  REST retention window and is marked recovered only after the durable range
  covers it.
- Reconnecting a WebSocket repairs connectivity, not the missed event tape.
  Aggregate-trade gaps remain partial until REST recovery is proven.
- A positive interval between bounded WebSocket sessions is never hidden as a
  seamless connection. It is stored as disconnected runtime, an outage, and a
  `LOCAL_PROCESS_DOWN` gap with `BOUNDED_SESSION_HANDOFF` evidence.
- Missed liquidation and depth events are normally unrecoverable.
- No OHLC inference, interpolation, synthetic book, synthetic CVD, or synthetic
  liquidation event is permitted.

Gap records are audit history: recovery changes their explicit status and adds
resolution evidence; it does not delete or rewrite the original interval and
reason. Fingerprint audits are likewise append-only observations of an expected
and observed hash. A later audit can record that evidence is valid, corrupt, or
quarantined, but cannot make a prior finding disappear. A numeric aggregate-
trade ID discontinuity alone is diagnostic and is not labeled data loss without
an observed session boundary or other persisted evidence.

If this computer is off, asleep, disconnected, or the foreground command is
not running, high-frequency data is not captured. ALFRED records that fact. It
cannot recreate source-limited liquidation/depth history later.

## Order-book integrity

The local book starts from a public REST snapshot and validates diff sequence
IDs. A disconnect or `pu/U/u` sequence break makes the book invalid. Imbalance,
spread, and depth features remain unavailable until a fresh snapshot produces a
valid resynchronization. Health uses `valid_book_coverage_pct`, the fraction of
total observed runtime with a valid reconstructed book, rather than event
count.

For USD-M, the service first buffers a WebSocket diff, then fetches the REST
snapshot and requires the first retained event to bridge `lastUpdateId` within
its `U/u` range. Subsequent continuity is the venue-defined `pu == previous u`
rule. A quiet event-driven stream receive timeout remains connected runtime;
only a real connection failure creates a disconnect gap.

## Coverage definitions

- OI/taker/public-global-positioning/realized-funding: distinct observed
  interval timestamps or immutable covered ranges divided by their expected
  coverage. Overlapping archive runs are unioned. Global positioning and
  realized funding are first-class health inputs, not informational fields
  omitted from readiness.
- Aggregate trades: connected runtime plus first/last archived trade IDs.
  Numeric ID discontinuities are diagnostics, not automatically proof of a
  local gap.
- Liquidations: connected runtime, not event count. Zero liquidation events in
  a continuously connected window is valid evidence that no event was
  observed; it is not missing data.
- Order book: valid reconstructed-book runtime divided by total book runtime.

Health is reported per symbol/source/stream as `HEALTHY`, `DEGRADED`, `STALE`,
`FAILED`, `SOURCE_LIMITED`, or `UNAVAILABLE`. Archive age is derived from real
covered evidence/runtime, not from opening the UI or constructing a store.
Heartbeat state is also persisted per configured symbol/stream. Aggregate REST
and WebSocket health fail closed when any configured probe is missing or
unhealthy; a fresh peer stream cannot mask a stale one. Storage health requires
a non-empty raw manifest database with a passing SQLite integrity/schema check.
Freshness is source-cadence aware: realized funding uses one standard
eight-hour settlement interval plus the ordinary 30-minute watchdog grace.
The watchdog reads the latest persisted realized event/checkpoint only; it does
not use a predicted or future rate.

## Readiness policy

`derivatives-readiness-v2-source-cadence` is frozen independently of trading
returns. It supersedes, but never rewrites, persisted v1 reports. The
default requires:

- at least 90 calendar days for BTCUSDT, ETHUSDT, and SOLUSDT;
- at least 5,000 rows for dense OI/taker/positioning/trade/book sources and 250
  realized-funding events; liquidation message count may be zero when connected
  runtime is proven;
- at least 95% low-frequency and connected-stream coverage;
- at least 95% valid order-book coverage;
- no unresolved severe gap and at most 1% gap duration;
- consistent schema, a persisted passing audit for every overlapping raw
  manifest, point-in-time integrity, and explicit component-level feature
  availability;
- at least three labels from the persisted, versioned point-in-time regime
  evidence catalog.

Regime catalog v1 uses non-overlapping completed candle windows. With its
declared defaults it classifies each 96-bar window as `TREND_UP` at a return of
at least +2%, `TREND_DOWN` at -2% or below, and `RANGE` otherwise. The entry is
available only at the final candle close and binds the source dataset
fingerprint, interval, formula text, and catalog version. It is readiness
evidence, not a trading feature or profitability claim.

Results are granular: low frequency, trade flow, order book, and liquidation
stream can pass or fail independently. The low-frequency component contains
OI, taker flow, public global positioning, and realized funding and uses the
minimum available constituent coverage; unavailable constituents remain
explicit in the stream-status evidence. A legacy aggregate feature cursor does
not prove low-frequency, trade-flow, order-book, and liquidation feature
families independently. Liquidation readiness uses connection
coverage and can pass with zero events. There is no blended “readiness score”
and no profitability threshold.

When all gates eventually pass, a versioned
`DerivativesResearchDatasetSeal` v2 binds the common proven interval (youngest
start/latest common end), only required overlapping raw manifests and their
audits, validated component feature fingerprints, regime-evidence fingerprints,
coverage, and in-slice gaps. Creating that evidence
manifest still does not train a model.

## Immutable storage and crash recovery

New Phase 4C parts use:

```text
raw/<stream>/<symbol>/<requested-start-UTC-day>/<dataset-id>-phase4c-public-raw-v1.parquet
```

Phase 4B paths and `derivatives-raw-event-v1` serialization remain unchanged.
The directory names the request start day; a part may contain events after the
next UTC midnight. Exact range metadata belongs to the manifest, and exact
half-open daily health selects event/manifest overlap rather than assuming the
directory is a strict physical partition. Writes use a temporary file followed
by an atomic rename and manifest insert. At startup an explicit audit checks
registered files and fingerprints. Temp, orphan, or corrupt files are moved
under `quarantine/`; they are never silently deleted or substituted. Valid
immutable history is never rewritten. Repairs require a new version/manifest.
Quarantine is append-only and its tree is excluded from subsequent raw-partition
scans, so an already quarantined file is not repeatedly moved into nested
quarantine directories.

Recovery and restarted sessions can create physically overlapping immutable
parts. A persistent derived event index keys records by source identity and
deterministically supplies one canonical occurrence to health calculations and
feature generation. It does not delete or rewrite either part. If one source
identity has semantically different payloads, index construction fails closed
and persists integrity evidence instead of choosing a convenient value. The
index is rebuildable from fingerprint-verified manifests.

A connected `forceOrder` window can legitimately contain zero events. Such a
manifest receives a persisted PASS only when it is `SOURCE_LIMITED`, has an
explicit liquidation-stream coverage reason, has no Parquet path, and its
fingerprint exactly equals the canonical empty-event fingerprint. This permits
zero-event connected-runtime evidence without making an empty or unaudited
archive pass readiness.

Completed days can receive a compact daily summary and fingerprint seal. A
`derivatives-daily-summary-v4` summary uses the exact half-open UTC window
`[day 00:00, next day 00:00)`: events and runtime outside that window are
excluded, cross-boundary events/gaps are included and clipped to the day, and
present-time freshness cannot make a completed historical day stale. It stores
canonical unique counts for raw streams plus per-stream row counts and coverage
for OI, taker flow, global positioning, realized funding, aggregate trades,
observed liquidations, and valid order-book runtime, plus every overlapping
dataset fingerprint. Its
identity includes the summary-policy version. Immutable v2 and v3 summaries
coexist with v4 for the same symbol/day and cannot be overwritten. Full
fingerprint audits are explicit because reading every 90-day Parquet part on
every dashboard refresh would be unsafe and slow. The dashboard reads indexed
operational summaries instead.

## Feature generation

`IncrementalDerivativesFeaturePipeline` checkpoints processed raw-manifest
identities, the last derived timestamp, feature version, and current
feature-dataset fingerprint. Progress advances only after derived rows are
durable. Incremental and clean-store rebuilds consume canonical source-identity
events in deterministic manifest order and must reproduce the same fingerprint.
`derivatives-features-v1` is immutable; formula changes require a declared v2.

## Storage and alerts

The service checks disk free bytes/percentage, archive bytes, SQLite integrity,
manifest presence, queue utilization, drops, retry count, receive latency, and
write latency. It records local alerts for stopped/unhealthy sources, queue
pressure, dropped events, disk warnings, unresolved gaps, and fingerprint
failure. It never auto-deletes research data. Alerts appear in logs, the
Derivatives workspace, and Evolution Lab.

## Optional Windows Task Scheduler

Task Scheduler may later launch the exact continuous command at user logon and
restart it after failure. Phase 4C does not create that task. If configured
manually, set:

- Program: the absolute `.venv\Scripts\python.exe` path;
- Arguments: `-m alfred_trader.derivatives.collectors run --continuous`;
- Start in: the repository root;
- “Do not start a new instance” for concurrent starts;
- a normal user account with write access to the archive directory.

Do not store exchange credentials in the task—none are needed. A future Linux
VPS/cloud VM can run the same foreground command under its own process manager;
deployment infrastructure is intentionally outside Phase 4C.

## Known limitations

- The archive is only as continuous as the machine and network running it.
- Binance public retention and stream semantics constrain recovery.
- `forceOrder` is a source-limited event stream, not a guaranteed complete
  historical liquidation tape.
- Aggregate-trade ID gaps are not declared data loss without boundary evidence.
- Durable Parquet batches are written synchronously from the stream callback;
  there is no dedicated writer worker or message broker. The socket library can
  buffer during a write, but sustained disk latency reduces ingestion headroom.
- Operational receive latency is local-clock dependent; source event timestamps
  are never rewritten.
- Policy-versioned daily summaries describe one exact UTC day's archive
  quality, not market quality or strategy performance.
- Raw directories are requested-start-day buckets, not strict UTC-day
  partitions. A part can cross midnight; exact daily health uses event/manifest
  overlap. Strict physical splitting requires a future `write_partitioned`
  contract.
- Physical duplicates in existing overlapping immutable parts remain on disk.
  The canonical source-identity index prevents double-counting in
  health/features, but intentionally does not rewrite research evidence.
- Automatic diagnostics/research/training/promotion/trading remain disabled.
- No external notification, cloud service, deletion policy, or OS service is
  installed.
