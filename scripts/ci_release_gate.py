"""Read-only exact-run release artifact validation; never creates a release/tag."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import stat
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import ci_contract, ci_full_gate, ci_verify

PUBLIC_FILE = "public-ci-result.json"
WORKFLOWS = {".github/workflows/ci.yml", ".github/workflows/release.yml"}


def positive_id(value: str) -> int:
    if not isinstance(value, str) or re.fullmatch(r"[1-9][0-9]{0,19}", value) is None:
        raise ci_contract.ContractBlocked("EXACT_WORKFLOW_RUN_AND_ATTEMPT_REQUIRED")
    return int(value)


@dataclass(frozen=True)
class FullGateBinding:
    commit: str
    run_id: str
    run_attempt: str
    public_result_sha256: str


def read_public_artifact(path: Path) -> bytes:
    """Accept only the one bounded regular JSON member in the download directory."""
    if path.name != PUBLIC_FILE or ".." in path.parts:
        raise ci_contract.ContractBlocked("PUBLIC_ARTIFACT_FILE_LAYOUT_INVALID")
    for item in (path, *path.absolute().parents):
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            raise ci_contract.ContractBlocked("PUBLIC_ARTIFACT_LINK_DENIED")
    if not path.is_file() or path.stat().st_size > 32768 or set(path.parent.iterdir()) != {path}:
        raise ci_contract.ContractBlocked("PUBLIC_ARTIFACT_FILE_LAYOUT_INVALID")
    return path.read_bytes()


def verify_artifact(public_raw: bytes, contract: dict, commit: str, tree: str, *,
                    run_id: str, run_attempt: str, workflow_ref: str, event: str,
                    gate: FullGateBinding) -> dict:
    """Public PASS alone is insufficient: verify full-gate outputs and fresh auth."""
    run, attempt = positive_id(run_id), positive_id(run_attempt)
    ci_contract.object_id(commit)
    ci_contract.object_id(tree)
    if (gate.commit != commit or gate.run_id != run_id or gate.run_attempt != run_attempt):
        raise ci_contract.ContractBlocked("AUTHENTICATED_FULL_GATE_RUN_BINDING_REQUIRED")
    ci_contract.sha256_id(gate.public_result_sha256)
    if hashlib.sha256(public_raw).hexdigest() != gate.public_result_sha256:
        raise ci_contract.ContractBlocked("PUBLIC_ARTIFACT_BYTES_CHANGED_AFTER_FULL_GATE")
    public = ci_contract.strict_json(public_raw)
    ci_contract.validate_public_result(public, contract, commit, tree)
    prefix = ci_contract.REPOSITORY + "/"
    workflow, separator, ref = workflow_ref.removeprefix(prefix).partition("@")
    if (not workflow_ref.startswith(prefix) or workflow not in WORKFLOWS or not separator or not ref
            or event not in {"push", "pull_request", "workflow_dispatch"}
            or workflow == ".github/workflows/release.yml" and (event != "push" or not ref.startswith("refs/tags/v"))):
        raise ci_contract.ContractBlocked("RELEASE_ARTIFACT_WORKFLOW_SCOPE_INVALID")
    metadata = ci_full_gate.github_get("/actions/runs/" + str(run))
    repository = metadata.get("repository") or {}
    if (type(metadata.get("id")) is not int or metadata["id"] != run
            or type(metadata.get("run_attempt")) is not int or metadata["run_attempt"] != attempt
            or metadata.get("head_sha") != commit or metadata.get("event") != event
            or metadata.get("path", "").split("@", 1)[0] != workflow
            or repository.get("id") != ci_contract.REPOSITORY_ID
            or repository.get("full_name") != ci_contract.REPOSITORY or repository.get("private") is not True
            or metadata.get("status") not in {"in_progress", "completed"}
            or metadata.get("status") == "completed" and metadata.get("conclusion") != "success"):
        raise ci_contract.ContractBlocked("PUBLIC_ARTIFACT_CI_RUN_METADATA_MISMATCH")
    inventory = ci_full_gate.github_get("/actions/runs/" + str(run) + "/artifacts?per_page=100")
    artifacts = inventory.get("artifacts")
    if (not isinstance(artifacts, list) or type(inventory.get("total_count")) is not int
            or inventory["total_count"] != len(artifacts)):
        raise ci_contract.ContractBlocked("PUBLIC_ARTIFACT_INVENTORY_INCOMPLETE")
    matches = [row for row in artifacts if row.get("name") == "public-test-result-" + run_id]
    if len(matches) != 1:
        raise ci_contract.ContractBlocked("EXACT_SAME_RUN_PUBLIC_ARTIFACT_REQUIRED")
    artifact = matches[0]
    origin = artifact.get("workflow_run") or {}
    if (artifact.get("expired") is not False or type(artifact.get("id")) is not int or artifact["id"] <= 0
            or origin.get("id") != run or origin.get("head_sha") != commit
            or origin.get("repository_id") != ci_contract.REPOSITORY_ID
            or origin.get("head_repository_id") != ci_contract.REPOSITORY_ID):
        raise ci_contract.ContractBlocked("PUBLIC_ARTIFACT_ORIGIN_OR_EXPIRY_INVALID")
    # Recheck GitHub-authenticated confidential evidence; a copied public JSON or
    # an old successful CI run can never satisfy this gate by itself.
    result = ci_full_gate.verify_once(public, contract, commit, tree)
    return {**result, "release_artifact_contract": "git006-release-artifact-v1", "run_id": run,
            "run_attempt": attempt, "artifact_id": artifact["id"],
            "public_result_sha256": gate.public_result_sha256, "release_created": False}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--public-result", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True)
    parser.add_argument("--workflow-ref", required=True)
    parser.add_argument("--event", required=True)
    parser.add_argument("--gate-commit", required=True)
    parser.add_argument("--gate-run-id", required=True)
    parser.add_argument("--gate-run-attempt", required=True)
    parser.add_argument("--gate-public-sha256", required=True)
    parser.add_argument("--github-output", type=Path)
    args = parser.parse_args(argv)
    try:
        commit, tree = ci_verify.git_identity(args.root, args.commit)
        contract = ci_contract.load_contract(args.contract)
        raw = read_public_artifact(args.public_result)
        gate = FullGateBinding(args.gate_commit, args.gate_run_id, args.gate_run_attempt, args.gate_public_sha256)
        result = verify_artifact(raw, contract, commit, tree, run_id=args.run_id, run_attempt=args.run_attempt,
                                 workflow_ref=args.workflow_ref, event=args.event, gate=gate)
        if args.github_output is not None:
            summary = f"{result['all_passed']} passed ({result['public_passed']} public + 2 authenticated confidential)"
            with args.github_output.open("a", encoding="ascii", newline="\n") as stream:
                stream.write("test_summary=" + summary + "\n")
        print(json.dumps(result, sort_keys=True))
        return 0
    except (ci_contract.ContractBlocked, ci_verify.VerificationBlocked, OSError, ValueError, TypeError, KeyError, AttributeError):
        print(json.dumps({"status": "BLOCKED", "reason": "RELEASE_ARTIFACT_OR_AUTHENTICATED_FULL_GATE_INVALID"}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
