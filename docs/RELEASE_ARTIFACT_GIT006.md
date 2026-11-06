# GIT-006 — same-run release artifact contract

Fixes the release consumer of `public-test-result-${github.run_id}` containing
only `public-ci-result.json`. No tag, release, merge, deployment, live trading,
V2 activation or runtime permission is granted. PR #1 stays Draft; Runtime
NOT_GRANTED. The previous 1,133-test result belongs to commit `702bde90...` only.

The reusable CI still requires every public test and the original two confidential
Window 2 tests. Only its successful authenticated full-gate job exposes the exact
commit, workflow run ID, attempt and SHA256 of the public JSON bytes it verified.
The public job cannot issue these full-gate outputs. Missing outputs fail closed.

`scripts/ci_release_gate.py` validates a clean exact checkout, strict complete
public JSON and its exact byte hash against those full-gate outputs. Authenticated
read-only GitHub API metadata must identify the same private repository, workflow,
run, attempt, head commit and unique unexpired `public-test-result-*` artifact.
Incomplete artifact inventories and absent/wrong-origin artifacts are rejected.
The download directory must contain exactly one bounded regular JSON file; links,
extra files, corruption and changed bytes are rejected. The existing authenticated
Window 2 status/comment verification is repeated; public JSON alone never permits
release creation. No private fixture, raw private log or operator credential enters
normal CI or the release artifact.

Normal PR CI exercises this production validator against its real same-run
artifact and authenticated evidence in the full-gate job, without invoking any
tag or release API. The release caller downloads the artifact explicitly from
its own run, consumes only the reusable authenticated full-gate outputs, and runs
the same validator before its existing release-creation step. Release verification
still has to succeed before the tagged release job receives `contents: write`;
the other jobs remain read-only. Existing tag/metadata checks remain mandatory.

Regression tests use synthetic metadata, never POST requests. They cover stale
run/attempt/SHA, changed/malformed/ambiguous payloads, missing/expired/wrong-origin
artifacts, absent or untrusted private verification, output binding, and workflow
ordering. The v1 1,133-ID manifest remains unchanged. `git006-test-partition-v2`
in `CI_TEST_CONTRACT_V2.json` adds only these release regressions; its two private
test IDs and trusted verifier manifest/117-file closure remain unchanged.

No real release/tag is triggered to test this fix. A later explicitly authorized
release still needs the complete verification for its own exact commit and run.
