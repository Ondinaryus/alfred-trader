"""Exact coverage and authenticated-result regressions use synthetic metadata only."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import ci_contract as contract
from scripts import ci_full_gate as full_gate
from scripts import ci_verify

SHA = "a" * 40
TREE = "b" * 40
PUBLIC = "tests/test_unit.py::test_a"


@pytest.fixture
def manifest():
    return {"schema": "ALFRED-CI-TEST-CONTRACT-1", "version": contract.CONTRACT_VERSION,
            "all_nodes": sorted([*contract.PRIVATE_NODES, PUBLIC]), "private_nodes": list(contract.PRIVATE_NODES)}


@pytest.fixture
def public_result(manifest):
    return {"schema": "ALFRED-PUBLIC-CI-RESULT-1", "commit": SHA, "tree": TREE,
        "contract_sha256": contract.fingerprint(manifest), "version": contract.CONTRACT_VERSION,
        "all_count": 3, "public_count": 1, "public_nodes_sha256": contract.fingerprint([PUBLIC]),
        "private_nodes": list(contract.PRIVATE_NODES), "private_state": "PENDING_AUTHENTICATED_LOCAL_VERIFICATION",
        "counts": {"tests": 1, "passed": 1, "failures": 0, "errors": 0, "skipped": 0}, "full_gate_green": False}


@pytest.fixture
def attestation(manifest):
    return {"schema": "ALFRED-WINDOW2-ATTESTATION-1", "repository_id": contract.REPOSITORY_ID,
        "commit": SHA, "tree": TREE, "contract_sha256": contract.fingerprint(manifest),
        "verifier_manifest_sha256": contract.VERIFIER_MANIFEST, "private_nodes": list(contract.PRIVATE_NODES),
        "counts": dict(contract.PRIVATE_COUNTS), "verified_receipt_sha256": "c" * 64,
        "run_id": "20261105T010203123456Z-abcdef123456", "isolation_verified": True, "runtime": "NOT_GRANTED"}


@pytest.fixture
def authenticated(attestation):
    author = {"id": contract.TRUSTED_REPORTER_ID, "login": "Ondinaryus", "type": "User"}
    url = f"https://github.com/{contract.REPOSITORY}/commit/{SHA}#commitcomment-17"
    status = {"id": 23, "context": contract.WINDOW2_CONTEXT, "state": "success", "creator": dict(author),
              "target_url": url, "description": "2/2 PASS; attestation " + contract.fingerprint(attestation)}
    comment = {"id": 17, "html_url": url, "commit_id": SHA, "user": dict(author), "body": json.dumps(attestation)}
    return {"sha": SHA, "statuses": [status]}, comment


def test_exact_partition_assigns_every_test_without_skips(manifest):
    assert contract.partition([PUBLIC, *contract.PRIVATE_NODES], manifest) == ([PUBLIC], list(contract.PRIVATE_NODES))
    assert len(contract.public_nodes(manifest)) + len(contract.PRIVATE_NODES) == len(manifest["all_nodes"])


@pytest.mark.parametrize("change", ["missing", "extra", "duplicate"])
def test_collection_drift_blocks(manifest, change):
    nodes = list(manifest["all_nodes"])
    if change == "missing":
        nodes.pop()
    elif change == "extra":
        nodes.append("tests/test_unreviewed.py::test_extra")
    else:
        nodes.append(nodes[0])
    with pytest.raises(contract.ContractBlocked, match="COLLECTED"):
        contract.partition(nodes, manifest)


def test_public_plugin_explicitly_reports_external_requirement(manifest, capsys):
    plugin = ci_verify.PublicPartition(manifest)
    items = [SimpleNamespace(nodeid=node) for node in reversed(manifest["all_nodes"])]
    plugin.pytest_collection_modifyitems(None, None, items)
    assert [item.nodeid for item in items] == [PUBLIC]
    output = capsys.readouterr().out
    assert "PENDING_AUTHENTICATED_LOCAL_VERIFICATION" in output and "confidential_required_externally" in output
    with pytest.raises(ci_verify.VerificationBlocked, match="UNDECLARED"):
        plugin.pytest_deselected([])


@pytest.mark.parametrize("change", ["version", "private", "duplicate", "missing_private", "empty_public", "extra_field"])
def test_manifest_cannot_reassign_or_lose_cases(tmp_path, manifest, change):
    value = copy.deepcopy(manifest)
    if change == "version": value["version"] = "unreviewed"
    elif change == "private": value["private_nodes"] = [PUBLIC]
    elif change == "duplicate": value["all_nodes"].append(value["all_nodes"][0])
    elif change == "missing_private": value["all_nodes"].remove(contract.PRIVATE_NODES[0])
    elif change == "empty_public": value["all_nodes"] = list(contract.PRIVATE_NODES)
    else: value["unreviewed"] = True
    path = tmp_path / "manifest.json"
    path.write_bytes(contract.canonical(value))
    with pytest.raises(contract.ContractBlocked):
        contract.load_contract(path)


def test_valid_frozen_manifest_is_loaded(tmp_path, manifest):
    path = tmp_path / "manifest.json"
    path.write_bytes(contract.canonical(manifest))
    assert contract.load_contract(path) == manifest


def test_duplicate_json_keys_block():
    with pytest.raises(contract.ContractBlocked, match="DUPLICATE"):
        contract.strict_json(b'{"commit":"a","commit":"b"}')


@pytest.mark.parametrize("key,value", [("commit", "0" * 40), ("tree", "0" * 40), ("contract_sha256", "0" * 64),
    ("public_count", 2), ("private_state", "PASS"), ("full_gate_green", True),
    ("counts", {"tests": 1, "passed": 0, "failures": 0, "errors": 0, "skipped": 1})])
def test_public_success_cannot_forge_full_or_wrong_revision(public_result, manifest, key, value):
    public_result[key] = value
    with pytest.raises(contract.ContractBlocked):
        contract.validate_public_result(public_result, manifest, SHA, TREE)


@pytest.mark.parametrize("key,value", [("commit", "0" * 40), ("tree", "0" * 40), ("contract_sha256", "0" * 64),
    ("verifier_manifest_sha256", "0" * 64), ("private_nodes", [PUBLIC]), ("isolation_verified", False),
    ("runtime", "GRANTED"), ("verified_receipt_sha256", "invalid"), ("run_id", "../stale"),
    ("counts", {"tests": 2, "passed": 1, "failures": 0, "errors": 0, "skipped": 1})])
def test_private_attestation_rejects_wrong_scope_or_partial_result(attestation, manifest, key, value):
    attestation[key] = value
    with pytest.raises(contract.ContractBlocked):
        contract.validate_attestation(attestation, manifest, SHA, TREE)


def test_private_attestation_rejects_arbitrary_worker_fields(attestation, manifest):
    attestation["raw_stdout"] = "synthetic forbidden field"
    with pytest.raises(contract.ContractBlocked):
        contract.validate_attestation(attestation, manifest, SHA, TREE)


def test_private_counts_are_integer_not_boolean(attestation, manifest):
    attestation["counts"]["failures"] = False
    with pytest.raises(contract.ContractBlocked):
        contract.validate_attestation(attestation, manifest, SHA, TREE)


@pytest.mark.parametrize("change", ["absent", "pending", "wrong_sha", "wrong_author", "wrong_host", "wrong_comment_commit", "duplicate_status"])
def test_unauthenticated_or_stale_status_cannot_open_gate(authenticated, change):
    combined, _ = authenticated
    if change == "absent": combined["statuses"] = []
    elif change == "pending": combined["statuses"][0]["state"] = "pending"
    elif change == "wrong_sha": combined["sha"] = "0" * 40
    elif change == "wrong_author": combined["statuses"][0]["creator"]["id"] = 1
    elif change == "wrong_host": combined["statuses"][0]["target_url"] = "https://unapproved.invalid/17"
    elif change == "wrong_comment_commit": combined["statuses"][0]["target_url"] = combined["statuses"][0]["target_url"].replace(SHA, "0" * 40)
    else: combined["statuses"].append(dict(combined["statuses"][0]))
    with pytest.raises(contract.ContractBlocked):
        contract.authenticated_comment_id(combined, SHA)


@pytest.mark.parametrize("change", ["author", "commit", "digest", "payload", "unknown_field"])
def test_comment_tampering_blocks(authenticated, manifest, change):
    combined, comment = authenticated
    status = combined["statuses"][0]
    if change == "author": comment["user"]["id"] = 1
    elif change == "commit": comment["commit_id"] = "0" * 40
    elif change == "digest": status["description"] = "invented pass"
    else:
        value = json.loads(comment["body"])
        if change == "payload": value["tree"] = "0" * 40
        else: value["raw_log"] = "unapproved output"
        comment["body"] = json.dumps(value)
    with pytest.raises(contract.ContractBlocked):
        contract.validate_authenticated_comment(comment, status, manifest, SHA, TREE)


def test_authenticated_same_sha_results_cover_every_case(authenticated, public_result, manifest, monkeypatch):
    combined, comment = authenticated
    summary = copy.deepcopy(combined)
    summary["statuses"][0].pop("creator")  # Real combined-status API shape.
    detailed = copy.deepcopy(combined["statuses"])
    def get(path):
        assert path in (f"/commits/{SHA}/status", f"/commits/{SHA}/statuses?per_page=100", "/comments/17")
        if path.endswith("/status"): return summary
        if "/statuses?" in path: return detailed
        return comment
    monkeypatch.setattr(full_gate, "github_get", get)
    result = full_gate.verify_once(public_result, manifest, SHA, TREE)
    assert result["all_passed"] == 3 and result["public_passed"] == 1 and result["confidential_passed"] == 2
    assert result["full_gate_green"] is True and result["skipped"] == 0
    detailed[0]["creator"]["id"] = 1
    with pytest.raises(contract.ContractBlocked, match="UNTRUSTED"):
        full_gate.verify_once(public_result, manifest, SHA, TREE)
    detailed[0]["id"] = 999  # An older/different result cannot supply issuer metadata.
    with pytest.raises(contract.ContractBlocked, match="METADATA_MISMATCH"):
        full_gate.verify_once(public_result, manifest, SHA, TREE)


def test_comment_identity_not_just_its_body_is_required(authenticated, public_result, manifest, monkeypatch):
    combined, comment = authenticated
    comment["id"] = 18
    monkeypatch.setattr(full_gate, "github_get", lambda path: combined if path.endswith("/status") else
                        combined["statuses"] if "/statuses?" in path else comment)
    with pytest.raises(contract.ContractBlocked, match="COMMENT_IDENTITY"):
        full_gate.verify_once(public_result, manifest, SHA, TREE)


def test_readonly_client_needs_authentication_and_never_follows_arbitrary_paths(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    with pytest.raises(contract.ContractBlocked, match="AUTHENTICATED_GITHUB_READ_REQUIRED"):
        full_gate.github_get(f"/commits/{SHA}/status")
    with pytest.raises(contract.ContractBlocked, match="INVALID_GITHUB_READ_PATH"):
        full_gate.github_get("https://unapproved.invalid/credentials")


def test_public_runner_never_requires_private_input_and_binds_output(tmp_path, manifest, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    path = tmp_path / "contract.json"
    path.write_bytes(contract.canonical(manifest))
    report, result = tmp_path / "junit.xml", tmp_path / "result.json"
    monkeypatch.setattr(ci_verify, "git_identity", lambda root, commit: (SHA, TREE))
    monkeypatch.setattr(ci_verify, "verify_window2_fixture", lambda path: pytest.fail("public tests must not access private input"))
    def run(arguments, plugins):
        items = [SimpleNamespace(nodeid=node) for node in manifest["all_nodes"]]
        plugins[0].pytest_collection_modifyitems(None, None, items)
        assert [item.nodeid for item in items] == [PUBLIC]
        report.write_text('<testsuites><testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="tests.test_unit" name="test_a"/></testsuite></testsuites>', encoding="utf-8")
        return 0
    monkeypatch.setattr(pytest, "main", run)
    assert ci_verify.run_public_suite(root, path, SHA, result, report, basetemp=tmp_path / "runtime") == 0
    value = contract.strict_json(result.read_bytes())
    contract.validate_public_result(value, manifest, SHA, TREE)
    assert value["full_gate_green"] is False and value["private_state"].startswith("PENDING")


def test_public_runner_refuses_private_fixture_presence(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    (tmp_path / "data/phase10_shadow_evidence.sqlite3").write_bytes(b"synthetic not private")
    with pytest.raises(ci_verify.VerificationBlocked, match="PRIVATE_INPUT_PRESENT"):
        ci_verify.run_public_suite(tmp_path, tmp_path / "none", SHA, tmp_path / "out", tmp_path / "xml")


def test_public_cli_requires_explicit_revision_and_contract(tmp_path, capsys):
    assert ci_verify.main(["--root", str(tmp_path), "--public"]) == 2
    assert "EXPLICIT_CONTRACT_COMMIT" in capsys.readouterr().err
