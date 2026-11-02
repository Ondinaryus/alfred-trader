# Immutable legacy evidence - founder-approved narrow classification

**Version:** `publication-immutable-legacy-evidence-v1`.
**Status:** Founder approval for this exact two-template classification was
explicitly relayed in the GIT-004B user instruction. This local final-review
candidate applies only that scope; main publication, runtime, deployment,
credentials and trading remain NOT_GRANTED. No independent signature/identity
attestation is claimed. Do not run the publisher, push, deploy, install a service
or activate trading as part of this review.

## Why an explicit revision is needed

The preserved 22-commit main baseline
`ac1656b0315671c4245518268c2d281752098f7b` already contains two service templates
introduced in `c545e19986c0344c3d540a3b9d06b30d15b2d1c6`. The existing path-only
allowlist rejects both, including their reachable historical blobs. Removing
them in a later commit would not repair that full-history conflict.

This is an explicit, reviewable classification correction, not a silent waiver
or a claim that the old policy passed. Exactly these immutable entries are approved:

| Exact path | Original raw SHA256 | Original Git blob OID | Mode |
|---|---|---|---|
| `deploy/systemd/alfred-derivatives.service` | `0accf714c9a734f19cda4d72a5995ae249f1d9bd7e4a698d841c8f413f09859e` | `9b41d7b0e7d8ec9f69c0703795440a9b79396183` | `100644` |
| `deploy/systemd/alfred-shadow.service` | `c70acc954b178ea33e13793e8e7864c1764e6a818b511ee9b6a1c0a6025bf854` | `31f805609c4c87aaea347cca1e2007f71be61ceb` | `100644` |

There is no `deploy/` or `prototypes/` wildcard. Different names, bytes, Git modes,
new templates, runtime databases, credentials and unreviewed artifacts remain
denied. The 98 prototype paths in the original 38-commit checkpoint are **not**
classified by this revision. This proposal repairs only the old main baseline;
it does not integrate, delete or silently omit features from the 16 later commits.

## Required checks; unchanged security boundaries

- A path-only `classify` result says `CONDITIONAL-IMMUTABLE-LEGACY`, not `ALLOW`.
  Every real snapshot check must verify raw SHA256, recomputed Git blob identity
  and regular non-executable mode. Missing or modified pinned evidence denies.
- Worktree/index/commit checks reject symlinks/reparse traversal, executable modes
  and byte-conversion/filter settings. Two **exact** `.gitattributes` entries
  disable text/eol/filter/ident/encoding conversion for these paths only.
- Full-history scanning still examines every reachable blob and all refs.
  Additional tree inspection binds every legacy path/version/mode and same-blob
  alias, so Git object deduplication cannot conceal a deleted forbidden alias.
  Old historical conversion settings are not rewritten: historical raw object
  hashes/modes must match; current publication snapshots require conversion off.
- All credential patterns, size limits and credential scans remain effective,
  including on exact pinned legacy content. No secret or credential exemption is
  added. A suspected credential denies, with paths only in diagnostics.
- The existing twelve frozen evidence hashes and Protected Constitution constants
  are unchanged. `AGENTS.md`, Risk Engine, Evolution config, publisher, CI/release
   workflows by the policy change, service-template bytes and runtime/deployment
   controls are unchanged. The separate GIT-004B CI preparation adds a fail-closed
   missing-fixture/zero-skip gate; it grants no data-distribution permission.
  Source preservation is not qualification, privacy consent or publication approval.

The templates contain `ExecStart` instructions as historical source text. Their
classification does **not** authorize running those instructions, starting public
collectors/shadow services, installing systemd units, using credentials or placing
orders. No deployment job, activation path or live-trading flag is added.

## Isolated review and actual verification

The final-review edits live only on local `fix/git004b-final-main-review`, in an
independent Git object store derived from verified main plus the separate Phase 8
fixture commit. It has no shared-object alternates or original 38-commit refs.
The original 38 commits, original worktrees, frozen files and all failed evidence
remain preserved outside this proposal. Live remote-main/private/access state is
not established by a cached baseline alone. GIT-004B records a read-only main
reference check separately; no main or remote ref may be updated here.

Actual required checks for this proposal are focused adversarial policy tests,
the complete project test suite, compilation/import checks, frozen/Constitution
integrity, full-history credential/publication checks and explicit staged-snapshot
verification. Test fixtures are disposable synthetic local repositories, not real
human approvals or live actions. Reports and the test environment stay outside
the source checkout. No test failure is skipped or relabeled to manufacture PASS.

For read-only publication verification in the correctly prepared review checkout:

```text
python scripts/publication_policy.py integrity --root .
python scripts/publication_policy.py verify-repository --root .
python -m pytest -q
```

This version changes the proposal's publication-policy classification and the
two exact attributes deliberately. It never edits the original frozen controls
or rewrites the old audit manifests to accept changed policy bytes. Human review
and subsequent repository CI are still required before any merge/publication.
V2 stays inactive, ADIM252 paused, and runtime NOT_GRANTED.
