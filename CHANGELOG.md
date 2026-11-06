# Changelog

This file records user-visible and research-infrastructure changes. Historical
results and immutable experiment artifacts are not rewritten when a release is
cut.

Current repository release: `v0.5.1`

Next planned release: not scheduled

## [Unreleased] - GIT-006 release artifact consumer fix

- Consume the same-run `public-test-result-* / public-ci-result.json` contract
  instead of the removed text summary; bind exact run, attempt, commit and bytes
  to outputs emitted only after authenticated full CI succeeds.
- Fail closed on missing, stale, malformed, altered or wrong-origin artifacts;
  revalidate authenticated Window 2 evidence before release creation. Exercise the
  read-only consumer in normal PR CI without triggering a tag or release.
- Preserve the v1 test manifest and add the versioned v2 release regression
  partition. Runtime NOT_GRANTED; PR Draft; no merge, deployment or V2 activation.

## [Unreleased] - GIT-005 authenticated CI completion

- Add the versioned `git005-test-partition-v1` exact test-ID contract. Run every
  fixture-independent test in normal CI and explicitly require the two original
  confidential Window 2 tests from the existing trusted local verifier.
- Bind both results to the same clean commit SHA/tree and require a pinned-author
  GitHub status plus digest-bound commit-comment attestation before the full gate
  can pass. Public test success never substitutes for confidential verification.
- Keep private inputs and raw evidence local, normal CI read-only, PR #1 Draft,
  Runtime NOT_GRANTED, V2 inactive and ADIM252 paused. No merge or deployment.

## [Unreleased] — GIT-004E local integration closeout

- Reuse the reviewed source candidate, exact two-template policy and separate
  Phase 8 test fix; no business module, risk control or old assertion is changed.
- Document exact-tree local verification and a fail-closed, private-data-safe
  CI/PR review plan. GitHub CI remains NOT_RUN and clean hosted provisioning
  remains BLOCKED; local results do not authorize publication or merge.
- Runtime NOT_GRANTED, V2 inactive, ADIM252 paused. No remote resource, push, PR,
  merge, tag, release, deployment or live trading is performed.

## [Unreleased] — GIT-004B final local preparation

- Reused the 81-file source candidate, separate Phase 8 fix and authentic pinned
  Window 2 input. No historical test assertion or evidence row is weakened.
- Applied the founder-approved two-template classification scope locally only.
- Added CI preflight for the exact private snapshot and a zero-skip/zero-failure
  complete-suite gate. No automatic private-data download/upload, secret, fixture
  encoding, synthetic historical replacement or publication exception is added.
- Clean hosted CI remains blocked until a separately approved safe fixture
  provisioning mechanism actually exists; local green tests are not hosted CI.

## [Unreleased] — Immutable legacy evidence classification

- Founder-approved `publication-immutable-legacy-evidence-v1`: classify
  exactly two existing service templates by original path/blob/raw SHA256/mode.
- Credential scans, frozen controls and default prototype/runtime denials remain
  unchanged. Only the narrow classification is approved; no general deployment,
  credential exception, live trading or runtime authorization is granted.

## [Unreleased] — Main source integration v1 (local candidate)

- Selected preserved pipeline, Phase 9 accounting, Phase 10 lifecycle/performance,
  read-only dashboard, Entry/provenance and offline Evolution research source
  with matching tests and docs; see `docs/MAIN_SOURCE_INTEGRATION_V1.md`.
- Decoupled spot JSON/path validation from deferred approval/execution workflows;
  added narrow validation regressions and an explicit Altair dependency.
- Preserved the separate Phase 8 fixture commit. No prototype publication,
  policy adoption, runtime activation, training or release authorization.

## [Unreleased] — Phase 9 implementation

- Added isolated baseline/challenger decision orchestration, immutable
  DecisionTrace persistence, restart-safe public-data shadow positions, and a
  read-only Shadow Trading / Decision Intelligence workspace.
- No real orders, authenticated endpoints, retraining, promotion, or Phase 10
  implementation was added.
- Runtime validation produced 12 immutable traces (6 baseline and 6
  challenger) with no opened shadow position; lifecycle behavior remains
  test-covered and was not forced by changing thresholds.

## [Unreleased] — Phase 10 implementation

- Added append-only Shadow Evidence Lab storage, outcome/counterfactual records,
  frozen evaluation windows, supervised health state, descriptive metrics, and
  factual Evolution Memory observations.
- No thresholds, models, risk controls, traces, or live-trading controls were
  changed.
- Runtime validation completed four cycles with 18 immutable traces and 18
  counterfactual outcome records, but opened no current-data shadow position.
  No trade was forced and no threshold, model, or risk rule was changed.

## [Unreleased] — Phase 6 implementation

- Added research-only on-chain and narrative contracts, public Bitcoin activity
  and fee adapters, DefiLlama TVL observations, Hacker News activity proxies,
  append-only evidence storage, snapshots, features, and event studies.
- Added the read-only On-chain & Narrative Streamlit workspace. No wallet
  ownership, trading signal, model training, or autonomous promotion is added.
- Added research-only Phase 7 new-token/pool discovery and scam/rug evidence
  contracts, public GeckoTerminal/Dexscreener adapters, snapshots, separate
  storage, and a Streamlit risk/provenance workspace. Unknown security evidence
  remains UNKNOWN; no token is labeled safe.
- Added research-only Phase 8 unified intelligence snapshots, deterministic
  regime dimensions, stale/unavailable handling, disagreement flags, regime
  hysteresis/transition history, descriptive regime evaluation, and a Unified
  Intelligence Streamlit workspace. No Entry/Exit/Risk behavior changed.

## [v0.5.1] - 2026-09-27

### Phase 5.1 - News Macro Source Reliability Hotfix

- Replaced the invalid Binance announcements RSS integration with the official
  public CMS listing endpoint.
- Added bounded current-year Treasury yield XML ingestion and public FRED
  SP500/NASDAQCOM/VIXCLS series.
- Added the DTWEXBGS broad trade-weighted USD series as an explicitly labeled
  proxy, never as ICE DXY.
- Kept BLS CPI and Employment Situation feeds explicit `UNAVAILABLE` when the
  public endpoint returns HTTP 403; no access controls or CAPTCHA were bypassed.
- Preserved all receipt-time point-in-time rules, raw evidence, provenance,
  fingerprints, and explicit source health states.

## [v0.4d.1] - 2026-09-27

### Phase 4D.1 - Collector Runtime Stability Hotfix

- Live bounded WebSocket capture now starts before bounded historical REST
  recovery, so stale backfills cannot indefinitely delay live evidence.
- Bounded recovery and Binance aggregate-trade 48-hour retention boundaries
  are enforced without claiming unavailable historical coverage.
- Startup is idempotent for immutable daily operational summaries.
- Depth snapshot timestamps are normalized to millisecond precision and the
  snapshot writer uses the validated event quality status.
- No archive evidence, operational summaries, or data gaps were deleted or
  rewritten; existing gaps remain durable research evidence.

## [v0.4d] - 2026-09-26

### Phase 4D - Always-On Collector Operations

- Added a persistent service runner around the unchanged Phase 4C collector,
  with explicit lifecycle states, identity-safe cooperative stopping, bounded
  exponential restart backoff, crash-loop failure, host-offline gaps, rotating
  structured logs, telemetry, disk guard, and archive-growth projections.
- Added durable deduplicated local alerts plus an optional sanitized generic
  webhook. Cooldowns count repeated events without alert storms; escalation,
  recovery, and reopened incidents remain visible. Webhook failures cannot stop
  collection and no external credential is required.
- Added daily operational summaries and the separate frozen
  `collector-reliability-v1` gate. Future derivatives ML requires both process
  reliability and `derivatives-readiness-v2-source-cadence`; passing either
  gate starts no training or promotion.
- Added repository-relative Windows start/stop/status/health helpers, public
  REST/WebSocket self-test, supervised-service visibility in Streamlit, and a
  manual Task Scheduler runbook. No scheduled task or Windows service is
  installed automatically.
- Preserved the frozen Phase 3/4A/4B results, immutable Phase 4C archive
  evidence, Protected Constitution, public-only Binance boundary, and disabled
  real-money trading. Phase 5 was not started.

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
