# Evolution v2 Step 4A — proof-only training safety

This is not a trainer or approval system. It exposes only `NOT_READY` and
`READY_FOR_AUTHORIZATION`. It cannot authorize, run fitting, create candidates,
evaluate promotion or activate production. Legacy TrainingJob/TrainingResult
remain unchanged. A READY report does not change `training_permitted=False`.

## API and additive storage

`TrainingSafetyValidator(explicit_v2_path, memory).evaluate(manifest,
register=forbidden_register)` reads V2 evidence, Evolution bindings and explicit
artifact bytes without executing them. Evaluation itself does not write records.
Use `validator.store.save_manifest(manifest)` and `save_report(report)` explicitly
to append to the new Evolution-only `training_safety_manifests` and
`training_readiness_reports` tables. Reports require an exact persisted manifest.
Equal IDs/content are no-ops; conflicting identities fail closed. No repository
database migration is run as part of implementation/tests.

The immutable manifest reuses the frozen manual plan/hypothesis contracts and
binds cohort/experiment/hypothesis, policy/gates, proposed component/version,
exact TRAIN/VALIDATION membership, receipt hashes, label values/availability,
dataset fingerprints, ordered feature names/schema, lineage nodes and artifact
hashes. It also freezes code/config/environment proof, hyperparameters,
enumerated search trials, costs, metrics, seed, budgets, purge/embargo, forbidden
inventory and exposure references. UNTOUCHED_TEST has no fitting-accessible rows.
Configuration, source bytes and dependency versions must be known; missing,
changed, nonfinite or unsupported proof is NOT_READY. No rows are silently dropped.

Readiness uses the exact persisted plan/cohort policy gates and COMPLETE evidence
rules, independently rechecks split/holdout safety, and verifies current opened
holdout references. Features and labels must meet their own availability cutoffs.
Data/label-only hashes do not substitute for a matching role/receipt proof.
Readiness IDs bind manifest, observed evidence hashes and deterministic reasons;
changed proof yields a different report, never an updated prior report.

## Minimal supported lineage proof

Each row declares a dependency DAG. Features map in exact schema order to nodes.
Only MARKET roots and deterministic TRANSFORM descendants are eligible. LABEL,
OUTCOME and unknown origins are rejected even when their descendants are renamed.
Missing parents, cycles, extra undeclared nodes and unavailable values fail closed.
Every node must have archived fingerprint/origin/DECISION_TIME_DATA proof in a
hashed `point-in-time-lineage-v1` document.

MARKET declarations alone are insufficient: each root must reference an
independently hashed `public-market-snapshot-v1` artifact and record/field. Values,
event time and availability time must match the archived record. The minimal
allowlist is open/high/low/close/volume/bid/ask; label columns cannot be disguised
as market fields. Artifact bytes are never evaluated as Python or loaded as
model binaries. Missing source snapshots do not trigger synthesized lineage.

Supported transforms are identity, sum and difference, with a hashed/versioned
spec declaring `fit_scope=NONE`. Values are recomputed, dependency availability
must precede derived availability, and all availability/event times must be no
later than the row's decision and role cutoff. Fitted preprocessors, arbitrary
transform execution, cross-fitted model predictions and richer data sources are
deliberately unsupported until separately governed proof adapters exist.

The label artifact must specify a versioned persisted COMPLETE `net_pnl` or
`r_multiple` target and receipt-first-observed availability. This minimal stage
does not claim that completed-trade targets solve WAIT/selection bias or support
supervised labels for alternative exit actions.

## Trust boundaries and limitations

Artifacts must come from truthful, independently trusted producers. Hash checks
prove byte identity and lineage consistency, not who published a snapshot or
whether a producer falsified its original availability metadata. No current
Phase 9/10 integration produces missing proofs automatically. The happy path is
reachable with complete synthetic test evidence; actual data remain NOT_READY
until matching archived proofs exist.

READY_FOR_AUTHORIZATION is only a request-ready engineering status. Any future
approval boundary must independently revalidate proof, authenticate a human,
bind exact artifacts/code/environment and consume a single-use budgeted grant.
Changing Step 3 permission flags, fitting, candidate creation or promotion is
outside Step 4A. Trial enumeration is frozen and counted here; runtime budget
enforcement and feature/label adapters require separate authorization.
