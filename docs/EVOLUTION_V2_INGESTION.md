# Evolution v2 — COMPLETE ingestion foundation

Step 1 is a manually invoked Python API, not a collector, training service or
research-cycle trigger. It does not integrate with the Phase 10 runner. No
candidate, comparison, promotion, deployment or autonomy is implemented here.

## Activation and ingestion

Use `EvolutionMemory` with a separate Evolution database and
`CompleteOutcomeAdapter(explicit_v2_path, memory)`. The source is opened by
`PositionOutcomeStore(read_only=True)`; missing sources are errors, never created.
The resolved source path identifies the source; moving a source is not an
automatic migration. Never point this adapter at a V1 or Phase 9 store.

Create `OutcomeEligibilityPolicy(policy_id, version, activation_watermark)` and
call `activate(policy, observed_at=activation_watermark)` at actual activation.
The caller must provide truthful UTC-aware observation times, not simulated
historical timestamps. Source snapshots should be taken while the producer is
quiescent if an exact operational activation boundary is required.

Activation freezes the policy and excludes **all existing identities**, including
COMPLETE, PARTIAL and INVALID rows and existing future-dated closures. Restarting
activation is an identical no-op, not a new exclusion snapshot. Changing the
policy or resetting the watermark fails; a future policy migration requires
separate governance. A later arrival closed at or before the watermark is also
permanently excluded. There is no historical backfill or quality upgrade.

`ingest(observed_at=...)` admits only new COMPLETE closures strictly after the
watermark and no later than observation time. It checks canonical outcome
fingerprints, opening trace/context/data/evaluation provenance, model versions,
finite net PnL and timestamp ordering. Missing/UNKNOWN provenance is rejected.
PARTIAL/INVALID and failed-provenance identities receive permanent exclusion
metadata; future closures are deferred without exclusion.

An existing identity with a changed fingerprint aborts the entire transaction.
Identical receipts retain their original first-observed time. Existing receipt
payload tampering with an unchanged fingerprint also fails closed. Sources are
never repaired, synchronized or written. COMPLETE evidence is necessary, not a
claim that an ML feature vector or statistically adequate dataset exists.

## Evolution-only tables

- `outcome_activations`: immutable source-bound policy/watermark.
- `outcome_exclusions`: identity/fingerprint, reason and first-observed time.
- `outcome_receipts`: source identity/fingerprint plus track, symbol, Entry/Exit/
  Risk versions, close/observation times, adapter and policy versions.
- `research_cohorts`: immutable scope, cutoff, membership, split roles and hash.

All are additive. Existing Evolution records/services retain their behavior;
initializing the new code against an Evolution database creates only these
additional tables. No repository data migration is performed by this task.

## Cohorts and readiness

`OutcomeResearchMemory.freeze(FrozenResearchCohort(...))` validates each member
against an admitted receipt in the exact source/track/model/policy scope. Both
closure and first observation must be at or before cutoff. Every member has one
explicit split role. Identical freezes are no-ops; changes require a new cohort
ID. Split roles are metadata, not training/holdout authorization or a leakage-safe
split algorithm. Small cohorts may be frozen as evidence while NOT_READY.

`outcome_readiness` evaluates one track/model/policy cohort: default starting
floors are 100 outcomes across at least 30 days between earliest/latest eligible
closures. The bucket floor is 30; absent bucket evidence is not bucket-ready.
Missing policy/receipts, insufficient samples/time, duplicate identities or
mixed sources return NOT_READY. These versioned research starting floors are
not statistical truth, power calculations, promotion gates or training consent.

No code here changes Constitution, autonomy flags, PerformanceEngine or Phase
9/10 evidence. Tests use temporary databases and the repository-wide hash guard.

## Step 2: manual READY observations and diagnoses

`ManualCohortResearch(explicit_v2_path, memory).report(cohort_id, register=...)`
revalidates a persisted frozen cohort against its activated policy, receipts and
a read-only V2 snapshot. It never ingests or synchronizes. Provide a versioned
`ForbiddenEvidenceRegister` listing **all** frozen Phase 10 windows, opened final
holdouts and other forbidden evidence, with truthful `inventory_complete=True`.
Absent/incomplete registers are NOT_READY; the caller's completeness declaration
is explicit governance input, not independently discovered clearance. Window
overlap includes the full decision-to-close interval. January 2024 and
UNTOUCHED_TEST split roles are always prohibited here. This API cannot open a test.

READY requires every member's COMPLETE status, canonical fingerprint, provenance,
exact track/model/policy scope, post-activation eligibility and cutoff availability.
Required labels are finite net PnL, R and positive initial dollar risk. Optional
costs, excursions and context may be unavailable; provided nonfinite metrics and
aggregate overflow fail closed. Floors remain the Step 1 versioned 100 outcomes
and 30 observed days. An optional bucket request uses symbol, direction or entry
regime and requires 30 members; unknown buckets are NOT_READY. Whole-cohort
reports do not claim that every small descriptive bucket passed a research gate.

Only READY cohorts append two records in the existing `observations` table:
OBSERVATION and DIAGNOSIS, atomically with audit events. No new Step 2 tables are
needed. Identity derives from cohort ID/fingerprint; creation time is the evidence
cutoff, while audit time records invocation. Identical repeated reports are
no-ops; changed evidence/register/request or payloads conflict rather than update.

Factual observations include scope, count, close-date range, distributions and
the existing PerformanceEngine metric definitions applied to exact membership.
Cohort quality counts are distinct from source-level exclusion-reason counts
known at cutoff (the latter are not cohort profitability). Diagnoses describe
concentration, symbol/regime/direction performance, close-order win/loss runs and
cost totals. Missing costs remain null and missing regimes UNAVAILABLE. Slippage
is attribution, not an extra PnL deduction. Drawdown is explicitly unavailable:
this V2-only API has no Phase 9 equity ledger and never infers drawdown from
closed-trade PnL. No causal claims, tuning, recommendations, hypotheses, training,
candidate generation, promotion, automation or runner integration are added.
