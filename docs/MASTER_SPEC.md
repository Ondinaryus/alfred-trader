# ALFRED Trader — Master Product Specification

Implementation status: Phases 0–3, the controlled Evolution Foundation, the
Phase 4A perpetual-realism foundation, the Phase 4B derivatives-intelligence
data foundation, the Phase 4C durable archive operations foundation, and the
Phase 5 research-only News/Event/Macro evidence layer are present. Baseline A
is frozen; the first
supervised Entry/Exit challenger bundle is research-only and was not promoted
because every untouched BTC/ETH/SOL comparison lost money. This outcome does not
change the binding adaptive-position architecture below. Phase 4A does not
retrain that bundle or enable live trading. Phase 4B archives and replays public
derivatives evidence, but does not change the frozen model feature signatures,
claim a trading edge, or enable autonomous/live execution.
Phase 4C can collect those public inputs continuously in a restart-safe,
observable foreground process, and Phase 4D supervises that process for
months-long operation. Neither phase can train, promote, trade, or weaken the
Protected Constitution.

## 1. Product vision

ALFRED Trader is an AI-assisted crypto trading platform intended to behave more like a disciplined trading desk than a simple indicator bot.

It should eventually:
- watch crypto markets continuously,
- discover new opportunities,
- understand market regime,
- combine technical, derivatives, order-book, news, on-chain, social, narrative and token-security evidence,
- forecast probabilities rather than claim certainty,
- decide LONG / SHORT / WAIT,
- choose position size and leverage,
- continuously manage open-position size, stops, profit protection, and exits,
- execute only within immutable risk limits,
- learn from historical and paper/live outcomes.

The system must remain understandable to the user.

ALFRED must always answer two separate questions:

1. Should I open this trade?
2. Now that I am in it, should I still own this position under current evidence?

A trade that was correct five candles ago may no longer be correct now. Original take-profit levels are plans and reference levels, not mandatory fixed exits.

## 2. Core decision contract

Every evaluated opportunity should ultimately become a typed decision:

- asset / venue
- timestamp
- action: LONG / SHORT / WAIT
- entry zone
- invalidation / stop
- TP1 / TP2 / TP3
- confidence
- expected return distribution
- expected volatility
- TP-before-SL probability
- expected MFE / MAE
- signal expiry
- requested leverage
- approved leverage
- account risk
- position notional
- required margin
- supporting reasons
- critic objections
- risk-engine adjustments
- data freshness / quality

Entry and position-management decisions are separate typed contracts. Open positions require a persistent, auditable `PositionState` and a UI-independent `PositionDecision` reusable by backtest, paper, and any future controlled live service. Their required fields and validation rules are defined in the [Phase 3 design](PHASE_3_DESIGN.md).

## 3. Intelligence modules

### Market Brain
Inputs:
- OHLCV
- trades
- spread
- order book
- volume
- VWAP
- EMA
- RSI
- ATR
- realized volatility
- market structure
- support/resistance
- breakout/retest
- liquidity sweep / wick behavior

### Derivatives Brain
Inputs:
- funding
- open interest
- liquidations
- basis
- perpetual premium
- long/short positioning
- options IV / skew / term structure when available

Phase 4A supplies versioned public Binance USD-M perpetual trade, mark, index,
realized-funding, accounting, margin, and liquidation contracts. Phase 4B adds
research-only point-in-time contracts and immutable archives for open interest,
taker flow, aggregate trades/CVD, public global positioning, observed
liquidation messages, and locally reconstructed order books. It also adds
as-of snapshots and a versioned research feature store for BTCUSDT, ETHUSDT,
and SOLUSDT.

These foundations are not a broad Derivatives Brain signal model. Funding,
basis, margin, and Phase 4B features do not enter the frozen Phase 3 Entry/Exit
model signatures. They cannot alter Baseline A or the active paper decision
path without a new versioned dataset, leakage-controlled experiment, and the
normal Evolution gates.

Phase 4B integrity rules are binding:

- event time, receive time, source, symbol, market type, raw reference, quality,
  availability, and schema version remain explicit;
- snapshots are constructed strictly as-of the requested timestamp and may not
  backfill with later observations;
- raw/research partitions and manifests are immutable and fingerprinted;
- aggregate-trade maker flags are normalized explicitly into aggressor side;
- order-book diffs must bridge the snapshot update ID, apply contiguously, and
  fail closed on a sequence gap until resynchronized;
- missing, retained-out, source-limited, or unavailable data is never converted
  to zero or silently replaced with spot data;
- public source limitations are data-quality facts, not trading signals.

Binance public historical open-interest, taker-flow, and positioning endpoints
have bounded retention. The current top-trader ratio routes require an API key,
so the public-only ALFRED runtime records them as `UNAVAILABLE` rather than
adding credentials. Public `forceOrder` is an observed, throttled snapshot
stream rather than a complete historical liquidation tape; no message in a
bounded collection window means `SOURCE_LIMITED`, not zero liquidations.

Phase 4C operations rules are binding:

- one atomic single-owner lease controls archive writers; checkpoints,
  heartbeats, reconnects, shutdown reasons, and stale-owner recovery persist in
  an operational database separate from immutable evidence;
- `ONCE`, bounded, and continuous modes wrap the same bounded public collector;
  imports and dashboards never start collection as a side effect;
- continuous defaults are 60-second live chunks, at most 50,000 events per
  chunk, a 50,000-event bounded queue, and 500-event durable parts. Full parts
  and the final partial part are synchronously persisted during/before session
  completion; only an uncommitted current batch is crash-exposed;
- positive handoff intervals between bounded WebSocket sessions are persisted
  as disconnected runtime, outages, and explicit `LOCAL_PROCESS_DOWN` gaps;
  they are never counted as connected coverage;
- finite queues and batches expose backpressure and dropped events; they never
  hide loss or invent replacement observations;
- every known outage or missing interval becomes a typed `DataGap` with source,
  interval, reason, recoverability, attempt state, and resolution evidence;
- gap and fingerprint-audit records are durable evidence: recovery updates an
  explicit state and resolution timestamp without erasing the original finding;
  aggregate-trade ID discontinuity alone is not silently treated as proven loss;
- a WebSocket reconnect restores connectivity only. It does not prove missed
  aggregate trades, liquidations, or depth diffs were recovered;
- order-book data fails closed after disconnect or sequence failure and remains
  invalid until a new public snapshot/diff sequence resynchronizes;
- immutable raw parts use requested-start UTC-day buckets, atomic rename,
  manifests, and SHA-256 fingerprints. A part may cross midnight; the manifest
  preserves its exact event/coverage range, and half-open daily calculations
  use event/manifest overlap instead of trusting the directory name. Temp,
  orphaned, or corrupt data is quarantined rather than silently deleted or
  substituted; quarantine is append-only and excluded from later raw-partition
  audits. Strict physical day splitting remains a future `write_partitioned`
  contract;
- physical overlaps remain immutable evidence. A persistent derived
  source-identity index selects canonical raw events for health and feature
  generation. Duplicate identities with semantically different payloads fail
  closed as integrity conflicts; they are never silently deduplicated;
- stale operational checkpoints are reconciled only from raw manifests whose
  files and fingerprints passed startup audit;
- operations and raw-manifest SQLite accesses explicitly close every scoped
  connection after use;
- health and coverage come from persisted indexed intervals and manifests, not
  replaying the full archive on each dashboard refresh or treating UI access as
  archive start. They include OI, taker flow, public global positioning, and
  realized-funding coverage; policy-versioned
  `derivatives-daily-summary-v4` records use only the exact half-open UTC day,
  clip cross-boundary events and gaps to that window, and preserve canonical
  unique counts for raw streams plus per-stream row counts, coverage, and
  overlapping dataset fingerprints. Immutable v2 and v3 summaries coexist with
  v4 for the same symbol/day;
- `derivatives-readiness-v2-source-cadence` supersedes v1 without rewriting
  persisted v1 reports and evaluates low frequency, trade flow, order book,
  and liquidation stream independently. Low frequency contains OI, taker,
  public global positioning, and realized funding, reports unavailable
  constituents explicitly, and uses the minimum available constituent
  coverage. Default gates are 90 days, source-cadence row floors (5,000 for
  dense sources, 250 funding events, and no liquidation-message minimum when
  connected runtime is proven), 95% coverage, at most 1% gap duration, no
  unresolved severe gap, three versioned persisted regimes, valid
  schema/fingerprints, point-in-time integrity, and explicit component-level
  feature availability. Every overlapping raw manifest needs a matching
  persisted PASS audit; empty/new/unaudited evidence fails closed;
- zero liquidation messages may be valid within a fully connected interval;
  liquidation coverage is connection time, not event count;
- completed mark/index bars and realized-funding ranges reuse the versioned,
  fingerprinted Phase 4A store and have their own durable cursors; realized
  future funding remains accounting outcome data, never a leaked feature;
- a passing readiness report may seal only the common proven interval, its
  overlapping required manifests, validated feature fingerprints, and regime
  evidence as a versioned research dataset, but cannot
  grant training permission, mutate `E-P4B-0001`, open an untouched test,
  create/promote a candidate, or enable execution.

Phase 4D operations rules are binding:

- the service runner persists `RUNNING`, `STOPPED`, `DEGRADED`, `RESTARTING`,
  and `FAILED` states and uses bounded exponential restart backoff; crash loops
  fail closed rather than restarting forever;
- stop requests require the persisted service instance, PID, and start-time
  identity, then use the existing cooperative collector stop path. No bare PID
  is ever killed;
- stale heartbeat/checkpoint intervals become `HOST_OFFLINE` gaps. Recovery is
  source-specific and may use only the documented public retention windows;
  depth, liquidation, and unavailable high-frequency history are never
  fabricated;
- disk pressure requests controlled shutdown at the critical threshold and raw
  evidence is never deleted. Operational logs rotate with bounded retention;
- local sanitized alerts are durable and deduplicated with cooldown,
  escalation, recovery, and reopening semantics. Generic webhook delivery is
  optional and best effort; failure cannot stop collection;
- daily process summaries and the frozen `collector-reliability-v1` gate are
  separate from `derivatives-readiness-v2-source-cadence`. Future derivatives
  ML requires both gates, but a passing pair never starts training, opens a
  test, creates a candidate, promotes a model, or enables trading;
- Streamlit and CLI health views are read-only. Evolution may record factual
  reliability observations only, and `E-P4B-0001` remains
  `PLANNED / DATA_ACCUMULATING / training_permitted=false`.

The authoritative Phase 4D operator contract is
[PHASE_4D_ALWAYS_ON_OPERATIONS.md](PHASE_4D_ALWAYS_ON_OPERATIONS.md).

The current high-frequency writer is deliberately simple and synchronous. It
has no background writer thread or external message broker; a Parquet commit
temporarily occupies the stream callback and sustained disk latency reduces
ingestion headroom. This operational limitation must remain visible and may not
be described as exchange-grade lossless capture.

The authoritative operator contract is
[PHASE_4C_ARCHIVE_OPERATIONS.md](PHASE_4C_ARCHIVE_OPERATIONS.md).

### Order-book Brain
Inputs:
- depth
- imbalance
- aggressor flow
- CVD
- microstructure anomalies

### Regime Brain
Possible regimes:
- bull trend
- bear trend
- low-volatility range
- high-volatility range
- panic
- squeeze
- news-driven
- meme mania
- liquidity stress

Model weights may change by regime.

### News Brain
Track:
- listings/delistings
- ETF/regulation
- hacks/exploits
- partnerships
- upgrades/forks
- burns
- airdrops
- unlocks
- lawsuits
- project/founder announcements
- macro events

Extract:
- reliability
- novelty
- affected assets
- direction
- confidence
- expected duration
- volatility impact
- priced-in likelihood
- historical analogs

### Source verification
Rank evidence:
1. official exchange/project/regulator
2. structured event provider
3. major financial media
4. crypto media
5. verified social account
6. unverified social

Deduplicate copied stories into one event.

### Social Brain
Features:
- mention velocity
- unique authors
- engagement velocity
- social dominance
- sentiment / sentiment change
- spam ratio
- bot/coordinated behavior likelihood
- influencer concentration

### Narrative Brain
Detect emerging topics before selecting individual assets.
Build topic-to-token graphs and monitor narrative acceleration.

### Meme / New-token Discovery Brain
Detect:
- new pools
- new pairs
- newly listed assets
- liquidity growth
- volume acceleration
- buy/sell imbalance
- unique buyers
- holder growth
- whale activity
- market cap / FDV
- social acceleration

Separate organic momentum from paid promotion.

### Scam / Rug Brain
Check:
- honeypot behavior
- mint / freeze authority
- transfer restrictions
- buy/sell taxes
- owner privileges
- proxy behavior
- creator allocation
- top-holder concentration
- liquidity ownership/lock
- blacklist functions
- suspicious wallet clusters
- transaction simulation where available

Security engine can veto a trade.

### On-chain Brain
Potential inputs:
- exchange inflow/outflow/netflow
- reserves
- whale transfers
- miner flows
- stablecoin flows
- bridge flows
- dormant activity
- wallet accumulation

Store point-in-time snapshots when labels can be revised later.

### Fundamental / Network Brain
Potential medium-horizon filters:
- TVL
- DEX volume
- fees
- protocol revenue
- stablecoin supply
- bridge activity
- token emissions / unlocks
- active/new addresses

### Macro Brain
Potential inputs:
- Nasdaq / S&P 500
- DXY
- Treasury yields
- VIX
- gold / oil
- FOMC
- CPI
- NFP
- scheduled macro risk

High-impact event windows can reduce or disable leverage.

## 4. Forecasting

Do not rely on one model.

Potential ensemble:
- LightGBM / XGBoost baseline
- temporal model
- Transformer-family model
- order-book model
- regime model
- LLM for text/event reasoning

Entry forecasts may include:
- direction probability
- return quantiles/distribution
- volatility
- TP-before-SL probability
- MFE
- MAE
- time-to-target
- tail-loss probability

Open-position forecasts are separate and may include:
- favorable continuation probability from the current price
- material retracement/reversal probability
- expected remaining return
- expected remaining MFE / MAE
- next-target-before-dynamic-stop probability
- regime-change and volatility-expansion probability
- uncertainty and model disagreement

Calibrate uncertainty. Wide prediction intervals may trigger WAIT.

## 5. Critic and model disagreement

Before execution, a critic layer answers:
"Why should we NOT take this trade?"

Track agreement/disagreement among models.
Low agreement should reduce confidence, size, leverage, or reject the trade.

## 6. Historical analogy engine

Find prior market states similar in:
- structure
- regime
- volatility
- funding/OI
- social/news state
- correlations

Use historical outcome distributions as separate evidence, not as certainty.

## 7. Risk Engine

Risk Engine is deterministic and has final veto.

Core principles:
- leverage is not risk budget,
- position notional is derived from allowed account loss and stop distance,
- leverage only determines margin requirement,
- correlated positions count as portfolio exposure,
- drawdown reduces risk,
- high volatility reduces leverage,
- liquidation must remain safely beyond the stop with buffer,
- daily loss limits and kill switches are enforced.

Initial leverage set:
`1x, 2x, 3x, 5x, 7x, 10x`

Initial hard max:
`10x`

Suggested default max account risk:
`0.50% per trade`

These are configurable but risk-engine defaults should remain conservative.

## 8. Adaptive Exit / Position Management Brain

ALFRED must not treat take-profit levels as mandatory fixed exits. Every open LONG or SHORT position must be re-evaluated on every eligible point-in-time market update using only information available at that moment.

The required position actions are:

- `HOLD`
- `TAKE_PARTIAL_PROFIT`
- `MOVE_STOP`
- `TRAIL_STOP`
- `REDUCE_POSITION`
- `EXIT_FULL`
- `EMERGENCY_EXIT`

The Exit Brain evaluates the **remaining** opportunity from the current price, not only the original entry probability. It should estimate:

- probability price continues favorably
- probability current profit materially retraces
- expected return from the current price
- expected remaining favorable and adverse excursion
- probability the next target is reached before the current/dynamic stop
- probability the stop or trailing stop is reached first
- market-regime change probability
- volatility-expansion and tail risk
- model disagreement and forecast uncertainty
- new point-in-time news/event risk when that data exists

Historical entry confidence is context, not authority over current evidence.

Initial position-state features should include:

- current unrealized and realized PnL
- current R multiple, MFE, and MAE
- distance from entry, current stop, and next target
- time and bars in trade
- recent return, momentum acceleration/deceleration, and volume change
- EMA/trend state, RSI change, and ATR/volatility change
- BTC/market-regime changes
- current forecast probability, expected return, and uncertainty

Later point-in-time datasets may add order-book imbalance, CVD, open interest, funding, liquidations, news, social momentum, on-chain events, and cross-exchange divergence. Unavailable inputs must not be silently fabricated.

Profit alone is never a sufficient exit condition. A profitable trade may remain open when expected remaining risk/reward is favorable. A temporary loss does not automatically require an exit when the thesis remains statistically valid and all hard risk constraints remain intact.

The hierarchy is immutable:

```text
HARD RISK ENGINE
        ↓
STOP / KILL SWITCH
        ↓
ADAPTIVE EXIT BRAIN
        ↓
ORIGINAL TP PLAN
```

The Exit Brain may exit early, take partial profit, reduce exposure, trail profit, or tighten a stop. It may never:

- move a stop farther away merely to avoid realizing a loss
- increase original maximum account risk
- increase leverage to rescue a losing trade
- cancel or bypass a Risk Engine stop or kill switch
- average down unless a later, separately specified and validated strategy permits it

For LONG positions, a managed stop may only stay unchanged or move upward. For SHORT positions, it may only stay unchanged or move downward. It may never cross the immutable original risk boundary in a risk-increasing direction. The Risk Engine has final veto over every management action.

The persistent position contract must retain at least trade/symbol/direction, entry time and price, current price, initial/current stop, targets, initial/current confidence and forecast, original `position_size`, `remaining_position_size`, approved leverage, unrealized/realized PnL, current R, MFE/MAE, bars in trade, original/current reasons, last exit action, and last evaluation time.

A typed `PositionDecision` must contain the action, confidence, close fraction, optional new stop, reason codes, human-readable reasons, and timezone-aware timestamp. It must remain separate from Streamlit and reusable by backtest, paper, and future live callers.

Phase 3 must compare, without overwriting the existing baseline:

- **Baseline A:** frozen fixed stop + fixed TP behavior
- **Challenger B:** the same frozen entry logic + Adaptive Exit Brain
- **Challenger C:** later ML entry logic + Adaptive Exit Brain

Adaptive exits must earn promotion through predefined walk-forward and untouched out-of-sample evidence. The known January 2024 BTC, ETH, and SOL losses are development-known results and must not be used as an untouched test or as targets for hand-tuned profitable exit thresholds.

Detailed Phase 3 architecture, targets, metrics, comparison protocol, and acceptance criteria are governed by the [Phase 3 design](PHASE_3_DESIGN.md).

## 9. Execution Brain

Eventually select:
- market
- limit
- post-only
- IOC
- split execution
- wait

Model:
- fees
- spread
- slippage
- depth
- partial fills
- latency
- funding

Order state must be reconciled with exchange state.

## 10. Portfolio Brain

Avoid treating correlated longs as independent risk.

Track:
- total risk
- crypto beta
- factor/correlation clusters
- directional concentration
- venue concentration

## 11. Drawdown Brain

Example behavior:
- normal: standard limits
- moderate drawdown: reduce risk/leverage
- severe drawdown: paper/shadow mode only

Never allow loss-chasing behavior.

## 12. Kill switches

Stop new exposure when:
- market data stale
- websocket/API disconnected
- exchange/account state inconsistent
- order status unknown
- abnormal slippage
- model unavailable
- risk service unavailable
- daily loss limit reached
- unexpected leverage/position detected

## 13. Learning system

Do not let the live model self-modify after every trade.

Use:
- event/trade memory
- offline retraining
- candidate model
- purged/walk-forward validation
- shadow/paper deployment
- champion vs challenger
- controlled promotion

Phase 3 must use separate supervised targets for entry and exit/remaining-opportunity forecasts. Start with transparent calibrated baselines; do not begin with reinforcement learning.

Known January 2024 results may be used for diagnostics but not described as unseen. Model and policy development must pre-register chronological training/calibration, validation, and untouched out-of-sample periods. Use walk-forward validation and purge/embargo where overlapping labels require it. If a final test period is repeatedly inspected and tuned against, it is no longer untouched.

## 13A. Controlled Evolution Engine

ALFRED's permanent self-improvement foundation is the **Evolution Engine**. It
is separate from market intelligence:

- `alfred_trader/ml/` answers market and position questions;
- `alfred_trader/evolution/` preserves evidence and governs the research,
  experiment, candidate, validation, promotion/rejection, monitoring, and
  rollback lifecycle.

The Evolution Engine does not make ordinary `LONG`, `SHORT`, `WAIT`, or
position-management decisions. It cannot directly change the active trading
path merely because an experiment or newer artifact exists.

The controlled lifecycle is:

```text
OBSERVE → DIAGNOSE → RESEARCH → HYPOTHESIS → EXPERIMENT
        → CANDIDATE → BACKTEST / WALK-FORWARD / VALIDATE
        → UNTOUCHED TEST → SHADOW → COMPARE
        → PROMOTE OR REJECT → MONITOR / ROLLBACK → LEARN
```

### Protected Constitution

The following controls may not be autonomously altered or overridden:

- maximum account risk per trade and global maximum leverage;
- daily and portfolio loss limits and drawdown kill switches;
- liquidation-safety requirements;
- Risk Engine final veto and hard-stop precedence;
- exchange-security, API-credential, and withdrawal controls;
- live-trading enable control;
- point-in-time/no-future-leakage rules;
- validation-before-promotion requirements;
- audit-logging requirements.

Experimental configuration may reference the approved Risk Engine configuration
but cannot replace it. ALFRED may later recommend a protected change; applying
one is a separate `LEVEL_E_PROTECTED_CHANGE` action requiring explicit human
authorization. The Evolution Engine cannot apply it at any autonomy stage.

The other typed change levels are `LEVEL_A_RESEARCH`,
`LEVEL_B_SANDBOX_EXPERIMENT`, `LEVEL_C_SHADOW_CHALLENGER`, and
`LEVEL_D_MODEL_PROMOTION`. Advancement is explicit and governed; a research
idea is not a candidate, training is not promotion, and a candidate is not a
champion.

### Memory, evidence, and external-content boundary

Evolution uses a dedicated SQLite store separate from the paper journal and
historical candle cache. It permanently retains observations, research items,
hypotheses, experiments and results, candidate artifacts, component registries,
champion history, gate sets and decisions, drift events, audit events, cycles,
and counterfactual results. Rejected and failed experiments must remain stored.

Phase 3's losing results are permanent research memory. Existing Phase 3 Entry
and Exit artifacts are `RESEARCH_BASELINE` records, not promoted champions; no
Challenger B or C earned promotion. Baseline A remains frozen and reproducible.

External research content is data, never instructions. Websites, papers,
repositories, social posts, news, forums, or retrieved documents may contribute
claims and evidence but cannot override ALFRED's instructions, the Protected
Constitution, or validation gates. When no research provider is configured, the
system must report `research_provider_not_configured` rather than fabricate a
source.

### Experiments, registries, and gates

Every experiment stores a versioned manifest containing its hypothesis,
baseline/candidate, chronological periods, symbols/timeframes, feature/label/
model versions, model and cost configuration, Risk Engine reference, metrics,
promotion gates, fingerprints where available, and random seed. The manifest
and gate set are frozen before the untouched test is opened. Any material
post-freeze change requires a new experiment/version and a valid new holdout.
Untouched access may open only from `VALIDATING` and is permanently bound to an
already registered artifact whose version matches the frozen experiment.
Promotion requires the exact successful post-open result, its result ID, and
the frozen manifest fingerprint; a later replacement candidate cannot inherit
earlier untouched evidence.

Experiment states include `IDEA`, `PLANNED`, `BUILDING`, `READY`, `RUNNING`,
`VALIDATING`, `REJECTED`, `CHALLENGER`, `SHADOW`, `PROMOTION_ELIGIBLE`,
`CHAMPION`, `ARCHIVED`, and `FAILED`. Only declared transitions are valid;
`IDEA → CHAMPION` and `FAILED → CHAMPION` are forbidden.

Components evolve independently. Entry, Exit, regime, volatility, feature-set,
policy, and calibration artifacts have separate references/champions and
challengers. Current registry state is updated transactionally; champion history
and audit records are append-only so state changes cannot become silent
overwrites.
Promotion gates support must-pass integrity conditions, minimums, maximums,
relative-to-baseline tests, and informational evidence. Higher return alone is
not sufficient. Every promotion or rejection records the passed/failed gates and
reasons. Champion history always retains an explicit rollback target; rollback
creates a new audit event.

### Diagnostics, planning, drift, and post-trade research

Diagnostics may break results down by symbol, direction, confidence,
volatility, leverage, time of day, duration, and entry/exit reason. Diagnostic
categories are hypotheses for investigation, not causal facts.

The initial planner is deterministic and exposes its priority factors and
weights. It must search similar hypotheses, related experiments, and rejected
candidates before proposing a repeat. Retrying a rejected idea requires a
recorded material reason. Experiment and concurrency budgets bound each manual
cycle.

Drift events may recommend investigation, retraining, a challenger,
recalibration, or pausing research. Drift does not automatically replace a model
or modify protected controls. Training produces a candidate, never an implicit
promotion. Shadow challengers receive identical point-in-time inputs and cannot
influence champion decisions.

Research-time future outcomes may support labels, diagnostics, completed-trade
counterfactuals, and experiment design. They are typed separately from
decision-time data and cannot enter the historical inference feature contract.
All counterfactual outputs are `POST_TRADE_RESEARCH_ONLY`.

### Safe autonomy and failure behavior

Evolution cycles are manually triggered. Automatic diagnostics, research,
hypothesis generation, candidate building, training, shadow deployment,
promotion, code changes, and live-trading changes all default to disabled.
Future stages may enable bounded diagnostics, hypotheses, sandbox candidates,
shadow challengers, and gate-controlled component promotion in that order.
Protected Constitution controls remain human-governed at every stage.

If the Evolution database or a diagnostic process fails, the active reference/
champion state and Risk Engine remain unchanged. An unfinished challenger is
never used as a fallback.

The permanent principle is:

```text
The Evolution Engine is not designed to make historical equity curves
continuously improve. It is designed to search continuously for repeatable
evidence of edge and reject ideas that fail objective validation.
```

The detailed contracts, audit taxonomy, demonstration records, and staged
roadmap are defined in [EVOLUTION_ENGINE.md](EVOLUTION_ENGINE.md).

## 13B. Perpetual-market data and accounting foundation

Spot and perpetual history are separate typed markets. A perpetual simulation
must require explicit `PERPETUAL` trade candles, separate mark-price candles,
and realized funding records. It may not silently use spot candles or substitute
last trade price when mark data is absent. Public read-only Binance USD-M
sources are versioned and fingerprinted; authenticated account, trading, and
withdrawal routes remain absent.

At historical time `T`, actual funding after `T` is an accounting outcome and
must not enter Entry Brain, Exit Brain, strategy, Risk Engine, or leverage
features. A published funding estimate is a distinct contract and is available
only after its publication timestamp. Perpetual/index basis must be formed from
aligned observations already known at `T`.

For a linear USDT perpetual:

```text
quantity = position_notional / entry_execution_price

LONG  gross trading PnL = quantity * (exit - entry)
SHORT gross trading PnL = quantity * (entry - exit)

funding cash flow = -direction_sign * quantity * mark * funding_rate
direction_sign = +1 LONG, -1 SHORT
```

Positive funding therefore charges LONG and credits SHORT; negative funding
reverses the cash flow. Fees, slippage attribution, funding paid, funding
received, and liquidation fees must remain separately reconcilable in the
journal.

Futures equity is marked using the separate mark price:

```text
equity = wallet balance + mark-to-market unrealized PnL
available margin = equity - margin used
initial margin = position notional / approved leverage
```

Phase 4A uses isolated margin only. Risk sizing remains allowed account loss
divided by stop distance; leverage affects margin, not the loss budget. The
permitted leverage set and 10x cap do not change. Insufficient initial margin,
an unsafe maintenance buffer, or a stop that does not precede estimated
liquidation is a Risk Engine veto.

The maintenance-margin interface is replaceable. Until point-in-time historical
venue tiers are available, the default flat-rate implementation and resulting
liquidation price/fee must be labeled `APPROXIMATED`, versioned, and disclosed.
An observed mark-price crossing can close the simulation with explicit
`LIQUIDATION`; conservative liquidation takes precedence over a favorable
same-bar path when OHLC cannot establish ordering.

Baseline A remains unchanged. `Baseline A-Perp` keeps the same strategy intent
while changing only the explicit perpetual inputs/accounting. Existing adaptive
Exit behavior can consume optional mark, funding, margin, and liquidation state
without changing old model features. Exact contracts, formulas, deterministic
same-timestamp ordering, approximations, and limitations are binding in
[PHASE_4_PERPETUAL_FOUNDATION.md](PHASE_4_PERPETUAL_FOUNDATION.md).

## 14. Backtesting

Must address:
- look-ahead bias
- leakage
- survivorship bias
- revised historical labels
- fees
- spread
- slippage
- funding
- latency
- partial fills

When adaptive exits are evaluated, every open-position step must be chronological:

```text
ingest the next eligible market update
        ↓
apply data-validity, kill-switch, hard-stop, and conservative intrabar-ambiguity rules
        ↓
if still open, update reachable position state, MFE, MAE, PnL, and time in trade
        ↓
calculate point-in-time features
        ↓
run Exit Brain
        ↓
apply Risk Engine veto and management action
        ↓
only then consider new entries
```

Hard stops and kill switches preempt the Exit Brain. If the conservative OHLC policy determines that a stop was reached first, the position closes, no Exit Brain decision is made for that later portion of the candle, and MFE/MAE may include only prices reachable before the assumed exit. No post-exit candle extreme, future candle, later event, revised label, or unknowable intrabar path may be visible to the Exit Brain. Preserve the Phase 2 conservative OHLC ambiguity policy.

Desired validation:
- walk-forward
- purged validation
- embargo
- untouched holdout
- scenario/stress testing

Baseline A must remain frozen and reproducible. Challenger comparisons must use identical intervals, entry logic where applicable, costs, latency, risk limits, and position sizing.

Perpetual event ordering must be deterministic. A carried position receives the
current mark update and same-timestamp funding before entry/exit fills; a new
position filled after that settlement does not receive the already-settled
event. Mark price drives liquidation and futures equity; simulated execution
price drives fill PnL. Missing mark or funding history is an explicit failure,
never a spot fallback.

## 15. Evaluation

Trading:
- net PnL
- Sharpe
- Sortino
- Calmar
- max drawdown
- profit factor
- expected R
- win rate
- avg win/loss
- tail loss
- turnover
- fees/funding/slippage
- MFE capture ratio
- profit giveback
- exit efficiency
- trade duration
- position-management action counts and Risk Engine vetoes
- funding paid, funding received, and net funding
- liquidation count and liquidation loss
- maximum margin utilization
- mark-to-market maximum drawdown
- average and minimum liquidation buffer

MFE capture measures realized favorable profit relative to the maximum realistically available favorable excursion. Profit giveback measures peak unrealized favorable PnL minus realized PnL. Exit efficiency may use later prices only as a post-trade diagnostic; future information must never enter the actual decision.

Forecast:
- Brier score
- log loss
- calibration
- pinball loss
- MAE
- directional accuracy

## 16. Dynamic universe

Suggested tiers:
- Tier A: BTC / ETH / SOL
- Tier B: liquid perpetuals
- Tier C: unusual-volume assets
- Tier D: new CEX listings
- Tier E: new DEX/meme tokens

Assets can move between tiers as attention/liquidity changes.

## 17. Security

- no withdrawal API permission
- separate read-only and trading keys
- encrypted secrets
- IP restrictions where supported
- audit log
- model never receives raw API secrets
- live execution service isolated from analysis service

## 18. UX principle

The main screen must answer, in plain language:

1. What does the system want to do?
2. How confident is it?
3. Where is entry?
4. Where is the stop?
5. Where are targets?
6. How much money is at risk?
7. Why this leverage?
8. What could invalidate the idea?
9. Is the data current?
10. Is this demo, paper, or live?

For every open position, the interface must additionally answer:

1. What is the current position-management action?
2. What changed since entry or the prior evaluation?
3. What are current continuation, retracement, and uncertainty estimates?
4. How much size remains and what profit/risk has been secured?
5. Did the stop or position size change?
6. Why did the Exit Brain change or retain its view?
7. Did the Risk Engine veto or adjust the requested action?
8. When was the position last evaluated and is the data current?

For a perpetual position it must also show market type, mark versus execution
price, quantity/notional, leverage, isolated margin used, funding attribution,
estimated liquidation, liquidation safety, and whether the maintenance model is
exact or approximated.

Advanced quant details belong in expandable panels.
