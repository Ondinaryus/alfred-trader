# GIT-005: exact-SHA split CI and authenticated full verification

Contract: `git005-test-partition-v1`, frozen in `CI_TEST_CONTRACT_V1.json`.
This replaces the GIT-004E plan's unimplemented CI split only. Historical local
results and failed CI evidence are retained. Runtime NOT_GRANTED; V2 inactive;
ADIM252 paused. No merge, deployment, release or live trading is authorized.

## Every required test has an explicit execution home

The manifest lists the complete, unique collected test IDs. Normal CI checks out
the exact PR head SHA, requires a clean source tree, runs every fixture-independent
case and rejects failures, errors, skips, missing cases, extra cases, selection
overrides and undeclared deselection. The two original Window 2 cases are assigned
explicitly to the trusted local verifier, never reported as pytest SKIP or PASS
by public CI. Its JSON result says `PENDING_AUTHENTICATED_LOCAL_VERIFICATION` and
`full_gate_green: false`. Partition changes require a new versioned manifest.

No fixture, private DB, raw private stdout/stderr/JUnit, credential or vendor input
is provided to hosted PR code. Only the minimal public coverage result is uploaded
as an artifact. Public test success alone is not a complete verification gate.

## Existing trusted confidential execution

The unchanged GIT-004D verifier manifest remains
`fe93b08445488fab896c2bea830ed73c72fddade423a166cada63d9f6d165cff`.
A manual local controller compares its entire 117-file source/import/test closure
to actual candidate Git blobs before and after a fresh verifier run. Changed
closure bytes block; this process never silently repins code. Private execution
uses the existing WSL/bubblewrap namespace and SHA-pinned kernel network filter,
cleared environment and read-only genuine input. Raw outputs remain local and
ACL-protected. The application checkout used by public CI never receives that input.

## Authenticated result, not an unsigned local claim

After validating the fresh worker, exact test counts/IDs, isolation and unchanged
inputs, the trusted controller constructs a strict allowlisted minimal attestation
for the exact commit SHA, tree, coverage-contract digest, verifier-manifest digest,
two case IDs, zero-skip counts and local receipt hash. It does not forward arbitrary
worker output. It posts that JSON as a GitHub-authenticated commit comment and an
authenticated commit status `ALFRED / trusted Window 2 v1` referring to that comment
and its full SHA256 digest. Both must be authored by the pinned trusted reporter
account, Ondinaryus (GitHub user ID 164819482), in repository ID 1388873709.

Existing operator credentials are used only by that separately run controller,
after the private worker exits. They never enter the test sandbox, PR workflow or
logs. No GitHub App, self-hosted PR runner, repository secret, signing-key upload,
new credential or private-fixture distribution is required.

The read-only `Authenticated full verification` job checks the same-run public
artifact and the latest GitHub status, authenticated author IDs, exact commit
comment identity, strict attestation schema, contract/verifier digests and complete
coverage. Missing, stale, wrong-SHA, wrong-author, tampered, partial or skipped
evidence fails closed. A bounded wait permits the manual trusted controller to
finish; timeout is a failure, not success. The workflow is green only after both
the public job and this full gate succeed. The reusable release verification keeps
this same full gate; read permissions do not authorize a release.

GitHub's combined-status API omits the creator field. Issuer verification uses
the detailed statuses endpoint and requires the exact latest combined-status ID,
context, state, target and description before trusting its authenticated creator.
An older success cannot substitute for a newer result.

This authenticates a trusted operator's result through GitHub, not through an
unsigned local file, pasted log, unreviewed PR field or arbitrary workflow check.
The trust boundary includes GitHub and the trusted reporter/operator; it is not
protection against a compromised owner account or hostile host kernel. The local
controller remains manually invoked for reviewed exact source, never scheduled
by contributed PR code. Existing branch protection is not bypassed or modified.

## PR and publication state

The qualified coverage collector is pinned to pytest 9.1.1; version drift fails
closed rather than silently updating test IDs. A synthetic Git regression fixture
also aligns its disposable worktree's executable bit with the deliberately bad
index mode before returning to the clean branch. This is needed on Linux and does
not relax publication policy: the test verifies clean mode 100644 on the current
branch, retained mode 100755 on the other ref, and rejection of that historical
mode. The test-ID contract and confidential verifier source closure are unchanged.

PR #1 stays Draft throughout implementation and verification. Only actual GitHub
results for its current head may be described as green. Earlier 1083-test local
evidence does not attest a new commit. All newly added CI tests are included in
the new frozen manifest. Human review is still required; no merge, deployment,
model promotion or activation follows automatically from successful CI.
