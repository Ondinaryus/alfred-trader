# Phase 10 — Shadow Operations & Evidence Lab

Phase 10 measures public-data shadow decisions without changing the decision
system. `alfred_trader/phase10/` is separate from the Phase 9 decision store:
DecisionTrace records remain immutable, while outcome records are append-only and
linked by trace ID.

The runner is supervised through explicit `start`, `stop`, `health`, and
`run_once`/`run_forever` APIs. Restarting a runner does not duplicate an outcome.
WAIT and ABSTAIN decisions are retained as counterfactual research records;
missing prices remain explicitly incomplete rather than being fabricated.

Runtime validation completed four cycles and created 18 immutable traces and 18
outcome records, but opened no real current-data shadow position. All current
outcomes are counterfactual observations. No threshold was lowered, trade was
forced, model was modified, or risk rule was changed to manufacture activity.

Evidence windows are frozen with model versions, Constitution version, source
fingerprints, track definitions, and metric definitions. Evolution integration
records factual observations only. It cannot retrain, promote, change thresholds,
change risk limits, or execute orders.
