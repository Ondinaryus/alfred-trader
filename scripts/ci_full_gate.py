"""Read-only GitHub-authenticated full gate; receives no private fixture/key."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import ci_contract, ci_verify


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def github_get(path: str) -> dict | list:
    """Only fixed repository-scoped GETs; never print a token or response body."""
    if not path.startswith("/") or ".." in path or "#" in path:
        raise ci_contract.ContractBlocked("INVALID_GITHUB_READ_PATH")
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        raise ci_contract.ContractBlocked("AUTHENTICATED_GITHUB_READ_REQUIRED")
    request = urllib.request.Request("https://api.github.com/repos/" + ci_contract.REPOSITORY + path, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ALFRED-readonly-full-CI-gate"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(request, timeout=30) as response:
            return ci_contract.strict_json(response.read(2 * 1024 * 1024 + 1))
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ci_contract.ContractBlocked("AUTHENTICATED_GITHUB_READ_UNAVAILABLE") from None


def verify_once(public: dict, contract: dict, commit: str, tree: str) -> dict:
    ci_contract.validate_public_result(public, contract, commit, tree)
    combined = github_get("/commits/" + commit + "/status")
    # GitHub's combined-status representation does not include creator. The
    # detailed endpoint must authenticate that exact latest status ID, never an
    # older success selected merely because it has a matching context name.
    if not any(row.get("context") == ci_contract.WINDOW2_CONTEXT for row in combined.get("statuses", [])):
        ci_contract.authenticated_comment_id(combined, commit)
    detailed = github_get("/commits/" + commit + "/statuses?per_page=100")
    combined = ci_contract.authenticated_status_summary(combined, detailed, commit)
    comment_id, status = ci_contract.authenticated_comment_id(combined, commit)
    comment = github_get("/comments/" + str(comment_id))
    if comment.get("id") != comment_id or comment.get("html_url") != status.get("target_url"):
        raise ci_contract.ContractBlocked("AUTHENTICATED_COMMENT_IDENTITY_MISMATCH")
    private = ci_contract.validate_authenticated_comment(comment, status, contract, commit, tree)
    return {"schema": "ALFRED-AUTHENTICATED-FULL-CI-1", "commit": commit, "tree": tree,
        "contract_sha256": ci_contract.fingerprint(contract), "public_passed": public["counts"]["passed"],
        "confidential_passed": 2, "all_passed": len(contract["all_nodes"]), "failures": 0, "errors": 0, "skipped": 0,
        "authenticated_status_id": status["id"], "authenticated_comment_id": comment_id,
        "attestation_sha256": ci_contract.fingerprint(private), "full_gate_green": True, "runtime": "NOT_GRANTED"}


def workflow_outputs(path: Path, commit: str, public_raw: bytes) -> None:
    """Emit same-run bindings only after authenticated complete verification.

    The public JSON cannot create these outputs: the calling step and job must
    succeed, and the reusable workflow exposes them from this full-gate job only.
    Hash the exact bytes already parsed/verified, not a subsequent filesystem read.
    """
    ci_contract.object_id(commit)
    run_id, attempt = (os.environ.get(key, "") for key in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"))
    if (os.environ.get("GITHUB_REPOSITORY") != ci_contract.REPOSITORY
            or any(re.fullmatch(r"[1-9][0-9]{0,19}", value) is None for value in (run_id, attempt))):
        raise ci_contract.ContractBlocked("FULL_GATE_WORKFLOW_BINDING_REQUIRED")
    outputs = {"verified_commit": commit, "verified_run_id": run_id, "verified_run_attempt": attempt,
               "public_result_sha256": hashlib.sha256(public_raw).hexdigest()}
    with path.open("a", encoding="ascii", newline="\n") as stream:
        for key, value in outputs.items():
            stream.write(key + "=" + value + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--public-result", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--wait-seconds", type=int, default=0)
    parser.add_argument("--github-output", type=Path)
    args = parser.parse_args(argv)
    try:
        if not 0 <= args.wait_seconds <= 1200:
            raise ci_contract.ContractBlocked("BOUNDED_FULL_GATE_WAIT_REQUIRED")
        commit, tree = ci_verify.git_identity(args.root, args.commit)
        contract = ci_contract.load_contract(args.contract)
        public_raw = args.public_result.read_bytes()
        public = ci_contract.strict_json(public_raw)
        ci_contract.validate_public_result(public, contract, commit, tree)
        deadline = time.monotonic() + args.wait_seconds
        while True:
            try:
                result = verify_once(public, contract, commit, tree)
                if args.github_output is not None:
                    workflow_outputs(args.github_output, commit, public_raw)
                print(json.dumps(result, sort_keys=True))
                return 0
            except ci_contract.ContractBlocked as error:
                if str(error) != "CONFIDENTIAL_AUTHENTICATED_STATUS_PENDING" or time.monotonic() >= deadline:
                    raise
                print(json.dumps({"status": "PENDING", "commit": commit, "reason": str(error)}, sort_keys=True), flush=True)
                time.sleep(min(10, max(0, deadline - time.monotonic())))
    except (ci_contract.ContractBlocked, ci_verify.VerificationBlocked, OSError) as error:
        reason = str(error) if isinstance(error, (ci_contract.ContractBlocked, ci_verify.VerificationBlocked)) else "REQUIRED_CI_EVIDENCE_UNAVAILABLE"
        print(json.dumps({"status": "BLOCKED", "reason": reason}, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
