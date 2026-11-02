# Evolution v2 Step 3 — manual hypotheses and frozen plans

This step registers research only. No training, candidate, comparison, promotion,
production activation, automation or Phase 10 runner integration is added.
Steps 1–2 remain the COMPLETE-evidence and READY diagnosis prerequisites.

## Hypotheses

`ManualResearchPlans(explicit_v2_path, memory).create_hypothesis(binding,
register=register, actor=AuditActor.HUMAN)` requires an already frozen READY
cohort and its existing deterministic observation/diagnosis. It revalidates
evidence; it cannot automatically manufacture a diagnosis or hypothesis.

`HypothesisBinding` freezes identity/version, exact cohort/diagnosis fingerprints,
target component, claim, known primary metric, expected INCREASE/DECREASE,
rejection criteria, track/model scope, optional symbol/regime scope and human
creator/time metadata. Explicit bucket scope requires known evidence meeting the
bucket floor and covering the selected cohort; subsets need their own frozen
cohort. Unknown metrics cannot become claims. Falsifiability fields are required;
the scientific quality of a natural-language claim still needs human review.

The ordinary `hypotheses` table holds the existing `Hypothesis`. Additive
`manual_hypothesis_bindings` holds its immutable cohort/falsifiability binding.
Identical retries are no-ops; conflicting identities or modified base records
fail closed. Explicit HUMAN metadata is not an authentication mechanism.

## Experiment plans

`create_experiment(plan, register=register, actor=AuditActor.HUMAN)` binds the
exact registered hypothesis, cohort and versioned forbidden-evidence inventory.
It creates an existing `Experiment` in PLANNED state, an existing frozen
`ExperimentManifest` and frozen `PromotionGateSet`, plus one additive
`manual_experiment_bindings` record, atomically with audit history.

Seed, component/feature/label versions, timeframe, cost assumptions, metric
definitions, mandatory gates, trial budget, policy, forbidden inventory and split
definitions all contribute to immutable fingerprints. No old experiment is
rewritten. Existing result/candidate evidence under a proposed new identity
blocks registration. The plan freezes `training_permitted=false`; ordinary
execution/opening/gate services cannot treat this as training authorization.
No search is executed and no gates are evaluated.

## Split proof and limitations

TRAIN and VALIDATION each have exact, nonempty, disjoint membership covering the
research cohort once. Every decision-to-close label horizon must fit its role;
both closure and first observation must be available by that role's cutoff.
Purge must cover observed outcome horizons, and adjacent roles must have the
declared purge-plus-embargo separation. Source fingerprints are revalidated
during split proof. Invalid or unavailable proof fails closed.

The diagnosed cohort has already been exposed. UNTOUCHED_TEST therefore has no
cohort members and must start strictly after plan creation and cohort cutoff.
It cannot overlap any already-observed source outcome, a forbidden window,
January 2024 or a previously opened experiment's holdout. Malformed recorded
holdout intervals fail closed; date-only historical end dates include the whole
final day. The supplied forbidden inventory must truthfully cover external
exposures that this local store cannot discover.

This is a prospective test **plan**, not test opening, data collection or model
validation. It does not certify unprovided inference-feature vectors or guarantee
future labels will be available by the reserved test cutoff. Before any later
training, a separately authorized stage must prove point-in-time feature lineage,
cross-fitting where applicable, actual dataset/split membership, trial-budget
enforcement and untouched-candidate lifecycle bindings. Feature/label versions
here are declarations, never substitute evidence or training permission.
