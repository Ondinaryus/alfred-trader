# GIT-004E — local integration closeout and secure CI/PR review plan

**Contract:** `git004e-local-closeout-v1`. Local review only. Runtime NOT_GRANTED;
V2 inactive; ADIM252 paused. No push, remote PR, merge, tag, release, deployment,
service installation, data collection, real-data fitting or live trading.

## Scope and authorization

GIT-004E explicitly permits separate LOCAL commits if existing controls permit
them. This supersedes GIT-004B's task-specific decision not to commit its earlier
unfinished final-review preparation; it does not waive any repository control or
claim that its hosted-CI blocker has disappeared. AGENTS.md still requires tests,
credential/ignored-data checks and integrity locally, and green CI plus human
review before merge. The protected Constitution, frozen pins and original risk
rules remain unchanged. A local commit is not approval to publish or merge.

Reuse the dependency-complete 81-file integration reference and GIT-004B source.
Every existing business module and test remains byte-identical to that candidate.
Only this review plan, its README link and the unreleased changelog entry are new
closeout documentation. Existing scope/phase reports remain historical records;
their earlier FAILED/BLOCKED evidence is not rewritten.

The existing Phase 8 test-only commit stays exactly
`48b7427ec70ed41bf2b2c03dcddd71f80468ef2d`, directly on the locally preserved
main base `ac1656b0315671c4245518268c2d281752098f7b`. The latter was last checked
against remote main during GIT-004B, not re-fetched or asserted current here.
No ancestry from the separate 38-commit research checkpoint is merged in.

Separate intended changes:

1. Existing Phase 8 fix: retained as its original commit, not cherry-picked,
   squashed, amended or recreated.
2. Narrow policy commit: the already reviewed seven-path policy-only tree,
   `41ffd241f84401210d87e0612508dbea85ebac1a` (a **tree**, not a commit).
3. Source/review commit: the reused integration and CI fail-closed entrypoint,
   plus this documentation. Its exact commit/tree hashes and actual fresh test
   receipts belong in the external GIT-004E closeout report, not fabricated here.

Only the founder-approved exact `deploy/systemd/alfred-derivatives.service` and
`deploy/systemd/alfred-shadow.service` historical path/blob/raw-SHA256/mode pins
are classified by `publication-immutable-legacy-evidence-v1`. There is no general
deployment, credential, prototype or private-data exception. All 98 forbidden
prototypes and unqualified authorization/execution, checkpoint-only native trust/
attestation/offline-export/bookTicker, later dirty ADIM/React/commercial work,
runtime wiring, training, promotion and activation remain excluded/deferred.

## Mandatory local gates and exact-tree validation

- Preserve the original dirty workspace, its Git metadata/refs, the 38-commit
  checkpoint, both locations' frozen files, the 81-file reference and sealed
  GIT-004A/B/D evidence. Work in a new independent Git store, with no remote or
  shared object alternates; do not use an original worktree as a test sandbox.
- Inspect real commit hooks/signing settings and use the verified configured Git
  identity. Never use `--no-verify`, suppress an active hook, override required
  signing, or run the main publisher merely to make a local commit possible.
- Freeze actual source-file hashes and test collection; run compile/import,
  relevant guard checks and the entire applicable test suite. Require zero
  failures, errors, skips, deselection and missing cases. Do not reuse an old PASS
  as a new run. Record any failed attempt permanently.
- Use `publication_policy.py prepare`, secret/history/frozen/Constitution checks,
  explicit path staging and `verify-staged` before an ordinary LOCAL `git commit`.
  Never stage a private fixture, raw log, local DB, unreviewed model or prototype.
- Check each resulting commit with the original pre-test manifest and
  `verify-commit`; require the staged tree to equal the committed tree and the
  worktree to remain clean. A failed post-commit check means BLOCKED, not rollback
  or a rewritten evidence record.
- Make a fresh independent checkout of the final exact commit, with no source
  overlay. Verify tracked bytes, Git blob IDs/modes, HEAD/tree and absence of
  unexpected paths. First reproduce missing-fixture preflight in that pristine
  input-free checkout; then explicitly provision only the verified local input
  and rerun the whole suite against the exact committed source.

The full application suite uses a sanitized, pinned, existing local Windows
Python environment and the previously qualified Python audit/CLI guards. That is
a reviewed-code local test run, **not** an OS sandbox for arbitrary PR/native code
and not a Linux/Python 3.11 hosted-CI compatibility claim. Source/site startup and
credential inheritance are disabled for the test processes; raw logs remain in
the local private evidence package. No server or collector is started.
The closeout adapter permits the read-only `git diff-tree` metadata query needed
by `verify-commit`; source Git commit/index mutation remains denied in the test
sandbox and is probed explicitly. Actual LOCAL commits use their separate normal
Git environment with existing hooks/signing controls intact.

### Reusing the trusted genuine Window 2 verifier

The GIT-004D trusted manifest is SHA256
`fe93b08445488fab896c2bea830ed73c72fddade423a166cada63d9f6d165cff`.
Its 117-file reviewed import closure and the two original tests must match the
corresponding blobs in the exact committed tree before a result may be bound to
that commit. Do not silently repin changed PR code. A changed closure needs a new
explicit source/security review and versioned trust manifest.

Reuse the original 335872-byte fixture with SHA256
`b8f4a54c2936c4d38333ae4620d67d56f934ac685491e48c5b966d8c1f0733ea` and backup
manifest SHA256 `7aad54ae69da5c4978da85a2ae10a2958c54054ed27d1a26de663360f352ed90`.
Never synthesize historical rows, alter assertions, encode data into source,
write to the authentic backup or fall back to a current mutable runtime DB.

Run the unchanged verifier in its existing WSL/bubblewrap namespace and kernel
network-filter isolation, with no credentials, host drive/home or network path.
Raw stdout/stderr, JUnit, temporary DBs and inventories stay ACL-protected locally.
Bind its validated counts and hashes to the actual source commit/tree in an
external append-only receipt. This is content-based local verification, not a
signature, independent human approval or authenticated GitHub check.

## Current CI status — explicitly not green

The existing workflow remains unchanged: ordinary `pull_request`, read-only
repository permissions, no secrets, no stored checkout credentials and no
`pull_request_target`. Its complete verifier still fails closed when the private
fixture is missing. A clean hosted checkout currently has no approved provision
path, so `WINDOW2_FIXTURE_NOT_PROVISIONED` remains an unresolved hosted-CI gate.
No GitHub CI run, check ID, PR number or approval is invented by this plan.

Do not put the fixture into that job: it executes unreviewed PR code and streams
test output. A private repository, an `if` condition, a protected environment or
read-only token alone does not establish a private-data isolation boundary.
Do not bypass CI/branch protection or convert missing evidence into SKIP/PASS.

## Proposed secure CI/PR lifecycle — requires separate authorization

This section is a plan, not a workflow/runner/status-service implementation.

1. **Reconcile the base only when authorized.** Verify the then-current main and
   PR head/merge commit. Any rebase, conflict resolution or merge result creates
   a different tree and requires fresh exact-tree verification. Preserve frozen
   research evidence; do not force-push history to conceal changed hypotheses.
2. **Keep untrusted checks data-free.** Ordinary PR jobs stay on ephemeral hosted
   runners, receive no fixture/signing/trading secrets and retain read-only
   repository permissions. Review action/dependency pinning and Linux/Python 3.11
   compatibility. The current complete gate must remain BLOCKED until a separately
   reviewed verification contract is actually operational.
3. **Specify complete coverage before any future split.** If a future authorized
   design separates non-private and private tests, freeze the exact collected
   node-ID manifest and versions. Require execution of every case across the
   gates with zero skip/deselection; the non-private job must never claim it ran
   the full suite. Do not change this repository's current suite selection or
   strict CI verifier as part of this local closeout.
4. **Require an independent trusted trigger.** A trusted operator/controller,
   outside contributed YAML/code, accepts only a human-reviewed exact source
   commit/tree plus reviewed code/dependency/verifier/fixture hashes. PR code may
   not schedule a private runner, change its trust anchor, inject a worker or
   choose inputs. Do not register the verifier as a generally accessible
   self-hosted PR runner. A shared-runner label or environment approval is not
   enough if contributed workflows can remove those controls.
5. **Keep private execution local and offline.** No fixture or raw log upload is
   assumed or authorized. Reuse the reviewed sandbox, negative isolation probes,
   fixed input pins, fresh per-run scratch, disabled credentials/network and
   pre/post verification. Missing/changed inputs or unsupported isolation block.
6. **Authenticate only a minimal result outside the test sandbox.** A separately
   approved reporting service may publish a strictly allowlisted success/failure,
   exact repository/commit/tree, verifier/environment/fixture/test-manifest hashes
   and verified counts. No raw logs, captured exception, DB payload, arbitrary
   worker field or signing/API credential may enter CI logs or the test process.
   Reject stale, replayed, mismatched, partial and skipped results. The existing
   unsigned local receipt is not sufficient to impersonate an authenticated check.
   Any GitHub App/check-write permission belongs only to that reviewed reporting
   boundary, never normal PR CI; no such app/credential is created here.
7. **Human review and real green gates remain mandatory.** An authorized PR must
   identify the policy/source/test-fix commit split, exact tested head/tree,
   code/data/artifact pins, actual suite results, known CI limitations, inactive
   research state, protected-control impact and deferred scope. Require all
   configured checks genuinely green for that exact revision and a human review.
   Only a human merges. Local commits/results do not waive those requirements.
8. **Release is a later, separately authorized operation.** Do not run publisher
   `-Resume` against this multi-commit branch; it has a different release contract.
   After a reviewed human merge, any version/tag/release must follow the unchanged
   controlled publisher/release verification and appropriate explicit approval.

A separate CI-control repository is **not needed for local verification** and is
only one possible future scheduling boundary, neither necessary nor sufficient
by itself. Trusted triggering, reviewed pins, isolation and authenticated minimal
reporting are the requirements. Any remote configuration, PR creation, push,
private-data distribution or status-publisher setup requires a new explicit task.

**Local commit readiness and remote merge/release readiness are different states.
Runtime remains NOT_GRANTED. V2 is inactive. ADIM252 remains paused.**
