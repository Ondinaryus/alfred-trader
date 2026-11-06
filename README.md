# ALFRED Trader — Phase 5 News, Event & Macro Intelligence

ALFRED Trader is an understandable, risk-first crypto research application. It
retains the transparent `LONG` / `SHORT` / `WAIT` rules as frozen Baseline A and
adds separately trained, calibrated supervised Entry and Position/Exit Brains.
The same typed position-management logic can run in chronological backtests and
paper recommendations beneath the deterministic Risk Engine. A separate,
manual Evolution Engine now preserves research evidence, plans bounded
experiments, evaluates candidates against frozen gates, and records
promotion/rejection/rollback history without changing the active trading path.
Phase 4A adds versioned public Binance USD-M perpetual candles, mark/index
history, realized funding cash flows, and isolated-margin accounting without
retraining or promoting the Phase 3 models. Phase 4B adds public open interest,
taker flow, aggregate trades/CVD, observed liquidations, positioning, local
order-book reconstruction, immutable raw archives, and a point-in-time
derivatives feature store. These inputs remain research-only and are not used
by the active Phase 3 models. Phase 4C adds a restart-safe, observable foreground
service that can accumulate those public datasets continuously, record every
known gap, checkpoint derived-feature progress, and evaluate frozen 90-day data
readiness gates without training or promotion.

It does **not** place real orders and has no authenticated trading connector.

[Immutable legacy evidence policy](docs/IMMUTABLE_LEGACY_EVIDENCE.md) implements
the founder-approved classification of two exact pinned historical templates in
this local review candidate only. It permits neither deployment, execution,
prototype publication nor credential exemptions. Main is not updated here.

[GIT-004B final preparation and CI](docs/GIT_004B_FINAL_MAIN_PREPARATION.md)
records the required authentic Window 2 input and fail-closed complete-test gate.
The private fixture is not in Git and must never enter normal hosted CI.
[GIT-005 CI completion](docs/CI_COMPLETION_GIT005.md) defines a frozen public/private
test partition and a GitHub-authenticated exact-commit full gate. Public success
alone is not full CI success; confidential Window 2 evidence stays local.
[GIT-006 release artifact binding](docs/RELEASE_ARTIFACT_GIT006.md) makes the release
consumer verify the same-run JSON bytes and authenticated full-gate outputs before
release creation; it grants no tag, release or runtime authorization.

[GIT-004E local closeout and secure CI/PR review plan](docs/GIT_004E_LOCAL_REVIEW_PLAN.md)
separates locally verified commits from unrun GitHub CI. Runtime remains
NOT_GRANTED; no publication, merge or deployment is performed.

Evolution v2's manual COMPLETE-outcome ingestion and readiness-gated descriptive
research are documented in
[EVOLUTION_V2_INGESTION.md](docs/EVOLUTION_V2_INGESTION.md). It adds no automatic
training, promotion or Phase 10 runner integration.

The [Step 4A training-safety validator](docs/EVOLUTION_V2_TRAINING_SAFETY.md)
checks immutable proofs only; READY_FOR_AUTHORIZATION is not training approval.

[Main source integration scope](docs/MAIN_SOURCE_INTEGRATION_V1.md) lists the
selected repairs, offline research contracts and deferred developments. Training
authorization/execution implementations and frozen prototypes are not included.
V2 stays inactive; runtime is NOT_GRANTED and ADIM252 is paused.

[Prospective spot evidence infrastructure](docs/SPOT_EVIDENCE.md) captures supplied
raw bytes into a separate external store with finality, clocks, gaps and immutable
seals. It includes no network collector and creates no Entry dataset.

[Observed Entry label v2 contracts](docs/OBSERVED_ENTRY_LABEL_V2.md) define pure
post-decision reference-price targets over 180 minutes. V1 remains unchanged and
nominal-close simulation only; v2 is not connected to training or dataset building.

[Locally sampled Entry v3 contracts](docs/SAMPLED_ENTRY_LABEL_V3.md) freeze a
30-second midpoint sampling policy with 360 required slots and explicit local
provenance. They include no collector and make no complete-market-path or fill claim.

## Setup

Python 3.11 or newer is required.

```bash
python -m venv .venv
```

Activate the environment:

```powershell
# Windows PowerShell
.venv\Scripts\Activate.ps1
```

```bash
# macOS/Linux
source .venv/bin/activate
```

Install dependencies:

```bash
python -m pip install -r requirements.txt
```

No exchange account, API key, or `.env` file is required.

## Run the application

```bash
streamlit run app.py
```

The sidebar has four workspaces:

- **Market & Paper** retains Phase 1 demo/live analysis and the local paper
  journal. When a trained Phase 3 bundle is available, every open paper position
  receives a logged, explained Exit Brain recommendation; no order is automated.
- **Historical Backtest** selects `SPOT` or `PERPETUAL`. Spot retains frozen
  Baseline A, Challenger B, and Challenger C. Perpetual mode runs explicit
  Baseline A-Perp or Challenger B-Perp with funding, mark-to-market equity,
  isolated margin, liquidation diagnostics, integrity disclosures, and CSV
  journals. It never falls back to spot data.
- **Derivatives** reads only locally archived public USD-M evidence. It shows
  OI, taker flow, global positioning, CVD, observed liquidation availability,
  spread/book imbalance, source badges, gaps, collector lease/heartbeat,
  per-stream archive health, and granular 90-day readiness. It is labeled
  `RESEARCH ONLY` and cannot start a collector, authorize, or place a trade.
- **Evolution Lab** explains permanent observations, hypotheses, experiments,
  component references/challengers, gate decisions, rejected research, and
  drift records. It is a controlled research view: it does not promote a model,
  run an autonomous loop, or place an order.
- **News & Macro** shows point-in-time public announcements, macro records,
  provenance, fingerprints, and source health. It is research-only and cannot
  affect Entry, Exit, Risk, or trading.

## Download historical data and run a backtest

The easiest path is the **Historical Backtest** workspace:

1. Choose a symbol, timeframe, and completed UTC date interval.
2. Set starting equity, risk, execution delay, and explicit cost assumptions.
3. Select **Run Backtest**.
4. Inspect the integrity section before interpreting performance.

The first spot run downloads Binance public spot candles. Later runs reuse
`data/alfred_historical.sqlite3`; set `ALFRED_HISTORY_DB` to change it.
Perpetual runs download public USD-M perpetual trade, mark, index, and realized
funding history into the separate immutable dataset store
`data/alfred_derivatives.sqlite3`; set `ALFRED_DERIVATIVES_DB` to change it.
Both are separate from the paper-trading database.

Programmatic usage:

```python
from datetime import datetime, timezone

from alfred_trader.backtest import BacktestConfig, BacktestEngine
from alfred_trader.historical import HistoricalDataService

start = datetime(2024, 1, 1, tzinfo=timezone.utc)
end = datetime(2024, 2, 1, tzinfo=timezone.utc)  # exclusive
candles = HistoricalDataService("data/alfred_historical.sqlite3").get_candles(
    "BTCUSDT", "15m", start, end
)
result = BacktestEngine(
    BacktestConfig(symbol="BTCUSDT", timeframe="15m", start=start, end=end)
).run(candles)
print(result.metrics)
```

Perpetual usage requires every explicit data stream; missing mark or funding
history is an error rather than a hidden spot/trade-price substitution:

```python
from alfred_trader.backtest import BacktestConfig
from alfred_trader.backtest.perpetual import PerpetualBacktestEngine
from alfred_trader.derivatives.historical import DerivativesHistoricalDataService

bundle = DerivativesHistoricalDataService(
    "data/alfred_derivatives.sqlite3"
).get_bundle("BTCUSDT", "15m", start, end)
config = BacktestConfig(
    symbol="BTCUSDT",
    timeframe="15m",
    start=start,
    end=end,
    market_type="PERPETUAL",
)
result = PerpetualBacktestEngine(config).run(
    bundle.perpetual_candles,
    mark_price_candles=bundle.mark_price_candles,
    funding_rates=bundle.funding_rates,
)
```

Supported historical intervals are `5m`, `15m`, `1h`, and `4h`. The downloader paginates, retries temporary failures and rate limits, stores UTC timestamps, rejects duplicate or missing candles, and never fills gaps with fabricated data.

SQLite is deliberate for this MVP: it is dependency-light and keeps raw
history separate from the mutable paper journal. Spot supports incremental
range caching. Derivatives requests persist complete immutable dataset versions
with typed market metadata and SHA-256 content fingerprints, so experiments can
identify their exact candle, mark, index, and funding inputs.

## Operate the Phase 4D derivatives archive

The collector uses public Binance USD-M market-data endpoints only. It is a
supervised foreground service: importing ALFRED or opening Streamlit never
starts it. From the repository root:

```powershell
python -m alfred_trader.derivatives.service_runner run
```

Useful operational commands are:

```powershell
# Process, source health, and public-only environment checks
python -m alfred_trader.derivatives.service_runner status
python -m alfred_trader.derivatives.service_runner health
python -m alfred_trader.derivatives.service_runner self-test

# Identity-validated cooperative stop; never kills by PID
python -m alfred_trader.derivatives.service_runner stop
```

The original Phase 4C collector commands remain available for bounded legacy
jobs. Repository-relative Windows wrappers and the manual Task Scheduler
runbook are documented in
[`docs/PHASE_4D_ALWAYS_ON_OPERATIONS.md`](docs/PHASE_4D_ALWAYS_ON_OPERATIONS.md).

`Ctrl+C` is also graceful. A single-owner SQLite lease prevents concurrent
writers; checkpoints, heartbeats, runtime intervals, reconnects, local alerts,
and explicit recoverable/unrecoverable `DataGap` records survive restart. A
stale lease is recoverable, but missed depth/liquidation events are never
fabricated. The uncovered interval between consecutive bounded WebSocket
sessions is persisted as disconnected runtime, an outage, and an explicit
`LOCAL_PROCESS_DOWN` gap; aggregate-trade handoffs may be REST-recoverable,
while depth and liquidation handoffs remain unrecoverable. Bounded legacy flags
remain available for reproducible Phase 4B jobs; see `--help`.

The operational defaults are a 60-second live chunk, 50,000 events maximum per
chunk, a 50,000-event bounded queue, and 500-event durable batches. Full batches
are synchronously committed as immutable Parquet parts while the session is
open, and the final partial batch is committed before the session summary and
checkpoint. A committed part is durable; the process can still lose only the
current not-yet-committed batch on abrupt termination. This is a foreground MVP
writer, not an exchange-grade asynchronous ingestion bus.

Low-frequency records live in
`data/alfred_derivatives_intelligence.sqlite3`. Aggregate trades, depth and
observed liquidation messages use immutable compressed Parquet parts under
`data/derivatives_intelligence/raw/<stream>/<symbol>/<requested-start-UTC-day>/`.
That directory is a requested-start-day bucket, not a promise that every event
inside the part belongs to that UTC day: a single immutable part may cross
midnight. Exact event and coverage ranges live in the manifest, together with
schema version, limitations, and SHA-256. Operational state is separate at
`data/derivatives_intelligence/operations.sqlite3`. Derived rows remain in
`data/alfred_derivatives_features.sqlite3`. Completed 15m mark/index references
and realized-funding ranges reuse the separate immutable Phase 4A store at
`data/alfred_derivatives.sqlite3`; use `--derivatives-db` or
`ALFRED_DERIVATIVES_DB` to change it.

Overlapping immutable parts are retained as physical evidence. A persistent,
derived source-identity event index chooses one canonical occurrence for health
and feature generation; duplicate identities with different semantic payloads
fail closed as integrity conflicts rather than being silently selected. The
index is rebuildable from fingerprinted raw evidence. Startup checkpoint
reconciliation advances only from raw files/manifests that passed the
fingerprint audit, so a stale checkpoint cannot treat corrupt or unregistered
bytes as durable progress.

Daily seals and feature cursors are append-only. Policy-versioned
`derivatives-daily-summary-v4` records calculate canonical unique counts for raw
streams, plus per-stream row counts, coverage, overlapping gap duration, and
dataset fingerprints from exactly the requested half-open UTC day using
event/manifest overlap—not the requested-start directory name. Immutable v2 and
v3 summaries remain alongside v4; no recalculation overwrites prior policy
evidence. Operations and raw-manifest SQLite connections are explicitly closed
after each scoped read/write. Files moved under the append-only `quarantine/`
tree are excluded from later raw-file audits, preventing repeated nested
quarantine without deleting evidence.

Readiness is not a blended score. Frozen `derivatives-readiness-v2-source-cadence`
reports supersede v1 without rewriting persisted v1 evidence and report
low-frequency, trade-flow, order-book, and liquidation-stream gates separately.
The low-frequency gate includes OI, taker flow, public global positioning, and
realized-funding coverage; it uses the minimum available constituent coverage,
while unavailable constituents remain explicit health states. Defaults remain
90 days, 5,000 rows for dense sources, 250 realized-funding events (consistent
with roughly three events/day), zero required liquidation messages when the
listener itself is proven connected, 95% coverage, at most 1% gap duration,
no unresolved severe gaps, three persisted/versioned regimes, valid fingerprints,
point-in-time integrity, and explicit component-level feature availability.
Every overlapping raw manifest needs its own persisted passing audit; an empty,
new, or unaudited part fails closed. One aggregate feature cursor cannot satisfy
all feature families. Passing creates no model and grants no training permission.

Binance public retention is finite: historical OI is latest one month,
taker/global positioning latest 30 days, and aggregate trades latest 48 hours.
`forceOrder` has no public historical reconstruction and is not a complete
liquidation tape. Current top-trader ratio routes require `X-MBX-APIKEY`, so
they remain explicitly unavailable under ALFRED's public-only rule. The full
runbook is in
[`docs/PHASE_4C_ARCHIVE_OPERATIONS.md`](docs/PHASE_4C_ARCHIVE_OPERATIONS.md).

## Train and evaluate Phase 3

The exact split, feature/label versions, model parameters, and policy thresholds
are preregistered in `docs/PHASE_3_EXPERIMENT_PLAN.md`. Development and untouched
testing are intentionally separate commands:

```bash
python -m alfred_trader.ml.experiments develop
```

This downloads only the train/calibration/validation interval, builds the
point-in-time Entry and intermediate-position Exit datasets, trains XGBoost
baselines, fits chronological Platt calibrators, and saves append-only artifacts.
It prints a bundle ID. Only after the bundle is frozen, run the final holdout once:

```bash
python -m alfred_trader.ml.experiments test --bundle-id <bundle-id>
```

Set `ALFRED_PHASE3_ARTIFACTS` and `ALFRED_PHASE3_BUNDLE` to load a non-default
artifact in Streamlit. Paper inference inputs and probabilities are appended to
`data/alfred_inference_audit.jsonl` by default; use `ALFRED_INFERENCE_AUDIT` to
change that path.

The completed, unpromoted experiment and exact losing results are documented in
`docs/PHASE_3_RESULTS.md`.

## Evolution Engine

`alfred_trader/evolution/` is deliberately separate from the market models in
`alfred_trader/ml/`. It manages observations, research memory, hypotheses,
experiments, candidate artifacts, component-specific champion/challenger state,
frozen promotion gates, drift, rollback, counterfactual research, manual cycles,
and audit history. It does not produce ordinary `LONG`, `SHORT`, or `WAIT`
decisions.

Evolution records use a dedicated SQLite database, `data/evolution.db` by
default, separate from both paper trades and historical candles. The seed data
retains the unfavorable Phase 3 evidence, including the fact that all nine
untouched A/B/C runs lost money and no challenger earned promotion. Existing
Phase 3 models are registered as historical research baselines, not declared
champions because they are newer.

Promotion is fail-closed: the experiment must reach `VALIDATING`, bind its
frozen untouched test to an already registered matching candidate, persist an
exact successful untouched result, and record a latest eligible gate decision
bound to that result and manifest fingerprint.

The original safe demonstration included:

- planned experiment E-0001, which represents the hypothesis that point-in-time
  perpetual funding and mark-price accounting may improve simulation realism;
- a separate `DEMONSTRATION_ONLY` synthetic candidate used to exercise frozen
  gates, persistence, the deterministic rejection path, and audit history.

E-0001 is not silently rewritten or treated as promoted. Phase 4A evidence is
recorded only after a real versioned evaluation and remains research evidence;
it does not claim profitability, modify Phase 3, or trigger promotion.
The completed December 2023 known-research record is `E-P4A-0001` in
`VALIDATING`, with no untouched test, promotion decision, or champion. Its exact
inputs, losing results, and limitations are in
[`docs/PHASE_4_RESULTS.md`](docs/PHASE_4_RESULTS.md).

Phase 4B real data is registered separately as `E-P4B-0001`, still `PLANNED`
with `DATA_ACCUMULATING`. It has no candidate, untouched test, result,
promotion, or champion. Phase 4C may append a factual readiness observation
only when explicitly invoked and bound to a persisted report; it cannot mutate
that experiment, train, open a test, create a candidate, or promote anything.
General lifecycle APIs also fail closed while its manifest says
`training_permitted=false`. See the
[architecture](docs/PHASE_4B_DERIVATIVES_INTELLIGENCE.md) and honest
[recent-data results](docs/PHASE_4B_RESULTS.md).

The Protected Constitution prevents experiment configuration from weakening
account-risk and leverage limits, loss/kill-switch controls, liquidation safety,
Risk Engine vetoes, hard stops, credential/withdrawal/live-trading controls,
point-in-time integrity, validation, or auditing. Evolution may later recommend
a protected change, but cannot apply it; such a change always requires explicit
human authorization.

All automation settings default to off: diagnostics, research, hypothesis and
candidate generation, training, shadow deployment, promotion, code changes, and
live-trading changes. Cycles are manually triggered. No external research
provider is fabricated; an unconfigured adapter reports
`research_provider_not_configured`. External text is evidence data, never an
instruction source.

The complete lifecycle, change levels, data boundary, budget, rollback, audit,
and staged-autonomy rules are in
[`docs/EVOLUTION_ENGINE.md`](docs/EVOLUTION_ENGINE.md).

## Point-in-time and execution rules

At candle `T`, the strategy receives at most the last 200 candles ending at `T`. It cannot see later candles. A decision made at a candle close can fill only at a later candle open; the default delay is one bar.

Baseline A processes each bar using its frozen Phase 2 rules. Adaptive variants
use the following hard order:

1. Fill already-approved delayed actions at the current open.
2. Apply gap risk, hard stops, and kill-switch rules.
3. Update `PositionState` with the fully closed current candle.
4. Run the Exit Brain on point-in-time features and apply the Risk Engine veto.
5. Queue any non-HOLD management action for a future open.
6. Only then evaluate and queue a new entry when no position remains.

The Risk Engine is rerun against the delayed next-open price so a gap cannot silently change the intended dollar-loss budget. Required margin plus the entry fee must fit within current equity. Drawdown from completed trades feeds into all later risk decisions.

Baseline A keeps fixed TP1/TP2/TP3 behavior unchanged. In adaptive variants,
those targets are reference features rather than mandatory exits. The Position
Brain may HOLD, take/reduce a fraction, tighten or trail a stop, exit fully, or
request an emergency exit. Stops and kill switches always preempt the model, and
the Risk Engine rejects any stop widening. If one OHLC candle makes ordering
unknowable, the simulator keeps the conservative adverse-first policy.

## Trading costs

Default generic assumptions are:

- maker fee: 2 basis points per fill
- taker fee: 5 basis points per fill
- round-trip bid/ask spread: 2 basis points
- directional slippage: 1 basis point per fill

These defaults are configurable and are **not** a claim about current Binance
fees. Buys execute above the theoretical midpoint; sells execute below it.
Gross PnL uses those adverse execution prices, so spread and slippage are
already reflected in performance and are not subtracted twice. Fees are
separate, and perpetual net PnL additionally reconciles signed funding and any
liquidation fee.

Spot results continue to report `funding_costs_not_modeled`. Perpetual results
apply every supplied realized funding event as a signed wallet cash flow based
on remaining quantity, event mark price, and funding rate. Positive funding is
paid by LONG and received by SHORT; negative funding reverses those roles.
Funding paid, received, and net funding remain separate from trading fees.

## Metrics and benchmark

Results include net PnL, return, trade count, win rate, average win/loss,
expectancy, profit factor, maximum drawdown, average R,
best/worst trade, fees, estimated slippage, exposure, Sharpe, Sortino, turnover,
duration, MFE capture, profit giveback, post-trade exit efficiency, action counts,
partial exits, stop moves, and Risk Engine vetoes. Perpetual results additionally
report funding paid/received/net, liquidation count/loss, maximum margin
utilization, liquidation buffers, and mark-to-market maximum drawdown.

Sharpe and Sortino use equally spaced equity-bar returns, zero risk-free/minimum-
acceptable return, sample dispersion, and a 365-day crypto annualization factor.
They are hidden when there are fewer than 30 bar observations, fewer than five
completed trades, zero variance, or no valid downside sample. Spot retains its
legacy realized-equity curve; perpetual mode uses wallet balance plus
mark-price unrealized PnL.

The benchmark is raw, unleveraged buy-and-hold from the first to last candle close, without trading costs. It is context—not evidence that either approach will win in another period.

The first fixed, untuned BTC baseline is recorded in `docs/BASELINE_BACKTEST.md`. It is intentionally retained even though it lost money.

## Chronological evaluation and registry

`alfred_trader.backtest.walk_forward` creates chronological rolling or anchored
windows. Phase 3 dataset splits additionally purge label windows at boundaries
and embargo each evaluation series. Calibration never sees the final test, data
is never randomly shuffled, and model metadata/artifacts cannot silently
overwrite an existing ID.

## Run tests

Local opt-in Phase 5–8 intelligence recovery and the read-only audit CLI are
documented in [`docs/V0_11_PHASE5_8_RECOVERY.md`](docs/V0_11_PHASE5_8_RECOVERY.md).
Neither is deployed or attached to a frozen Phase 10 evidence window by default.
The local-only Phase 9 shadow-exit and equity-ledger recovery, explicit research
Exit Brain configuration, and read-only performance CLI are described in
[`docs/PHASE_9_DECISION_SHADOW.md`](docs/PHASE_9_DECISION_SHADOW.md).

```bash
python -m pytest -q
```

Tests cover all Phase 1/2 behavior plus feature/label leakage, purge/embargo,
calibration provenance, model abstention, typed position validation, MFE/MAE,
partial-exit accounting, monotonic stops, Risk Engine vetoes, delayed adaptive
execution, Baseline A immutability, B/C attribution, post-trade diagnostics,
artifact persistence, paper decision logging, typed perpetual data integrity,
funding sign/accumulation, LONG/SHORT linear accounting, mark-to-market equity,
isolated margin, liquidation safety/events, basis timing, immutable dataset
fingerprints, and spot/perpetual separation.
Phase 4B coverage adds source retention, public-only transport, OI/taker/ratio
pagination, aggTrade side semantics, CVD replay, observed-liquidation caveats,
depth sequencing/resync, feature availability and lineage, immutable Parquet
archives, archive health, Evolution data gates, and the Derivatives workspace.
Phase 4C coverage adds atomic leases, stale-owner recovery, checkpoints,
heartbeats/watchdogs, bounded queues, reconnect accounting, typed gaps and
recovery, crash quarantine/fingerprint audit, daily seals, incremental feature
resume/rebuild, granular readiness, non-mutating Evolution evidence, and
foreground service/health CLI behavior.
Phase 4D coverage adds supervised states, bounded restart backoff,
identity-safe stopping, offline gaps, durable alerts, disk/log guards, growth
projections, daily process summaries, and the collector-reliability-v1 gate.

## CI and controlled releases

Pull requests targeting `main` and pushes to `main` run the complete test suite,
compile the application, and verify production imports under Python 3.11. The
normal CI workflow has read-only repository access, receives no repository
secrets, and does not call live trading or authenticated exchange APIs.

Releases are human-initiated by pushing an intentional `v*` tag that points to
an already reviewed commit. The release workflow calls the same complete CI
verification before creating a GitHub release with the repository-scoped
`GITHUB_TOKEN`; it cannot train/promote a model or enable trading. See
[`CHANGELOG.md`](CHANGELOG.md) for the current `v0.4d` history. Branch,
pull-request, and publication rules are binding in
[`AGENTS.md`](AGENTS.md).

Future verified phases are published from an authenticated, PRIVATE GitHub
remote with the fail-closed command below (replace both values for the new
phase):

```powershell
.\scripts\publish_phase.ps1 `
  -Version "v0.4d" `
  -Phase "Phase 4D - Always-On Collector Operations"
```

The publisher never uses a blanket `git add .`: it checks ignored local data,
scans approved paths for credential material without printing values, runs all
tests plus compile/import/UI smoke checks, verifies frozen evidence and the
Protected Constitution, shows the exact staged set, and only then commits,
tags, and pushes. It uses authenticated GitHub CLI when available, otherwise
the existing Git Credential Manager session, so PRIVATE visibility is verified
before any automated push. Local databases, raw archives,
Parquet data, logs, caches, and unclassified model artifacts remain untracked.

## Current limitations

- Binance public spot and USD-M perpetual endpoints are the only historical
  market sources.
- Spot SHORT trades remain synthetic. Perpetual LONG/SHORT trades use explicit
  direction-aware linear quantity, PnL, funding, margin, and mark accounting.
- Historical Binance maintenance-risk tiers are not reconstructed. Phase 4A
  clearly labels a versioned flat-rate model and liquidation price/fee as
  `APPROXIMATED`, not exact exchange behavior.
- Order-book depth, market impact, partial venue fills, cross margin, ADL,
  insurance-fund mechanics, and exchange outages are not modeled by the
  backtester. Phase 4B archives displayed depth for later research only.
- OHLC candles cannot prove the true intrabar path; the simulator uses a disclosed conservative rule.
- Spot equity/risk drawdown remains realized-only for comparability; perpetual
  mode adds a separate mark-to-market equity curve and drawdown.
- One symbol, one position, and one pending order are simulated at a time.
- Portfolio correlations and venue concentration are not modeled.
- Buy-and-hold benchmark costs are excluded.
- Survivorship bias is not fully addressed.
- Funding and aligned basis have point-in-time research contracts, but the
  frozen Phase 3 ML models still use technical OHLCV only. No news, social,
  on-chain, order-book, or point-in-time fundamental data is used.
- Historical profitability does not guarantee future profitability.
- The first Phase 3 untouched holdout is only two bullish months and all variants
  lost money; it cannot establish generalization.
- Entry labels are imbalanced and the current Entry Brain has very low recall.
- Exit training does not yet use cross-fitted Entry probabilities.
- Technical OHLCV features omit derivatives, funding, order book, news, social,
  on-chain, and cross-asset regime evidence.
- Paper mode logs recommendations but does not automatically apply them.
- Evolution diagnostics identify associations for investigation, not causes.
- Evolution research records and governed promotion/rollback mechanics are
  implemented. Training, live shadow execution, and code-generation agents are
  typed future contracts only; autonomous operation is disabled by default.
- Phase 4A accounting evidence does not make the two-month Phase 3 holdout
  representative, repair the existing models, or prove that perpetual
  accounting caused a performance difference.
- Phase 4B's first low-frequency sample is 29 days and its first CVD sample is
  five minutes. They validate data plumbing, not predictive value.
- Historical full books and complete liquidation tapes are unavailable before
  ALFRED's forward archive. No observed liquidation in a short window is not a
  zero-liquidity observation.
- Phase 4D remains continuous only while its supervised process, host, disk,
  clock, and network remain healthy. Host sleep/offline time is recorded as a
  gap and source-limited WebSocket history cannot be reconstructed afterward.
- The current durable batch writer runs synchronously inside the stream event
  callback. The WebSocket client can buffer while a Parquet part is committed,
  but there is no dedicated writer thread or broker; sustained write stalls
  reduce ingestion headroom, and any detected disconnect/drop remains explicit
  operational evidence.
- Receive-latency measurements depend on the local clock. Daily summaries are
  exact, policy-versioned UTC-day operational quality evidence, not
  strategy-performance evidence.
- Raw Parquet directories are requested-start UTC-day buckets. An immutable
  part can cross midnight; exact daily health therefore clips event/manifest
  overlap to the half-open day. Strict physical day splitting requires a future
  `write_partitioned` contract and is not implemented yet.
- Earlier overlapping raw parts remain immutable on disk. The derived canonical
  event index prevents their source identities from being double-counted by
  health/features, but does not rewrite or delete physical evidence.
- Phase 4D installs no Windows service or cloud worker automatically; operators
  must configure Task Scheduler manually. It never deletes raw evidence.

## Intentionally excluded

- Real order placement, futures execution APIs, API-key trading, withdrawals, or margin borrowing
- Automated large-scale parameter optimization
- LightGBM ensembles, neural networks, Transformers, reinforcement learning, or
  LLM-generated trading actions
- News trading, social scraping, on-chain intelligence, or meme-token execution
- Automatic internet research, code merging, Git promotion, unrestricted
  self-modification, or autonomous model promotion
- Automatic changes to risk/leverage limits, protected controls, or live mode
- Retraining or promoting an Entry/Exit model with Phase 4B derivatives
  features before the registered data-accumulation gates pass
- Phase 5 news/event intelligence

## Exact next task

After Phase 4D has accumulated evidence and passed both frozen gates, begin
Phase 5 with a separately versioned, point-in-time derivatives research dataset
and a human-reviewed experiment plan. Do not retrain, promote, or alter the
active trading path until that experiment completes the normal validation and
Evolution lifecycle.

The Phase 3 architecture remains binding. Its first experiment did not earn
promotion, so Baseline A remains frozen and all model artifacts remain research
only. See the [design](docs/PHASE_3_DESIGN.md) and
[results](docs/PHASE_3_RESULTS.md). Phase 4A's exact contracts, formulas,
approximations, and event ordering are documented in
[`docs/PHASE_4_PERPETUAL_FOUNDATION.md`](docs/PHASE_4_PERPETUAL_FOUNDATION.md),
with the honest real-data evaluation in
[`docs/PHASE_4_RESULTS.md`](docs/PHASE_4_RESULTS.md).
Phase 4B's source contracts, replay rules and limitations are in
[`docs/PHASE_4B_DERIVATIVES_INTELLIGENCE.md`](docs/PHASE_4B_DERIVATIVES_INTELLIGENCE.md),
with exact recent research evidence in
[`docs/PHASE_4B_RESULTS.md`](docs/PHASE_4B_RESULTS.md).
Phase 4C's service lifecycle, recovery rules, coverage definitions, commands,
and readiness gates are in
[`docs/PHASE_4C_ARCHIVE_OPERATIONS.md`](docs/PHASE_4C_ARCHIVE_OPERATIONS.md).
The permanent high-frequency archive start remains
`2026-09-23T14:57:38.796Z`; older retained low-frequency REST rows do not imply
continuous high-frequency coverage before that instant.
