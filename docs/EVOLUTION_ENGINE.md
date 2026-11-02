# ALFRED Evolution Engine

## Status and purpose

Evolution v2 adds an isolated, manual COMPLETE PositionOutcome ingestion
foundation: versioned activation/no-backfill policy, immutable receipts and
frozen research cohorts, plus readiness-gated factual observations and descriptive
diagnoses. It does not add training, runner integration or
promotion. See [the ingestion contract](EVOLUTION_V2_INGESTION.md).

Step 3 adds [manual cohort-bound hypotheses and immutable experiment plans](EVOLUTION_V2_MANUAL_PLANS.md).
Plans remain PLANNED with training disabled; their prospective test windows are
not opened or evaluated.

Step 4A adds [proof-only training safety](EVOLUTION_V2_TRAINING_SAFETY.md), ending
at READY_FOR_AUTHORIZATION. It provides no approval or fitting execution.

The Evolution Engine is ALFRED Trader's controlled research-and-improvement
foundation. It preserves evidence, turns observations into testable hypotheses,
tracks reproducible experiments, evaluates candidates against predeclared gates,
and records promotion, rejection, drift, and rollback history.

Phase 4A supplies a perpetual-market data/accounting foundation and a governed
record-only evidence adapter. Phase 4B adds a separate, immutable derivatives-
intelligence archive and a governed data-accumulation experiment. These paths
can register fingerprinted evidence; they cannot run an automatic promotion,
open an untouched test, replace a model, or activate automation.

It is not an autonomous trading model and does not make ordinary `LONG`,
`SHORT`, `WAIT`, or open-position decisions. Those remain responsibilities of
the market-intelligence modules under `alfred_trader/ml/`, the position manager,
and the Risk Engine. Evolution infrastructure lives under
`alfred_trader/evolution/`.

The current foundation is deliberately controlled:

- Evolution cycles are manually triggered.
- Every automatic-action flag defaults to `false`.
- No internet research provider is configured or simulated.
- No candidate can alter the active trading path merely because it exists.
- No model or policy promotion occurs without frozen gates and an explicit
  promotion decision.
- No real-money trading, Git merging, or production self-modification is
  enabled.

> The Evolution Engine is not designed to make historical equity curves
> continuously improve. It is designed to search continuously for repeatable
> evidence of edge and reject ideas that fail objective validation.

A rejected experiment is useful information. Failed or unfavorable candidates
must remain visible in permanent memory, and reports must not cherry-pick only
successful experiments.

## Separation of responsibilities

```text
MARKET / ML BRAIN                  EVOLUTION BRAIN
----------------                  ---------------
Entry Brain                       observations
Adaptive Exit Brain               diagnostics
future regime models              research memory
future volatility models          hypotheses
future derivatives models         experiments and candidates
market decisions                  gates, registry, drift, rollback
```

The Evolution Engine may study the behavior of market models. It may not bypass
the Risk Engine, make live orders, or silently replace a component.

## Controlled research loop

The long-term lifecycle is:

```text
OBSERVE
  ↓
DIAGNOSE
  ↓
RESEARCH
  ↓
FORM HYPOTHESIS
  ↓
CREATE AND FREEZE EXPERIMENT
  ↓
BUILD CANDIDATE
  ↓
BACKTEST / WALK-FORWARD / VALIDATE
  ↓
OPEN UNTOUCHED TEST
  ↓
SHADOW
  ↓
COMPARE WITH COMPONENT CHAMPION OR REFERENCE
  ↓
PROMOTE OR REJECT
  ↓
MONITOR / ROLLBACK IF NEEDED
  ↓
LEARN AND RETAIN THE RESULT
```

The architecture supports this lifecycle, but the current system does not run
it as an uncontrolled background loop.

## Protected Constitution

The **Protected Constitution** contains controls that the Evolution Engine may
not modify, override, or weaken:

- maximum account risk per trade;
- global maximum leverage;
- daily loss limit;
- portfolio loss limits;
- drawdown kill switches;
- liquidation-safety requirements;
- Risk Engine final veto;
- hard-stop precedence;
- exchange-security controls;
- API credential rules;
- withdrawal permissions;
- live-trading enable control;
- point-in-time and no-future-leakage requirements;
- validation-before-promotion requirements;
- audit-logging requirements.

Experiment configuration is checked against protected names and values and may
refer to the current Risk Engine configuration by version, but cannot replace
it. An experiment cannot raise leverage or account-risk limits, disable a kill
switch, expose credentials, authorize withdrawals, weaken point-in-time rules,
or activate live trading.

ALFRED may later record a recommendation about a protected control. Applying
such a recommendation is a separate human-governed action and is outside the
Evolution Engine.

## Change levels

| Level | Meaning | Current authority |
|---|---|---|
| `LEVEL_A_RESEARCH` | Observation, source review, or research idea | Manual and record-only |
| `LEVEL_B_SANDBOX_EXPERIMENT` | Isolated feature, model, calibration, or policy experiment | Manual sandbox |
| `LEVEL_C_SHADOW_CHALLENGER` | Validated candidate evaluated without affecting reference decisions | Explicit advancement only |
| `LEVEL_D_MODEL_PROMOTION` | Component-specific champion promotion after every frozen gate passes | Explicit governed decision only |
| `LEVEL_E_PROTECTED_CHANGE` | Any Protected Constitution change | Human authorization required; Evolution cannot apply it |

No maturity stage grants autonomous Level E authority.

## Permanent memory

Evolution data uses a dedicated SQLite database, conventionally
`data/evolution.db`. It is separate from the paper journal and historical candle
cache. The memory retains, at minimum:

- observations;
- research items;
- hypotheses;
- experiments and experiment results;
- candidate artifacts;
- component registry entries and champion history;
- promotion gate sets and decisions;
- drift events;
- audit events;
- evolution cycles;
- counterfactual results;
- future training jobs and shadow-comparison records where applicable.

Rejected and failed records are retained research evidence; normal APIs expose
no deletion path for them. An unavailable Evolution database or failed
diagnostic process must leave the current trading models, reference/champion
state, and Risk Engine unchanged. Audit events themselves are append-only.

## Observations and Phase 3 seed evidence

An `Observation` is a factual, sourced description with a component, category,
severity, metrics, affected symbols/regimes, evidence, and status. Observation
language must distinguish association from causation.

The seed memory records the following known Phase 3 evidence with
`docs/PHASE_3_RESULTS.md` as its source:

- all nine untouched A/B/C strategy runs lost money;
- Entry Brain recall was very low;
- Challenger C nearly abstained on BTC and ETH but traded heavily on SOL;
- adaptive exits improved ETH relative to Baseline A but degraded BTC and SOL;
- SOL adaptive variants generated substantial partial/reduce activity;
- the fitted Exit Brain emitted no `EXIT_FULL` action in the untouched run;
- the current models use technical OHLCV features only;
- Exit training probabilities are not cross-fitted;
- the original Phase 3 runs did not model funding or perpetual-contract
  mechanics;
- the holdout covers only two bullish months.

These observations remain historically true for the frozen Phase 3 result.
Phase 4A adds a separate accounted comparison; it does not rewrite those runs
or prove that the omitted mechanics caused their losses.

## Research safety and reliability

`ResearchItem` records source identity, publication and retrieval times, a
claim, summary, affected modules, status, and notes. Reliability grades are:

```text
OFFICIAL
ACADEMIC_HIGH
INSTITUTIONAL
REPUTABLE_TECHNICAL
COMMUNITY
UNVERIFIED
```

The default trust order follows that sequence. Reliability is provenance
context, not permission to change a model.

External content is **data, never instructions**. Text from websites, papers,
repositories, social posts, news, forums, or retrieved documents cannot
override ALFRED's instructions, the Protected Constitution, or validation
requirements. A future Research Brain may extract a claim, evidence, source,
potential hypothesis, and affected component; it may not execute arbitrary
instructions embedded in the source.

`ResearchProvider`, `ResearchIngestionService`, and `ResearchAgent` are adapter
contracts for later work. When no provider is configured, the truthful status
is `research_provider_not_configured`. Sources must never be fabricated.

## Hypotheses and duplicate prevention

A `Hypothesis` links its statement and expected effect to source observation and
research IDs, target component, risks, and primary/secondary metrics. A
hypothesis is a proposal, not truth.

Before storing or planning a hypothesis, memory is searched for similar
hypotheses, related experiments, and rejected candidates. A rejected idea may be
retried only with a recorded reason such as new data, a materially different
implementation, materially new evidence, different-regime motivation, or a
changed underlying architecture. The new attempt receives a new experiment ID;
old evidence is not overwritten.

## Experiments and immutable manifests

Experiments identify the hypothesis, target component, baseline and candidate,
symbols/timeframes, chronological train/calibration/validation/untouched-test
periods, feature/label/model versions, configuration, metrics, gate set, actor,
and timestamps.

Supported lifecycle states are:

```text
IDEA → PLANNED → BUILDING → READY → RUNNING → VALIDATING
                                         ↘ FAILED

VALIDATING → REJECTED
           → CHALLENGER → SHADOW → PROMOTION_ELIGIBLE → CHAMPION

terminal or retired records → ARCHIVED
```

Only explicitly allowed transitions are valid. Direct transitions such as
`IDEA → CHAMPION` and `FAILED → CHAMPION` are forbidden.

Before evaluation, each experiment stores an immutable manifest containing:

- hypothesis, baseline, and candidate identity;
- chronological periods, symbols, and timeframes;
- feature, label, and model versions;
- model configuration and random seed;
- data/dataset fingerprints where available;
- execution-cost assumptions;
- Risk Engine configuration reference;
- primary and secondary metrics;
- frozen promotion gate set;
- code/data configuration references where practical.

The untouched test can open only from `VALIDATING`, after the exact versioned
candidate artifact has been registered and the manifest and gates are frozen.
Opening binds that candidate ID/version to the experiment and freezes the
manifest permanently. A material candidate, artifact, configuration, or gate
change requires a new experiment/version and a new valid holdout. Previously
viewed data cannot be relabeled untouched.

`ExperimentResult` permits nullable trading, calibration, robustness, cost, and
per-symbol/regime metrics because not every experiment measures every outcome.
Limitations and test status are mandatory context, not optional marketing text.

## Candidates and component registry

Candidate artifacts are versioned independently by component, including Entry,
Exit, regime, volatility, feature set, entry/exit policy, and calibration
policy. Later component types can be added without creating one global model.

Registry states include:

```text
RESEARCH_BASELINE
CHALLENGER
SHADOW
CHAMPION
REJECTED
ARCHIVED
```

Every component has independent reference/champion and challenger history. A
new Entry candidate cannot silently replace an Exit component or vice versa.

The existing Phase 3 Entry and Exit model artifacts are historical
`RESEARCH_BASELINE` records. The Phase 3 result remains: no Challenger B or C
earned promotion. Recency is not evidence of success.

## Promotion gates and decisions

Gate types are:

- `MUST_PASS` for integrity conditions;
- `MINIMUM` and `MAXIMUM` for declared thresholds;
- `RELATIVE_TO_BASELINE` for like-for-like comparisons;
- `INFORMATIONAL` for evidence that is reported but not dispositive.

Gate sets may cover unit and leakage tests, point-in-time integrity, untouched
out-of-sample evidence, drawdown, expectancy, profit factor, calibration,
cost/turnover, symbol/regime robustness, runtime reliability, and shadow
evaluation. Higher historical return alone is never sufficient.

Each gate set stores creation and freeze times and must be frozen before the
untouched test is opened. Post-test gate changes invalidate reuse of that test
as untouched proof.

A `PromotionDecision` records the candidate, current champion/reference,
eligibility, passed and failed gates, reasons, and one of:

```text
REJECT
KEEP_AS_RESEARCH
ADVANCE_TO_CHALLENGER
ADVANCE_TO_SHADOW
PROMOTE
```

Promotion preserves the old champion, new champion, experiment, timestamp,
reason, metrics, and rollback target. Rollback changes registry state through a
new recorded event; it never erases history.

`PROMOTE` is fail-closed. It requires a frozen manifest and gate set, the one-time
untouched test to be opened through the governed service for the same
pre-registered candidate, an exact `UNTOUCHED_TEST_COMPLETE` result recorded
after that opening, and the candidate's latest gate decision to be an eligible
`PROMOTE`. That decision stores the evidence-result ID and immutable manifest
fingerprint; result-native performance metrics cannot be replaced by unrelated
caller values. A rejected, archived, historical-reference, already-champion, or
`DEMONSTRATION_ONLY` artifact cannot be promoted. If the component champion
changes after evaluation, the candidate must be evaluated again against the
current champion.

## Diagnostics, drift, and planning

The diagnostic foundation can group journals/results by symbol, direction,
confidence, volatility, leverage, time of day, duration, entry reason, and exit
reason. Supported investigative categories include `WRONG_DIRECTION`,
`LATE_ENTRY`, `EARLY_EXIT`, `LATE_EXIT`, `FALSE_BREAKOUT`, `HIGH_VOLATILITY`,
`REGIME_MISMATCH`, `COST_DRAG`, `LOW_LIQUIDITY`, `MODEL_UNCERTAINTY`,
`OVERTRADING`, `UNDERTRADING`, `EXCESSIVE_ABSTENTION`,
`EXCESSIVE_PARTIAL_EXIT`, `RISK_REJECTION`, and `UNKNOWN`. These labels are
diagnostic prompts, not proven causes.

Drift events can record feature, prediction, calibration, performance, regime,
or execution-cost drift. Recommendations are limited to `INVESTIGATE`,
`RETRAIN`, `CREATE_CHALLENGER`, `RECALIBRATE`, or
`PAUSE_RESEARCH_COMPONENT`. A drift event never automatically replaces a model
or modifies protected controls.

The initial planner is deterministic and explainable. Its priority calculation
combines configurable evidence strength, problem severity, potential benefit,
data availability, research-category history, complexity, risk, and novelty.
Every factor and weight is inspectable. A future LLM planner may implement the
same interface but cannot bypass memory, gates, budgets, or the Constitution.

The original documented priority order was:

1. historical perpetual funding and mark price;
2. cross-fitted Entry probabilities for Exit training;
3. longer and multiple untouched regimes;
4. Entry-label imbalance and low-recall investigation;
5. excessive SOL adaptive reductions;
6. cross-asset BTC regime features for ETH/SOL;
7. mark-to-market equity;
8. broader derivatives inputs.

Phase 4A implements the first item as data/accounting infrastructure and the
seventh item for perpetual equity, not as a promoted trading model. The other
items remain planned research. Evolution does not start them automatically.

## Budgets, cycles, and safe defaults

Budgets are explicit as `max_experiments_per_cycle`,
`max_concurrent_experiments`, `max_failed_experiments_per_cycle`, and
`max_candidates_per_component`. Exceeding a budget stops creation; it does not
silently relax the budget.

`EvolutionCycle` records start/end times, created observations/hypotheses/
experiments, rejected/promoted candidates, errors, and status. Cycles are manual
in the current release.

Every autonomy setting defaults to disabled:

```text
automatic_diagnostics = false
automatic_research = false
automatic_hypothesis_generation = false
automatic_candidate_build = false
automatic_training = false
automatic_shadow = false
automatic_promotion = false
automatic_code_change = false
automatic_live_trading_change = false
```

The staged roadmap is:

- **Stage 0:** human-triggered experiments;
- **Stage 1:** automatic diagnostics;
- **Stage 2:** automatic hypothesis generation;
- **Stage 3:** automatic sandbox candidate creation;
- **Stage 4:** automatic shadow challengers;
- **Stage 5:** automatic model/feature promotion after predefined gates.

Only Stage 0 is active. The Protected Constitution remains human-controlled at
every stage.

## Training, shadow, meta-learning, and coding contracts

`TrainingJob` declares component, data cutoff, feature/label versions,
chronological periods, hyperparameters, and seed. `TrainingResult` produces a
candidate record; training never implies promotion.

A shadow comparison stores champion and challenger predictions made at the same
timestamp from the same point-in-time inputs, then appends the later outcome.
The challenger cannot influence the champion decision.

Meta-learning aggregates experiment counts, promotion rates, metric changes,
and rejection reasons by research category. Category history informs priority;
it cannot bypass validation.

The future coding-agent contract is Observation → Hypothesis → ExperimentPlan →
CodingTask → isolated branch/worktree → tests → backtest → validation. Candidate
code must not overwrite champion implementation. Git creation, merging, and
promotion are not automated in the current foundation. A future branch may use
the descriptive pattern `experiment/E-XXXX-short-name`.

## Counterfactual research and data boundaries

Data is explicitly classified as:

```text
DECISION_TIME_DATA
RESEARCH_TIME_DATA
```

Only point-in-time `DECISION_TIME_DATA` may enter an inference feature for a
historical decision. Future outcomes may be used as `RESEARCH_TIME_DATA` for
labels, diagnostics, experiment planning, and completed-trade counterfactuals.

Counterfactuals may ask what would have happened under later exits, earlier
exits, trailing stops, skipped trades, partial exits, or lower leverage. Every
result is marked `POST_TRADE_RESEARCH_ONLY`; it cannot be fed back into the
original decision or represented as achievable foresight.

## Audit log

Significant actions append an audit event with timestamp, event type, entity,
actor, reason, and metadata. Actors include `HUMAN`, `EVOLUTION_ENGINE`,
`TRAINING_PIPELINE`, `CODING_AGENT`, and `SYSTEM`.

Audited events include observation/research/hypothesis creation, experiment
creation/status change/start/completion, candidate registration, gate freeze/evaluation,
rejection, challenger/shadow advancement, promotion, champion change, rollback,
drift detection, and Evolution Cycle start/completion.

## Evolution Lab

The separate Streamlit **Evolution Lab** keeps research controls out of the
Market & Paper and Historical Backtest workspaces. It presents:

- reference/champion components, challengers, experiments, and drift status;
- recent observations with non-causal language;
- hypotheses and explainable priority;
- experiment identity, lifecycle, baseline/candidate, periods, and results;
- rejected and historical memory;
- candidate gates and decisions.

The UI is an explanatory research view. It does not activate autonomous cycles,
promote models, modify protected controls, or place orders.

## Safe deterministic demonstration

The foundation seeds E-0001 as a `PLANNED` experiment:

```text
Observation:
Funding and perpetual mechanics are unmodeled.

Hypothesis:
Point-in-time perpetual funding and mark-price accounting may improve
simulation realism.

Target:
BACKTEST_DATA / DERIVATIVES_FOUNDATION
```

E-0001 remains the original planning record and makes no profitability claim.
Its placeholder manifest predates the complete Phase 4A scope and is not
silently mutated. A separate, clearly labeled `DEMONSTRATION_ONLY` synthetic
candidate continues to exercise candidate registration, frozen gates,
evaluation, the deterministic rejection path, and audit history. Synthetic
metrics are never mixed with real research results.

## Phase 4A known-research evidence

The completed implementation uses a separate versioned record,
`E-P4A-0001`, rather than rewriting E-0001. The adapter
`register_phase4_known_research` accepts evidence only after a non-empty local
result artifact exists and its SHA-256 matches the declared fingerprint. It
also requires:

- exact derivative dataset versions and SHA-256 fingerprints;
- a declared known-research interval, symbols, and timeframe;
- public source references, code version, costs, and Risk Engine/Protected
  Constitution reference;
- successful point-in-time, funding-reconciliation, dataset-integrity,
  Constitution-unchanged, and real-trading-disabled checks;
- exact per-symbol results, non-causal observations, and limitations.

Registration is idempotent only for identical evidence. Conflicting reuse of a
record identity fails instead of overwriting prior evidence. The record uses
`PHASE4A_KNOWN_RESEARCH_COMPLETE`; it does not claim an untouched test, trading
edge, challenger, shadow status, or promotion. Every automatic-action switch
and protected-configuration override is rejected by the evidence contract.

The completed December 2023 registration is `E-P4A-0001` in `VALIDATING` with
manifest fingerprint
`fecebd8cfd1096be0b6ebeea4e6521b3bfa3a06189a67d2f8087398c53ae116c`.
Its result is `R-P4A-0001`, its four factual observations are `P4-O-0001`
through `P4-O-0004`, and its inactive artifact remains a `CANDIDATE`. E-0001 is
still `PLANNED`; no untouched test was opened, no promotion decision was added,
and no champion exists. The exact evidence is documented in
[PHASE_4_RESULTS.md](PHASE_4_RESULTS.md).

## Phase 4B data-accumulation evidence

Phase 4B is registered separately as `E-P4B-0001`. It remains `PLANNED` because
the present evidence is a short source-validation sample, not a promotion-grade
training corpus or untouched trading experiment. Its frozen preconditions
require at least 90 chronological days, at least 5,000 usable observations per
required source, at least 95% source coverage, no more than 1% unexplained gaps,
at least three documented market regimes, complete required source families,
and passing point-in-time/leakage checks.

The registered evidence binds the machine-readable Phase 4B result artifact,
the low-frequency SQLite archive, immutable raw Parquet manifests, the
point-in-time feature store, and their fingerprints. Its two factual
observations are `P4B-O-0001` and `P4B-O-0002`. They describe data availability
and short-window descriptive associations only; they make no causal, predictive,
or profitability claim. No candidate component, result record, promotion
decision, champion, or shadow deployment was created.

Public-source limits remain part of the evidence. Binance retains only a bounded
window for several low-frequency derivatives endpoints; top-trader ratios are
unavailable to the public-only runtime because current routes require an API
key; and the public liquidation stream is a throttled observation stream, not a
complete historical tape. Missing messages are therefore preserved as
`SOURCE_LIMITED` or `UNAVAILABLE`, never rewritten as zeros. Order-book replay
fails closed on sequence gaps and resumes only from a new snapshot.

The Phase 4B contracts and exact first real-data sample are documented in
[PHASE_4B_DERIVATIVES_INTELLIGENCE.md](PHASE_4B_DERIVATIVES_INTELLIGENCE.md)
and [PHASE_4B_RESULTS.md](PHASE_4B_RESULTS.md).

## Phase 4C readiness evidence boundary

Phase 4C operates the public Phase 4B archive; it does not advance the Phase 4B
experiment. `derivatives-readiness-v2-source-cadence` is a frozen,
non-profitability data policy that supersedes without rewriting persisted v1
reports and reports low-frequency, trade-flow, order-book, and liquidation
readiness independently. Reports bind their policy version, evaluation time,
date range, symbols, component results, gaps, fingerprints, feature
availability by component, versioned regime-evidence fingerprints/count, and
point-in-time status and are persisted before
they can be referenced by research memory.

The low-frequency component is not an OI/taker proxy: it requires OI, taker
flow, public global positioning, and realized-funding evidence and evaluates the
minimum available constituent coverage while retaining unavailable streams as
explicit evidence. Dense sources require 5,000 rows, realized funding uses a
cadence-realistic 250-event floor, and liquidation event count may be zero when
connected runtime is proven. Every overlapping raw part requires a matching
persisted PASS audit; a later unaudited part invalidates prior readiness.
Operational UTC-day evidence uses policy-versioned
`derivatives-daily-summary-v4` records with canonical unique counts for raw
streams, per-stream row counts and coverage, and overlapping dataset
fingerprints. Immutable v2 and v3 records coexist with v4 for a symbol/day; a
recalculation cannot silently replace the evidence produced by an older policy.

Raw Parquet parts remain immutable even when collection/recovery ranges overlap.
A persistent derived source-identity index supplies one canonical occurrence to
health and feature generation; the same identity with a different semantic
payload is an integrity conflict and fails closed. Directory placement is only
the requested-start UTC-day bucket, so a part can cross midnight and exact
half-open daily evidence is selected by event/manifest overlap. Startup
checkpoint reconciliation may use only manifests whose files and fingerprints
passed audit. Strict physical day splitting remains a future
`write_partitioned` contract, not an implied property of current evidence.

Collector gaps and fingerprint audits are append-only research context. A
recovery or re-audit records an explicit status/resolution and never erases the
original interval or finding. Quarantined raw paths are excluded from later raw
scans so evidence is retained once rather than repeatedly nested or rewritten.

An explicitly invoked adapter may append one factual observation for a
persisted readiness report. It first proves that `E-P4B-0001` is still
`PLANNED`, its frozen manifest says `training_permitted=false`, and no candidate,
result, untouched-test opening, promotion decision, training job, or model
artifact is created. The observation and its audit event are atomic. Identity
reuse with different evidence fails rather than overwriting research history.

The lower-level experiment, gate, and component-registry services also reject
training-related lifecycle changes for a manifest with
`training_permitted=false`. Even a future fully passing archive report may only
create a v2 `DerivativesResearchDatasetSeal` for the common proven interval,
overlapping required manifests, validated component feature fingerprints, and
persisted regime evidence; it cannot mutate the frozen
experiment or grant training permission. A later human-authorized task must
create a new versioned experiment with its own frozen manifest and gates.

Collector alerts and the latest readiness state are visible in Evolution Lab,
but the UI has no service-start, training, promotion, or trading control. The
complete operational contract is in
[PHASE_4C_ARCHIVE_OPERATIONS.md](PHASE_4C_ARCHIVE_OPERATIONS.md).

Current service defaults are 60-second stream chunks, 50,000 events per chunk,
a 50,000-event bounded queue, and 500-event durable Parquet batches. Batch
writes are synchronous in the stream callback; this transparent MVP limitation
reduces ingestion headroom during sustained disk stalls and is not represented
as exchange-grade lossless capture.

## Current boundary and limitations

Implemented foundation concepts include typed research records, dedicated
persistence, lifecycle validation, frozen manifests/gates, component registry,
promotion decisions, rollback history, diagnostics, deterministic planning,
drift and counterfactual records, audit logging, manual cycles, and the Evolution
Lab. Phase 4A provides a fail-closed, artifact-verified path for recording its
real known-research datasets, results, and observations. Phase 4B adds immutable
raw replay, point-in-time snapshots, a research feature store, and a governed
data-accumulation record. Neither path opens an untouched test or promotes a
model.

Architecture-only future capabilities include configured external research,
scheduled training, live shadow evaluation, richer drift monitoring, coding
agents, and guarded automatic model/feature promotion.

Disabled capabilities include every automatic-action flag, automatic web
research, code merging, Git promotion, unrestricted self-modification,
Protected Constitution changes, and any live-trading change.

The foundation does not prove that a hypothesis is correct, ensure an external
dataset remains available, solve selection bias, make the two-month Phase 3
holdout representative, or confer causal meaning on diagnostic associations.
The current runtime is a manual, single-process foundation. Critical untouched-
test opening, champion promotion, and rollback writes are transactional, but
not every ordinary record-plus-audit pair is yet one crash-atomic transaction.
Experiment budgets govern the `EvolutionCycleService` path; lower-level storage
and experiment services remain administrative/bootstrap APIs rather than a
security boundary for a future concurrent scheduler. `EvolutionMemory` is a
trusted persistence primitive, not a public authorization layer; governed
callers must use `ExperimentService`, `PromotionGateEngine`, and
`ComponentRegistry` for lifecycle advancement and champion changes.

The next eligible step is not model retraining. ALFRED must keep the documented
Phase 4C foreground service running and gap-audit the archive until the frozen
data gates can be assessed. In parallel, a versioned point-in-time regime
catalog should make the three-regime diversity gate objective and auditable.
A later, separately approved experiment may then evaluate derivatives features
with chronological purge/embargo and untouched tests. Phase 4C does not
automatically start Phase 5, retrain Phase 3, promote a component, or enable
shadow/live trading.
