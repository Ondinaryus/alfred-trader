# Main source integration v1 — local preparation only

This is a source-integration candidate, not a release, policy adoption, model
promotion, data-rights clearance or runtime authorization. V2 remains inactive;
runtime is `NOT_GRANTED`; ADIM252 is paused. No service, collector or UI server is
started by this preparation. Synthetic tests do not grant real-data eligibility.

## Included source and its limits

| Development | Source commits | Included, with tests and documentation |
|---|---|---|
| Pipeline repairs | `630fd12` | Explicit Phase 5–8 orchestration, freshness/health and unavailable-input handling. No service started. |
| Phase 9 shadow accounting | `03dafb5`, `8ecb69d` | Paper mark/exit evaluation, fees, realized/unrealized accounting, trace dependencies and evidence reconciliation. No real orders. |
| Phase 10 lifecycle/performance | `e6ff5cc`, `8ecb69d`, `e490f2f`, `9abd7ef` | Explicit position outcome synchronization, COMPLETE/PARTIAL/INVALID quality, exit reasons, descriptive performance. No automatic V2 runner integration. |
| Dashboard | `418f48f`, `e423953` | Read-only persisted-evidence views/charts, unavailable-versus-zero distinction and escaped labels. No winner/promotion claims. |
| Entry/provenance | `17dc482`, `279c612`, `7b349f5` | Supplied-byte spot evidence store and read-only as-of adapter; pure observed Entry v2 and sampled Entry v3 target contracts. No network capture, datasets, fitting or fill guarantee. |
| Offline Evolution V2 research | `2c9738c`, `d46fd44` | Manual COMPLETE-outcome ingestion, frozen cohorts, descriptive research, manual plans and proof-only training-safety validation. READY_FOR_AUTHORIZATION is not approval. |

The original Phase 8 fixture repair remains the separate existing commit
`48b7427ec70ed41bf2b2c03dcddd71f80468ef2d`, parent main
`ac1656b0315671c4245518268c2d281752098f7b`. Both STALE assertions and all seven
assertions are preserved. No research-history merge is used. Exact imported
source commits/blobs/hashes are recorded in `MAIN_SOURCE_SELECTION_V1.json`.

## Dependency adaptations in this candidate

The preserved spot parser used `strict_json` from the authorization workflow;
its store used `check_path` from the dummy-execution workflow. Importing those
workflows would pull excluded authorization/execution dependencies into a
supplied-byte store. The new, versioned integration uses
`alfred_trader/spot/validation.py` for these two narrow validations, with dedicated
duplicate-key, nonfinite-JSON, traversal, symlink and reparse-ancestor tests.
No signature verifier is replaced, relaxed, copied or bypassed. The frozen
authorization verifier and all prototype bytes remain untouched outside this
candidate. The exact stdlib-only `authorization_contracts.py` is retained as a
canonical-data/fingerprint dependency; it cannot verify, import, issue or consume
an approval. No grant ledger, authorization CLI or worker is imported.

Three imported test modules now resolve source/repository paths from `__file__`,
not the process CWD; their assertions are retained. One trailing-space-only line
in an imported test docstring was cleaned. Neither legacy Window 2 evidence test
is removed, synthesized or reclassified: its unavailable ignored V1 database is
an explicit missing evidence dependency, not a passing fixture. Actual skip
counts must be reported and block a claim of a complete green suite.

Altair, used directly by the dashboard, is declared explicitly. Existing reviewed
model artifacts and risk/Constitution/CI/publisher controls remain unchanged.
No environment/package download or original environment mutation is needed.

## Deferred, not silently completed

- **Training authorization and execution:** the `fa837b3` / `e109c5a` workflows
  are not included. The current frozen strict verifier delegates to the separate
  offline-export verification package, whose complete regression/documentation
  closure is not in its source-preservation checkpoint. Reverting to the earlier
  permissive verifier to make imports pass is not acceptable. A dependency-only
  contract is not qualification of either workflow.
- **Checkpoint-only native trust, attestation and offline-export/bookTicker
  payload:** `6ff31ef` is preservation-only, with documented incomplete historical
  acceptance and unqualified optional runtimes. It is not a product release.
  Its 98 historical prototype paths, evidence, frozen verifier and related source
  payload are not copied, renamed, rehomed or added to an allowlist.
- **Dirty-workspace/ADIM/React developments:** uncommitted source and later local
  experiments are not copied from the original dirty workspace. This candidate
  does not claim to include the later React UI, native trust, commercial-licensing
  or outbound-policy work. Their original files remain preserved.
- **Actual market-data acquisition, real-data research, dataset generation,
  training, runtime wiring, promotion and activation:** not performed or granted.
  Proof consumers still need truthful separately authorized external evidence.
  Missing data stay unavailable; original caches are never test fixtures.

## Publication policy is a separate, unadopted proposal

The source candidate retains the original publication checker. Its known denial
of two already-reachable service templates is not waived. The existing proposal
`publication-immutable-legacy-evidence-v1` is evaluated only in a separate review
overlay and exported separately. It binds the exact path, original blob, raw
SHA256 and regular non-executable mode of the derivatives/shadow systemd templates.
It authorizes neither the 98 prototypes nor any deployment or execution.

Normal test/import, secret, ignored-data, immutable-evidence, Constitution and
snapshot/history checks apply to the actual expanded candidate. Results and any
remaining failures must be reported from that run, never inherited from the old
656-test result. No proposed-policy PASS adopts the proposal or authorizes a
push, merge, tag, release or deployment. Human policy adoption and repository CI/
review remain outside this local preparation.
