# Phase 9 — Decision Orchestration + Live Shadow Trading

Phase 9 is a public-data, paper-only orchestration layer. It does not retrain,
promote, authenticate, sign, submit exchange orders, or modify the Entry Brain,
Exit Brain, Risk Engine, Phase 8 thresholds, or Protected Constitution.

## Tracks

- **Baseline** calls the existing Entry Brain and Risk Engine without Phase 8
  contextual filters.
- **Challenger** calls the same Entry Brain and Risk Engine, then applies a
  transparent context decision: `ALLOW`, `ABSTAIN`, `RISK_REDUCE`, or
  `CONTEXT_VETO`.

Raw model output, contextual output, risk output, and final shadow action are
stored separately. UNKNOWN/STALE inputs never become directional evidence.

## Persistence and safety

`alfred_trader/phase9/` stores immutable DecisionTrace records and restart-safe
shadow positions in a separate SQLite database. Trace identity is deterministic
for track, symbol, timestamp, and position, so replaying a cycle is idempotent.
Hypothetical positions use existing pure position updates; there is no execution
adapter or authenticated endpoint.

New evaluation JSON uses `phase9-position-evaluation-evidence-v1` in
`evidence_format_version`. Actual emergency, deferred, and immediate exit fills
persist exact `PositionApplication.closed_quantity`, `realized_pnl_delta`
(`PositionApplication.net_pnl`, already net of exit fee), and explicit execution
`fill_price`, including zero-cost fills. Proven non-fill actions (HOLD, stop
moves, rejected or queued exits) persist zero quantity/delta and no fill price.
Every new evaluation carries `regime` and the exact timezone-aware
`regime_as_of` from the intelligence regime snapshot, not the candle/fill time.
A snapshot available after a deferred fill is not regime-at-fill proof.

These are additive payload fields only: no table migration, historical backfill,
or rewriting of old evaluations. Legacy missing evidence remains missing.
Existing string-only regime transitions remain untimestamped. Phase 10 is
unchanged: independent quantity/PnL reconciliation and COMPLETE classification
still require a separately verified consumer patch. Stale emergency fills remain
paper estimates; the new format version is not a quality or promotion approval.

Runtime validation generated current-data decisions and proved restart
idempotency, but opened **no live shadow position**. Position lifecycle,
partial-exit, cost, and regime-transition behavior is test-covered only. No
threshold was changed and no trade was forced to manufacture a position.

## v0.11 local accounting recovery (not deployed)

The old runner never supplied `exit_brain` to `orchestrate_exit`, despite
advertising an injected Exit Brain version in decision contexts. Its
`shadow_equity` table had a writer but no runtime caller. The repaired runner
still uses the same deterministic entry signal and Risk Engine, but loads the
Phase 3 research Exit Brain **only** when `ALFRED_PHASE9_EXIT_BUNDLE_ID` names
the exact local bundle. Optional `ALFRED_PHASE9_ARTIFACTS` points to its
`artifacts/phase3` directory. There is no latest-version fallback. Model load
or inference errors become `UNAVAILABLE` in per-track health and traces. A
loaded model is `LOADED_NOT_EVALUATED` until a real inference succeeds; it is
not labeled ACTIVE merely because an artifact exists. These artifacts remain
research evidence, **not promoted models**. Do not attach this changed path to
the existing frozen Phase 10 evidence window; that requires separate human
authorization and an independent evidence-window boundary.

### Local Phase 9 Test Isolation Incident

A Phase 10 unit test previously constructed an evidence runner without an
explicit Phase 9 store. Its implicit writable default opened the ignored local
`data/phase9_shadow.sqlite3`, and an **additive schema migration** changed the
file hash from `db6f157a05eed5d2048f1871cbc85f0980a13e6c722c6d44608261a66243c91e`
to `e5145c18350caf4393741df3dae3382c383bafc1cb41868c5b635ceae77278fd`.
The 2,160 decision traces were retained; this is **not pristine historical
evidence**. No production/VPS database was accessed. No byte-identical prior
copy was available, and speculative restoration or rewriting historical rows
was intentionally not attempted. The test now supplies a temporary Phase 9
store. Library runners and stores require explicit writable paths, the Phase 10
UI's Phase 9 dependency is read-only, and automated tests guard all repository
`data/**/*.sqlite3` and `data/**/*.db` files (including journals) against
changes. Future verification suites must leave their before/after hashes
unchanged, including the current frozen local Phase 9 hash above.

The first repository-wide hash-guarded run found a separate Streamlit smoke
test opening the default writable derivatives operations store at
`data/derivatives_intelligence/operations.sqlite3`. That ignored local file's
hash changed from `4b9fd333678c55edc68ec7de9511255c4ad213ded035888e2b00161be7835235`
to `2aa928e1a721124e0133051d1ec1428d7eb5185e5723fbba7815b284d774d31a`
(file size unchanged; read-only SQLite quick check: `ok`). Its previous bytes
were not reconstructed or replaced. The smoke test now redirects *all* its
database paths to temporary files; the guard covers nested stores too. This
failed verification run is retained as an incident, not counted as a clean
full-suite hash check.

Only explicitly invoked operator entry points retain default paths: the Phase
9 one-shot CLI (`--database`), Phase 10 service (`--phase9-database` and
`--evidence-database`), and Streamlit pages (overridable through environment
variables). Tests pass temporary paths or read-only copies instead; simply
constructing a library object no longer selects a writable repository store.

For each track, every new cycle writes one mark-to-market ledger row, even if
there was no entry. A single `BEGIN IMMEDIATE` transaction protects traces,
positions, exit evaluations, health, and both track ledger rows. The cycle
fingerprint rejects conflicting retries or out-of-order cycles; a duplicate
same-input cycle does not reopen a closed position. The starting capital must
match the persisted account. BASELINE and CHALLENGER have separate cash,
positions, fees, exposure, margin and equity. Cash is starting capital plus
realized PnL (including entry fees); equity adds unrealized PnL; available
balance is cash less reserved margin. PnL embeds adverse execution prices for
spread/slippage; those attributions are reported, **not charged twice**.
Funding, exchange partial fills and forced liquidation are not
modeled; these numbers must not be represented as actual account equity.

Hard stops (including gaps and ambiguous stop/target bars) preempt adaptive
actions; an explicitly active kill switch closes at the best available shadow
mark and labels a stale-mark estimate when necessary. Exit inference receives
only 31–120 contiguous, closed, 15-minute candles with timestamps no later
than the as-of point. Repeated minute polls without a new candle do not claim
another model evaluation. If the model is absent, fails, or requests HOLD, the
original take-profit targets remain a distinct, versioned fallback (stop
first); they are **not** a model prediction. Model-requested reductions and
full exits are queued at the closed bar and filled at the **next observed bar
open**, after checking for a gap through the hard stop. The queued decision
survives restart; missing next-bar evidence cannot fabricate an execution.
The request and subsequent fill have separate immutable audit records.
Execution prices include adverse spread/slippage. Intrabar partial fills and
exchange latency beyond the one-bar delay are not modeled; the historical
candle cache has no actual ingestion clock for pre-collection replay. Neither
limitation may be presented as production-valid backtest evidence.

New positions persist the opening trace ID, entry/remaining size, stop and
target state, leverage, notional, initial dollar risk, fees, cost attribution,
realized/unrealized PnL, MFE/MAE/R, bars held, last versioned exit evaluation,
pending exit and closing time/reason. Old position JSON is read with nullable cost fields;
unknown historical costs are never invented. The additive SQLite migration
does not backfill or overwrite legacy traces/positions/equity rows.

Read-only local audit (does not migrate the database):

```bash
python -m alfred_trader.phase9.performance --database <copied-phase9-db>
```

This JSON reports per-track performance and runtime health. Null means an
insufficient sample or unknown legacy attribution. The read-only CLI refuses
to create a missing database. Before any real-source rollout, validate this
candidate on a **copy** of the local database and a new governed evidence
window, never in the frozen Phase 10 window.

All performance comparisons are descriptive research evidence. Small samples do
not establish statistical significance, edge, or promotion eligibility.

The existing Entry/Exit artifacts remain research baselines, not promoted
champions; prior untouched comparisons lost money. Contextual filtering does not
repair or conceal that model weakness and does not change model probabilities.
