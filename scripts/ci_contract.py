"""Versioned, exact coverage and authenticated confidential-result contracts."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

CONTRACT_VERSION = "git006-test-partition-v2"
PRIVATE_NODES = (
    "tests/test_phase10_position_outcomes.py::test_frozen_window2_fingerprint_unchanged",
    "tests/test_phase10_position_sync.py::test_v1_frozen_window2_temp_copy_is_byte_identical_after_sync",
)
VERIFIER_MANIFEST = "fe93b08445488fab896c2bea830ed73c72fddade423a166cada63d9f6d165cff"
WINDOW2_CONTEXT = "ALFRED / trusted Window 2 v1"
REPOSITORY = "Ondinaryus/alfred-trader"
REPOSITORY_ID = 1388873709
TRUSTED_REPORTER_ID = 164819482
PRIVATE_COUNTS = {"tests": 2, "passed": 2, "failures": 0, "errors": 0, "skipped": 0}


class ContractBlocked(ValueError):
    """Static, non-sensitive reason for a closed verification gate."""


def canonical(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")


def fingerprint(value: object) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def strict_json(raw: bytes) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> dict:
        result: dict = {}
        for key, value in pairs:
            if key in result:
                raise ContractBlocked("DUPLICATE_JSON_FIELD")
            result[key] = value
        return result
    try:
        if len(raw) > 2 * 1024 * 1024:
            raise ContractBlocked("CONTRACT_JSON_TOO_LARGE")
        return json.loads(raw, object_pairs_hook=unique)
    except (ValueError, UnicodeError) as error:
        if isinstance(error, ContractBlocked):
            raise
        raise ContractBlocked("CONTRACT_JSON_INVALID") from None


def object_id(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{40}", value) is None:
        raise ContractBlocked("EXACT_GIT_COMMIT_OR_TREE_REQUIRED")
    return value


def sha256_id(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ContractBlocked("EXACT_SHA256_REQUIRED")
    return value


def load_contract(path: Path) -> dict:
    value = strict_json(path.read_bytes())
    if (not isinstance(value, dict) or set(value) != {"schema", "version", "all_nodes", "private_nodes"}
            or value["schema"] != "ALFRED-CI-TEST-CONTRACT-1" or value["version"] != CONTRACT_VERSION
            or value["private_nodes"] != list(PRIVATE_NODES)):
        raise ContractBlocked("FROZEN_PARTITION_SCOPE_CHANGED")
    nodes = value["all_nodes"]
    if (not isinstance(nodes, list) or not nodes or any(not isinstance(node, str) for node in nodes)
            or nodes != sorted(set(nodes)) or not set(PRIVATE_NODES).issubset(nodes)
            or any(not node.startswith("tests/test_") or ".py::" not in node for node in nodes)):
        raise ContractBlocked("EXACT_UNIQUE_TEST_COLLECTION_REQUIRED")
    if len(nodes) <= len(PRIVATE_NODES):
        raise ContractBlocked("EMPTY_PUBLIC_PARTITION_DENIED")
    return value


def public_nodes(contract: dict) -> list[str]:
    return [node for node in contract["all_nodes"] if node not in PRIVATE_NODES]


def partition(collected: list[str], contract: dict) -> tuple[list[str], list[str]]:
    if len(collected) != len(set(collected)) or sorted(collected) != contract["all_nodes"]:
        raise ContractBlocked("COLLECTED_TESTS_DIFFER_FROM_FROZEN_CONTRACT")
    return public_nodes(contract), list(PRIVATE_NODES)


def validate_public_result(value: dict, contract: dict, commit: str, tree: str) -> None:
    expected_keys = {"schema", "commit", "tree", "contract_sha256", "version", "all_count", "public_count",
                     "public_nodes_sha256", "private_nodes", "private_state", "counts", "full_gate_green"}
    expected = len(public_nodes(contract))
    if (not isinstance(value, dict) or set(value) != expected_keys or value["schema"] != "ALFRED-PUBLIC-CI-RESULT-1"
            or value["commit"] != object_id(commit) or value["tree"] != object_id(tree)
            or value["contract_sha256"] != fingerprint(contract) or value["version"] != CONTRACT_VERSION
            or value["all_count"] != len(contract["all_nodes"]) or value["public_count"] != expected
            or value["public_nodes_sha256"] != fingerprint(public_nodes(contract))
            or value["private_nodes"] != list(PRIVATE_NODES) or value["private_state"] != "PENDING_AUTHENTICATED_LOCAL_VERIFICATION"
            or value["full_gate_green"] is not False
            or any(type(count) is not int for count in value.get("counts", {}).values())
            or value["counts"] != {"tests": expected, "passed": expected, "failures": 0, "errors": 0, "skipped": 0}):
        raise ContractBlocked("PUBLIC_RESULT_NOT_EXACT_COMPLETE_PARTITION")


def validate_attestation(value: dict, contract: dict, commit: str, tree: str) -> None:
    expected_keys = {"schema", "repository_id", "commit", "tree", "contract_sha256", "verifier_manifest_sha256",
                     "private_nodes", "counts", "verified_receipt_sha256", "run_id", "isolation_verified", "runtime"}
    if (not isinstance(value, dict) or set(value) != expected_keys or value["schema"] != "ALFRED-WINDOW2-ATTESTATION-1"
            or value["repository_id"] != REPOSITORY_ID or value["commit"] != object_id(commit) or value["tree"] != object_id(tree)
            or value["contract_sha256"] != fingerprint(contract) or value["verifier_manifest_sha256"] != VERIFIER_MANIFEST
            or value["private_nodes"] != list(PRIVATE_NODES) or value["counts"] != PRIVATE_COUNTS
            or any(type(count) is not int for count in value.get("counts", {}).values())
            or value["isolation_verified"] is not True or value["runtime"] != "NOT_GRANTED"
            or not isinstance(value["run_id"], str) or re.fullmatch(r"[0-9a-fTZ-]{20,64}", value["run_id"]) is None):
        raise ContractBlocked("CONFIDENTIAL_ATTESTATION_SCOPE_OR_RESULT_INVALID")
    sha256_id(value["verified_receipt_sha256"])


def authenticated_status_summary(combined: dict, detailed: list[dict], commit: str) -> dict:
    """Combined status omits creator; resolve only its exact latest status ID.

    The authenticated detailed statuses API supplies creator identity. Matching
    ID and fields prevents accepting an older success or another status context.
    """
    if combined.get("sha") != object_id(commit):
        raise ContractBlocked("AUTHENTICATED_STATUS_COMMIT_MISMATCH")
    current = [row for row in combined.get("statuses", []) if row.get("context") == WINDOW2_CONTEXT]
    if not current:
        return {"sha": commit, "statuses": []}
    if len(current) != 1 or not isinstance(detailed, list):
        raise ContractBlocked("AMBIGUOUS_CONFIDENTIAL_STATUS")
    matches = [row for row in detailed if row.get("id") == current[0].get("id")]
    fields = ("id", "context", "state", "description", "target_url")
    if len(matches) != 1 or any(matches[0].get(key) != current[0].get(key) for key in fields):
        raise ContractBlocked("LATEST_AUTHENTICATED_STATUS_METADATA_MISMATCH")
    return {"sha": commit, "statuses": matches}


def authenticated_comment_id(combined: dict, commit: str) -> tuple[int, dict]:
    if combined.get("sha") != object_id(commit):
        raise ContractBlocked("AUTHENTICATED_STATUS_COMMIT_MISMATCH")
    statuses = [row for row in combined.get("statuses", []) if row.get("context") == WINDOW2_CONTEXT]
    if not statuses:
        raise ContractBlocked("CONFIDENTIAL_AUTHENTICATED_STATUS_PENDING")
    # Combined status returns the latest status for each context. Never accept an
    # older success over a newer pending, failed, or differently authored result.
    if len(statuses) != 1:
        raise ContractBlocked("AMBIGUOUS_CONFIDENTIAL_STATUS")
    status = statuses[0]
    creator = status.get("creator") or {}
    if status.get("state") != "success":
        raise ContractBlocked("CONFIDENTIAL_AUTHENTICATED_STATUS_PENDING")
    if creator.get("id") != TRUSTED_REPORTER_ID or creator.get("login") != "Ondinaryus" or creator.get("type") != "User":
        raise ContractBlocked("UNTRUSTED_CONFIDENTIAL_STATUS_ISSUER")
    pattern = r"https://github\.com/" + re.escape(REPOSITORY) + "/commit/" + re.escape(commit) + r"#commitcomment-([1-9][0-9]*)"
    match = re.fullmatch(pattern, status.get("target_url") or "")
    if match is None:
        raise ContractBlocked("ATTESTATION_COMMENT_URL_NOT_EXACT_COMMIT")
    return int(match.group(1)), status


def validate_authenticated_comment(comment: dict, status: dict, contract: dict, commit: str, tree: str) -> dict:
    creator = comment.get("user") or {}
    if (comment.get("commit_id") != commit or creator.get("id") != TRUSTED_REPORTER_ID
            or creator.get("login") != "Ondinaryus" or creator.get("type") != "User"):
        raise ContractBlocked("UNTRUSTED_OR_STALE_ATTESTATION_COMMENT")
    body = comment.get("body")
    if not isinstance(body, str):
        raise ContractBlocked("ATTESTATION_COMMENT_BODY_INVALID")
    value = strict_json(body.encode("utf-8"))
    validate_attestation(value, contract, commit, tree)
    if status.get("description") != "2/2 PASS; attestation " + fingerprint(value):
        raise ContractBlocked("AUTHENTICATED_ATTESTATION_DIGEST_MISMATCH")
    return value
