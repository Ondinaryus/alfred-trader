# ALFRED Trader Roadmap

Current status: Phases 0–3 are implemented. Phase 2's fixed-entry,
fixed-stop/fixed-target behavior remains frozen as **Baseline A**. Phase 3 adds
versioned, calibrated supervised Entry and Adaptive Exit Brains, append-only
artifacts, paper recommendations, and independent Baseline A / Challenger B /
Challenger C evaluation. The first untouched Phase 3 comparison lost money in
all nine symbol/variant runs, so no challenger is promoted. The controlled
Evolution Foundation is also present. Phase 4A now supplies the versioned
perpetual realism foundation, while every autonomous Evolution action remains
disabled and no Phase 3 model is retrained or promoted. Phase 4B's public
derivatives foundation is now operated by the Phase 4C restart-safe archive
service; data is still accumulating and its research gates have not passed.

Phase 9 decision orchestration and public-data shadow trading are implemented as
research-only infrastructure. Baseline and contextual challenger tracks are
isolated, immutable DecisionTrace records are persisted, and no real execution,
retraining, promotion, or Phase 10 work is enabled.

Phase 10 adds append-only shadow outcome evidence, supervised runner health,
frozen evaluation windows, descriptive baseline/challenger metrics, and factual
Evolution observations. It does not alter Phase 9 traces, thresholds, risk
limits, models, or live-trading controls.

## Phase 0 — Current scaffold
- deterministic demo snapshot
- transparent LONG / SHORT / WAIT engine
- risk-based sizing
- leverage approval
- simple dashboard
- no live trading

## Phase 1 — Read-only live market + paper trading
- public CEX market data adapter
- OHLCV / latest price / volume
- technical features
- SQLite trade journal
- simulated positions
- fees
- tests
- beginner-friendly dashboard

## Phase 2 — Backtesting
- historical Binance downloader and separate SQLite candle cache
- chronological event-driven backtester with explicit look-ahead guards
- reusable production features, decisions, and Risk Engine
- maker/taker fees, spread, slippage, latency, and explicit unmodeled-funding status
- partial TP1/TP2/TP3 exits and conservative intrabar ambiguity policy
- trade journal, CSV export, benchmark, equity curve, and performance metrics
- chronological rolling/anchored walk-forward framework
- beginner-friendly backtest dashboard and integrity report
- frozen fixed SL + fixed TP baseline for later champion/challenger comparison

## Phase 3 — Probabilistic Entry + Adaptive Exit Brain

Status: **implemented as the first transparent supervised research baseline**.
The binding architecture is in the [Phase 3 design](PHASE_3_DESIGN.md), the
frozen protocol is in the [experiment plan](PHASE_3_EXPERIMENT_PLAN.md), and the
honest results are in [Phase 3 results](PHASE_3_RESULTS.md).

- keep entry and open-position decisions as separate, typed, UI-independent contracts
- add persistent `PositionState` and typed `PositionDecision` objects reusable by backtest, paper, and future controlled live modes
- re-evaluate every open LONG and SHORT position on each eligible point-in-time market update
- support `HOLD`, `TAKE_PARTIAL_PROFIT`, `MOVE_STOP`, `TRAIL_STOP`, `REDUCE_POSITION`, `EXIT_FULL`, and `EMERGENCY_EXIT`
- estimate the remaining opportunity from the current price instead of allowing historical entry confidence to override new evidence
- preserve the safety hierarchy: Hard Risk Engine → stop/kill switch → Exit Brain → original TP plan
- permit stop movement only in a risk-reducing direction; never widen original risk, rescue a loss with leverage, or override a kill switch
- build separate supervised entry and exit targets, transparent baselines, calibrated probabilities, and a model registry
- evaluate chronologically with explicit training/calibration, validation, and untouched out-of-sample periods; never randomly shuffle time-series data
- compare frozen Baseline A (fixed SL/TP), Challenger B (same fixed entry + adaptive exit), and Challenger C (ML entry + adaptive exit)
- add MFE capture ratio, profit giveback, post-trade exit efficiency, turnover, duration, fees, and existing risk/return metrics to the comparison
- expose the current position action, confidence, profit protection, and human-readable reasons in the dashboard
- do not start with reinforcement learning
- XGBoost Entry classifiers and continuation/retracement/remaining-return Exit
  models implemented with chronological Platt calibration
- point-in-time Entry and intermediate open-position datasets implemented with
  versioned labels, split-boundary purge, and per-series embargo
- append-only model registry/artifacts and inference audit hooks implemented
- paper mode shows and logs the same Position Brain recommendation without
  executing a real order
- untouched test completed for BTCUSDT, ETHUSDT, and SOLUSDT over November–
  December 2023; all variants lost money and Baseline A remains the reference

The January 2024 BTC, ETH, and SOL baseline losses are already known. They are development-known evidence, not untouched test data, and must never be used to hand-tune adaptive-exit thresholds to make those runs profitable.

## Evolution Foundation — Controlled research infrastructure

Status: **foundation implemented; manual/controlled operation only**. The
governing specification is [EVOLUTION_ENGINE.md](EVOLUTION_ENGINE.md).

- separate `alfred_trader/evolution/` infrastructure; it does not make ordinary
  Entry/Exit Brain market decisions
- dedicated SQLite research memory, separate from paper and historical stores
- typed observations, research items, hypotheses, experiments, results,
  candidates, drift events, cycles, counterfactuals, and audit events
- permanent seeding of Phase 3 findings, including all losing and non-promoted
  results
- existing Phase 3 models registered as `RESEARCH_BASELINE`, not champions
- validated experiment lifecycle with manifests frozen before untouched-test
  opening and immutable thereafter
- component-specific references/champions, challengers, shadow state,
  promotion decisions, champion history, and rollback mechanics
- promotion gates frozen before test; return alone is never sufficient
- untouched evidence bound to a pre-registered versioned candidate, exact
  completed-test result, and manifest fingerprint before any promotion
- Protected Constitution covering risk/leverage/loss limits, kill switches,
  liquidation safety, Risk Engine veto, hard stops, security/credentials/
  withdrawals/live enable, point-in-time integrity, validation, and audit
- external content treated as evidence data, never executable instructions
- deterministic diagnostics and experiment priority planning without causal
  claims
- bounded manual cycles and safe failure that leaves trading state unchanged
- separate `DECISION_TIME_DATA` and `RESEARCH_TIME_DATA` contracts;
  counterfactuals are `POST_TRADE_RESEARCH_ONLY`
- beginner-friendly Evolution Lab, isolated from market/paper and backtest views
- E-0001 funding/mark-price realism lifecycle, whose manifest/evidence must not
  be rewritten or marked complete without an actual versioned evaluation, plus
  a separate `DEMONSTRATION_ONLY` synthetic gate-flow record
- no automatic research, hypothesis generation, candidate building, training,
  shadow deployment, promotion, code change, or live-trading change

The initial explainable research priority was:

1. historical perpetual funding and mark price;
2. cross-fitted Entry probabilities for Exit training;
3. longer and multiple untouched regimes;
4. Entry-label imbalance and low-recall investigation;
5. excessive SOL adaptive reductions;
6. cross-asset BTC regime features for ETH/SOL;
7. mark-to-market equity;
8. broader derivatives inputs.

Phase 4A implements the first priority's data/accounting foundation and
mark-to-market equity, but it does not validate a new trading edge. Remaining
priorities are still research proposals, and Evolution does not start them
automatically.

Staged autonomy is explicitly future work:

- Stage 0: human-triggered experiments — current stage
- Stage 1: automatic diagnostics
- Stage 2: automatic hypothesis generation
- Stage 3: automatic sandbox candidate creation
- Stage 4: automatic shadow challengers
- Stage 5: automatic model/feature promotion after predefined gates

The Protected Constitution remains human-controlled at every stage. A failed or
rejected experiment remains useful research memory; the system must not hide
failures to make historical equity curves appear to improve.

## Phase 4A — Perpetual realism

Status: **implemented as infrastructure**. The binding accounting and
point-in-time contract is in
[PHASE_4_PERPETUAL_FOUNDATION.md](PHASE_4_PERPETUAL_FOUNDATION.md). Real
historical results are in [PHASE_4_RESULTS.md](PHASE_4_RESULTS.md) and were never
retuned after inspection. The known-research evidence is frozen as
`E-P4A-0001`; E-0001 remains the unchanged planning record.

- public read-only Binance USD-M perpetual trade, mark-price, index-price, and
  realized-funding history for BTCUSDT, ETHUSDT, and SOLUSDT
- separate typed `SPOT`/`PERPETUAL` markets; no hidden spot fallback
- immutable SQLite derivative dataset versions with exact SHA-256 fingerprints
- chronology, duplicate, gap, timestamp, market/symbol, price/volume, and
  funding validation without fabricated repairs
- future realized funding excluded from every decision-time feature
- direction-aware linear LONG/SHORT quantity and PnL accounting
- funding paid/received/net applied as actual timestamped wallet cash flows
- isolated initial margin, available balance, and mark-to-market equity
- replaceable, explicitly `APPROXIMATED` maintenance-margin model
- estimated liquidation, stop-before-liquidation buffer, Risk Engine veto,
  conservative liquidation events, fees, journal fields, and metrics
- frozen `Baseline A-Perp` plus adaptive `Challenger B-Perp` compatibility
  without changing Phase 3 model signatures
- aligned point-in-time basis and versioned funding/basis feature hooks for
  later research, not active signals
- Streamlit `SPOT`/`PERPETUAL` backtest selection and transparent disclosures
- public data only; no order placement, API keys, margin borrowing, withdrawals,
  or real futures positions

## Phase 4B — Derivatives intelligence

Status: **foundation implemented; data accumulating; no model use or
promotion**.

Implemented:

- public current/historical open interest with corrected backward pagination
  and immutable v2 dataset fingerprints
- public taker buy/sell flow, normalized delta/imbalance, global L/S, and
  distinct unavailable top-trader families
- public aggregate trades with correct buyer-maker/aggressor mapping,
  quantity/notional delta, continuous/session/rolling CVD, and deterministic
  1m/5m/15m/1h replay
- observed source-limited liquidation events, side normalization, rolling
  features, clustering, and transparent cascade thresholds
- REST snapshot plus diff-depth reconstruction, `U/u/pu` gap detection,
  disconnect invalidation/resync, microprice, spread, pressure, level and
  distance-band liquidity/imbalance
- common event clocks, quality states, freshness/staleness, availability mask,
  coverage score, lineage, and a point-in-time `derivatives-features-v1` store
- append-only Zstandard Parquet raw archive, immutable SQLite manifests,
  schema versions, SHA-256 fingerprints, disk-size warning, bounded reconnects,
  replay, and permanent archive start
- read-only Streamlit Derivatives/Archive Health workspace
- real BTC/ETH/SOL recent-data research and factual Evolution records
  `P4B-O-0001`, `P4B-O-0002`, and planned experiment `E-P4B-0001`

Explicitly not done:

- no Phase 3 retraining or feature-signature change
- no derivatives challenger candidate/result/untouched test/promotion
- no claim that short CVD/depth/liquidation samples establish edge
- no historical book/liquidation/OI backfill outside public retention
- no authenticated top-trader endpoints, API keys, or trading endpoints

Data-accumulation gates before a model experiment: 90 days, 5,000 rows per
required source, at least 95% coverage, at most 1% gaps, at least three regimes,
complete required sources, and passing point-in-time integrity. Current state
is `DATA_ACCUMULATING`.

## Phase 4C — Durable archive operations

Status: **implemented as operational infrastructure; data accumulating; no
training or promotion**. The runbook is
[PHASE_4C_ARCHIVE_OPERATIONS.md](PHASE_4C_ARCHIVE_OPERATIONS.md).

- public-only `ONCE`, bounded, and foreground continuous collection modes
- atomic single-owner lease, durable checkpoints, heartbeats, watchdog state,
  graceful stop, stale-owner recovery, and restart-safe operational history
- concurrent bounded WebSocket sessions with finite queues/batches, latency,
  retry, reconnect, backpressure, and drop telemetry; positive bounded-session
  handoffs persist as disconnected runtime, outages, and explicit gaps; current
  defaults are 60-second chunks, 50,000 events, a 50,000-event queue, and
  500-event synchronously committed immutable Parquet parts
- checkpointed completed mark/index reference bars and realized-funding ranges
  in the separate immutable Phase 4A store
- typed persistent gaps with explicit recovery proof; no synthetic depth,
  liquidation, trade, CVD, or OHLC repair; resolution never erases the original
  gap/audit evidence and aggregate-trade ID jumps alone do not prove data loss
- invalid order books after disconnect/sequence gaps until snapshot resync
- requested-start UTC-day raw buckets, atomic immutable writes,
  manifest/fingerprint audit, and append-only corrupt/orphan quarantine excluded
  from re-audit; a part may cross midnight, so exact half-open daily health uses
  event/manifest overlap rather than the directory name
- persistent derived source-identity indexing: physical overlaps remain
  immutable, canonical events feed health/features, and semantic identity
  conflicts fail closed; checkpoint reconciliation trusts only
  fingerprint-verified raw manifests
- exact UTC-day summaries and dataset seals;
  `derivatives-daily-summary-v4` preserves canonical unique counts for raw
  streams plus per-stream rows, coverage, and fingerprints, while immutable
  v2/v3 policy evidence remains alongside v4 rather than being overwritten
- indexed per-symbol/per-stream health and coverage without dashboard replay of
  90 days of Parquet history, including public global positioning and realized
  funding; scoped operations/raw SQLite connections close explicitly
- resume-safe incremental `derivatives-features-v1` generation and deterministic
  clean-store rebuild contract
- frozen granular `derivatives-readiness-v2-source-cadence` (persisted v1
  evidence remains immutable): 90 days, cadence-aware source row minimums,
  coverage/gap/book/runtime gates, three persisted regime labels, per-manifest
  audit proof, component-level feature evidence, and
  point-in-time integrity; low-frequency readiness includes OI, taker, global
  positioning, and realized funding using minimum available constituent
  coverage with unavailable streams reported explicitly
- explicit factual Evolution readiness evidence only; `E-P4B-0001` remains
  `PLANNED`, `DATA_ACCUMULATING`, and `training_permitted=false`
- no background daemon installation, external notifications, model training,
  untouched test, candidate, promotion, shadow deployment, or trading
- no dedicated asynchronous writer/broker yet; synchronous Parquet commits can
  reduce ingestion headroom under sustained disk latency
- no strict physical UTC-day split yet; a future `write_partitioned` contract
  must split cross-midnight parts without changing existing immutable evidence

The versioned point-in-time market-regime evidence catalog and readiness
provider are now persisted and fingerprinted; missing evidence fails closed
rather than using a hard-coded count. The next accumulation task is to run the
public-only collector under a supervised always-on process manager with
external stopped/stale-source alerts, then apply the declared deterministic
candle classifier to completed archive windows. Neither operation may use the
catalog as a signal or change a model.
Only after every frozen data gate passes may a separately authorized task
preregister the technical-only versus `derivatives-features-v1` experiment.
Do not start Phase 5 automatically.

## Phase 4D — Always-on collector operations

Status: **implemented as reliability infrastructure; data accumulating; no
training or promotion**. The runbook is
[PHASE_4D_ALWAYS_ON_OPERATIONS.md](PHASE_4D_ALWAYS_ON_OPERATIONS.md).

- supervised `RUNNING` / `STOPPED` / `DEGRADED` / `RESTARTING` / `FAILED`
  lifecycle with bounded exponential crash restart and identity-safe stopping
- heartbeat/watchdog integration, host-offline gaps, source-specific recovery,
  disk guard, rotating operational logs, archive growth projections, and daily
  process summaries
- durable sanitized INFO/WARNING/CRITICAL alerts with cooldown, escalation,
  recovery, reopening, and optional generic webhook delivery
- frozen `collector-reliability-v1` gate, separate from the existing
  `derivatives-readiness-v2-source-cadence` gate; future derivatives ML must
  pass both, and neither gate authorizes training or promotion
- repository-relative Windows helpers and a manual Task Scheduler runbook;
  no OS service or scheduled task is installed automatically
- Streamlit service/alert health visibility and factual Evolution observations
  only; `E-P4B-0001` remains `PLANNED / DATA_ACCUMULATING`

The next task is a separately versioned, human-reviewed Phase 5 research plan
after the archive has accumulated and both frozen gates have passed. Phase 5
must not begin automatically.

## Phase 5 — News / event intelligence

Status: **research-only evidence layer implemented; no trading or model use**.
See [PHASE_5_NEWS_EVENT_MACRO.md](PHASE_5_NEWS_EVENT_MACRO.md).

- official announcement, SEC, Federal Reserve, BLS, Treasury, and public
  market-data adapters
- versioned EventRecord/MacroRecord contracts with provenance and receipt time
- append-only raw payloads, fingerprints, deduplication, source health, and
  explicit unavailable/stale/source-limited states
- leakage-safe point-in-time snapshots and descriptive event-study tooling
- Streamlit provenance, recent-event, macro-state, and coverage views
- no LLM extraction, Entry/Exit/Risk connection, retraining, promotion, or
  autonomous action

## Phase 6 — On-chain / social / narrative
Status: **research-only evidence layer implemented; no trading or model use**.
See [PHASE_6_ONCHAIN_NARRATIVE.md](PHASE_6_ONCHAIN_NARRATIVE.md).

- public Bitcoin activity/fee, DefiLlama TVL, and Hacker News narrative proxy
  adapters
- versioned OnChainRecord/NarrativeRecord contracts, raw evidence,
  provenance, fingerprints, deduplication, and independent source health
- point-in-time snapshots, mention velocity/source-diversity features, and
  leakage-safe descriptive reaction studies
- Streamlit on-chain health, narrative trends, evidence, and provenance view
- no wallet ownership inference, sentiment trading signal, model training,
  promotion, or autonomous action

## Phase 7 — Meme / new-token discovery
Status: **research-only discovery and evidence layer implemented; no trading or
model use**. See [PHASE_7_TOKEN_DISCOVERY_RISK.md](PHASE_7_TOKEN_DISCOVERY_RISK.md).

- public GeckoTerminal Ethereum/Solana new-pool observations and Dexscreener
  token-profile discovery proxy
- versioned TokenCandidate/PoolRecord/TokenRiskRecord contracts with raw
  evidence, provenance, fingerprints, deduplication, and source health
- point-in-time DiscoverySnapshot and ScamRiskSnapshot with transparent,
  evidence-bounded risk components and explicit UNKNOWN states
- Streamlit candidates, liquidity/volume, scam/rug evidence, and provenance
  workspace
- no safe labels, wallet/signing/simulation, Entry/Exit/Risk connection,
  retraining, promotion, or autonomous action

## Phase 8 — Portfolio and advanced uncertainty
Status: **Phase 8 unified intelligence and deterministic regime context
implemented; research-only, no model or execution changes**.
See [PHASE_8_UNIFIED_INTELLIGENCE.md](PHASE_8_UNIFIED_INTELLIGENCE.md).

- point-in-time UnifiedIntelligenceSnapshot across market, derivatives,
  news/macro, on-chain, narrative, and token-discovery domains
- explicit freshness, provenance, quality, source health, UNKNOWN states, and
  disagreement/conflict flags
- deterministic RegimeSnapshot with hysteresis, minimum duration, and append-
  only transition history
- descriptive by-regime evaluation helpers and Unified Intelligence Streamlit
  workspace
- no Entry/Exit retraining, derivatives ML training, risk/leverage change,
  promotion, autonomous action, or Phase 9 implementation

## Phase 9 — Controlled exchange execution
Only after previous phases show acceptable paper/out-of-sample behavior.

- restricted trading key
- withdrawals disabled
- isolated margin initially
- order reconciliation
- kill switches
- manual master enable switch
- small-capital canary deployment

## Phase 10 — Continuous learning

This phase activates and matures capabilities whose controlled contracts were
created by the Evolution Foundation. It does not rebuild or bypass that
foundation.

- scheduled offline retraining under budgets and frozen manifests
- configured research-provider workflows with external-content isolation
- automatic diagnostics and bounded hypothesis generation
- guarded sandbox candidate creation
- live paper/shadow comparison without challenger influence on champion actions
- component-specific champion/challenger promotion after predefined gates
- production-grade drift monitoring and rollback exercises
- human governance for every Protected Constitution change
