"""GIT-006 regressions: synthetic API metadata only, never tag/release requests."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import ci_contract, ci_full_gate, ci_release_gate, ci_verify
from test_ci_split_contract import SHA, TREE, manifest, public_result, attestation, authenticated

RUN = "123"
ATTEMPT = "1"
WORKFLOW = "Ondinaryus/alfred-trader/.github/workflows/ci.yml@refs/pull/1/merge"


@pytest.fixture
def evidence(manifest, public_result, authenticated, monkeypatch):
    raw = ci_contract.canonical(public_result)
    combined, comment = authenticated
    run = {"id": 123, "run_attempt": 1, "head_sha": SHA, "event": "pull_request",
           "path": ".github/workflows/ci.yml", "status": "in_progress", "conclusion": None,
           "repository": {"id": ci_contract.REPOSITORY_ID, "full_name": ci_contract.REPOSITORY, "private": True}}
    artifact = {"id": 7, "name": "public-test-result-123", "expired": False,
                "workflow_run": {"id": 123, "head_sha": SHA, "repository_id": ci_contract.REPOSITORY_ID,
                                 "head_repository_id": ci_contract.REPOSITORY_ID}}
    inventory = {"total_count": 1, "artifacts": [artifact]}
    calls = []
    def get(path):
        calls.append(path)
        if path == "/actions/runs/123": return run
        if path == "/actions/runs/123/artifacts?per_page=100": return inventory
        if path == f"/commits/{SHA}/status": return combined
        if path == f"/commits/{SHA}/statuses?per_page=100": return combined["statuses"]
        if path == "/comments/17": return comment
        pytest.fail("Unexpected API access: " + path)
    monkeypatch.setattr(ci_full_gate, "github_get", get)
    gate = ci_release_gate.FullGateBinding(SHA, RUN, ATTEMPT, hashlib.sha256(raw).hexdigest())
    return SimpleNamespace(raw=raw, contract=manifest, public=public_result, gate=gate,
                           run=run, artifact=artifact, inventory=inventory, combined=combined, comment=comment, calls=calls)


def verify(evidence, **changes):
    values = dict(run_id=RUN, run_attempt=ATTEMPT, workflow_ref=WORKFLOW, event="pull_request", gate=evidence.gate)
    values.update(changes)
    return ci_release_gate.verify_artifact(evidence.raw, evidence.contract, SHA, TREE, **values)


def test_exact_run_sha_bytes_and_authenticated_full_gate_are_all_required(evidence):
    result = verify(evidence)
    assert result["full_gate_green"] is True
    assert result["run_id"] == 123 and result["run_attempt"] == 1 and result["artifact_id"] == 7
    assert result["all_passed"] == 3 and result["confidential_passed"] == 2
    assert result["public_result_sha256"] == hashlib.sha256(evidence.raw).hexdigest()
    assert result["release_created"] is False
    assert evidence.calls == ["/actions/runs/123", "/actions/runs/123/artifacts?per_page=100",
                              f"/commits/{SHA}/status", f"/commits/{SHA}/statuses?per_page=100", "/comments/17"]


@pytest.mark.parametrize("field,value", [("commit", "0" * 40), ("run_id", "124"), ("run_attempt", "2"),
    ("public_result_sha256", ""), ("commit", ""), ("run_id", ""), ("run_attempt", "")])
def test_public_success_without_current_full_gate_outputs_cannot_release(evidence, field, value):
    with pytest.raises(ci_contract.ContractBlocked):
        verify(evidence, gate=replace(evidence.gate, **{field: value}))
    assert evidence.calls == []


@pytest.mark.parametrize("run,attempt", [("", "1"), ("123", ""), ("0", "1"), ("123", "01"),
                                       ("123\nX=1", "1"), ("-1", "1")])
def test_run_and_attempt_are_explicit_noninjectable_identifiers(evidence, run, attempt):
    with pytest.raises(ci_contract.ContractBlocked):
        verify(evidence, run_id=run, run_attempt=attempt)


@pytest.mark.parametrize("mutation", ["whitespace", "payload", "truncated"])
def test_any_artifact_byte_change_after_full_gate_is_rejected(evidence, mutation):
    evidence.raw = evidence.raw + b" " if mutation == "whitespace" else (
        evidence.raw.replace(b"PENDING", b"SUCCESS") if mutation == "payload" else evidence.raw[:-5])
    with pytest.raises(ci_contract.ContractBlocked, match="BYTES_CHANGED"):
        verify(evidence)
    assert evidence.calls == []


@pytest.mark.parametrize("field,value", [("commit", "0" * 40), ("tree", "0" * 40),
    ("contract_sha256", "0" * 64), ("full_gate_green", True),
    ("counts", {"tests": 1, "passed": 0, "failures": 0, "errors": 0, "skipped": 1})])
def test_hashed_but_wrong_sha_contract_or_partial_public_payload_is_rejected(evidence, field, value):
    evidence.public[field] = value
    evidence.raw = ci_contract.canonical(evidence.public)
    evidence.gate = replace(evidence.gate, public_result_sha256=hashlib.sha256(evidence.raw).hexdigest())
    with pytest.raises(ci_contract.ContractBlocked):
        verify(evidence)


@pytest.mark.parametrize("raw", [b"", b"{broken", b"[]", b'{"commit":"a","commit":"b"}'])
def test_hashed_but_corrupt_or_ambiguous_json_is_rejected(evidence, raw):
    evidence.raw = raw
    evidence.gate = replace(evidence.gate, public_result_sha256=hashlib.sha256(raw).hexdigest())
    with pytest.raises(ci_contract.ContractBlocked):
        verify(evidence)


@pytest.mark.parametrize("field,value", [("id", 124), ("run_attempt", 2), ("head_sha", "0" * 40),
    ("event", "workflow_dispatch"), ("path", ".github/workflows/other.yml"),
    ("repository", {"id": 1, "full_name": ci_contract.REPOSITORY, "private": True}),
    ("repository", {"id": ci_contract.REPOSITORY_ID, "full_name": "wrong/repo", "private": True}),
    ("repository", {"id": ci_contract.REPOSITORY_ID, "full_name": ci_contract.REPOSITORY, "private": False}),
    ("status", "queued")])
def test_authenticated_run_metadata_must_match_source_and_current_attempt(evidence, field, value):
    evidence.run[field] = value
    with pytest.raises(ci_contract.ContractBlocked, match="RUN_METADATA"):
        verify(evidence)


def test_a_failed_completed_run_is_not_release_evidence(evidence):
    evidence.run.update(status="completed", conclusion="failure")
    with pytest.raises(ci_contract.ContractBlocked, match="RUN_METADATA"):
        verify(evidence)
    evidence.run["conclusion"] = "success"
    assert verify(evidence)["full_gate_green"] is True


@pytest.mark.parametrize("change", ["absent", "duplicate", "old_name", "other_run_name", "expired",
    "origin_sha", "origin_run", "origin_repository", "origin_head_repository", "missing_origin", "pagination"])
def test_missing_wrong_run_expired_or_ambiguous_artifact_fails_closed(evidence, change):
    if change == "absent": evidence.inventory.update(total_count=0, artifacts=[])
    elif change == "duplicate": evidence.inventory.update(total_count=2, artifacts=[evidence.artifact, dict(evidence.artifact)])
    elif change == "old_name": evidence.artifact["name"] = "pytest-summary-123"
    elif change == "other_run_name": evidence.artifact["name"] = "public-test-result-124"
    elif change == "expired": evidence.artifact["expired"] = True
    elif change == "missing_origin": evidence.artifact.pop("workflow_run")
    elif change == "pagination": evidence.inventory["total_count"] = 101
    else:
        field = {"origin_sha": "head_sha", "origin_run": "id", "origin_repository": "repository_id",
                 "origin_head_repository": "head_repository_id"}[change]
        evidence.artifact["workflow_run"][field] = "0" * 40 if field == "head_sha" else 1
    with pytest.raises(ci_contract.ContractBlocked):
        verify(evidence)


@pytest.mark.parametrize("change", ["absent", "pending", "untrusted_issuer", "wrong_comment_sha", "digest"])
def test_public_artifact_and_outputs_never_substitute_for_authenticated_private_result(evidence, change):
    if change == "absent": evidence.combined["statuses"] = []
    elif change == "pending": evidence.combined["statuses"][0]["state"] = "pending"
    elif change == "untrusted_issuer": evidence.combined["statuses"][0]["creator"]["id"] = 1
    elif change == "wrong_comment_sha": evidence.comment["commit_id"] = "0" * 40
    else: evidence.combined["statuses"][0]["description"] = "invented public-only pass"
    with pytest.raises(ci_contract.ContractBlocked):
        verify(evidence)


@pytest.mark.parametrize("workflow,event", [("other/repo/.github/workflows/ci.yml@refs/heads/main", "push"),
    ("Ondinaryus/alfred-trader/.github/workflows/other.yml@refs/tags/v1.0.0", "push"),
    ("Ondinaryus/alfred-trader/.github/workflows/release.yml@refs/heads/main", "push"),
    ("Ondinaryus/alfred-trader/.github/workflows/release.yml@refs/tags/v1.0.0", "pull_request")])
def test_workflow_identity_and_release_tag_scope_are_not_inferred(evidence, workflow, event):
    with pytest.raises(ci_contract.ContractBlocked, match="WORKFLOW_SCOPE"):
        verify(evidence, workflow_ref=workflow, event=event)


def test_reusable_release_caller_uses_the_same_run_not_the_old_pr_run(evidence):
    evidence.run.update(path=".github/workflows/release.yml", event="push")
    assert verify(evidence, workflow_ref="Ondinaryus/alfred-trader/.github/workflows/release.yml@refs/tags/v1.0.0",
                  event="push")["artifact_id"] == 7


@pytest.mark.parametrize("change", ["missing", "extra_file", "wrong_name", "oversized", "reparse"])
def test_local_artifact_layout_is_bounded_regular_and_complete(tmp_path, monkeypatch, change):
    path = tmp_path / "public-ci-result.json"
    if change != "missing": path.write_bytes(b"{}")
    if change == "extra_file": (tmp_path / "unexpected.txt").write_bytes(b"x")
    elif change == "wrong_name": path = tmp_path / "other.json"; path.write_bytes(b"{}")
    elif change == "oversized": path.write_bytes(b"x" * 32769)
    elif change == "reparse":
        original = Path.lstat
        monkeypatch.setattr(Path, "lstat", lambda self: SimpleNamespace(st_mode=0, st_file_attributes=1024)
                            if self == path else original(self))
    with pytest.raises((ci_contract.ContractBlocked, OSError)):
        ci_release_gate.read_public_artifact(path)


@pytest.mark.parametrize("authenticated_success", [True, False])
def test_full_gate_outputs_exist_only_after_authenticated_success(evidence, tmp_path, monkeypatch, authenticated_success):
    raw_file, contract_file, output = tmp_path / "public.json", tmp_path / "contract.json", tmp_path / "outputs"
    raw_file.write_bytes(evidence.raw)
    contract_file.write_bytes(ci_contract.canonical(evidence.contract))
    monkeypatch.setattr(ci_verify, "git_identity", lambda *_: (SHA, TREE))
    for key, value in {"GITHUB_REPOSITORY": ci_contract.REPOSITORY, "GITHUB_RUN_ID": RUN, "GITHUB_RUN_ATTEMPT": ATTEMPT}.items():
        monkeypatch.setenv(key, value)
    if not authenticated_success: evidence.combined["statuses"] = []
    code = ci_full_gate.main(["--contract", str(contract_file), "--public-result", str(raw_file), "--commit", SHA,
                              "--github-output", str(output)])
    if authenticated_success:
        assert code == 0
        values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        assert values == {"verified_commit": SHA, "verified_run_id": RUN, "verified_run_attempt": ATTEMPT,
                          "public_result_sha256": hashlib.sha256(evidence.raw).hexdigest()}
    else:
        assert code == 2 and not output.exists()


def test_full_gate_rejects_missing_workflow_context_before_emitting_outputs(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    with pytest.raises(ci_contract.ContractBlocked):
        ci_full_gate.workflow_outputs(tmp_path / "outputs", SHA, b"{}")
    assert not (tmp_path / "outputs").exists()


def test_cli_verifies_before_writing_a_sanitized_full_test_summary(evidence, tmp_path, monkeypatch, capsys):
    download = tmp_path / "download"
    download.mkdir()
    public = download / "public-ci-result.json"
    public.write_bytes(evidence.raw)
    contract = tmp_path / "contract.json"
    contract.write_bytes(ci_contract.canonical(evidence.contract))
    output = tmp_path / "outputs"
    monkeypatch.setattr(ci_verify, "git_identity", lambda *_: (SHA, TREE))
    args = ["--contract", str(contract), "--public-result", str(public), "--commit", SHA, "--run-id", RUN,
            "--run-attempt", ATTEMPT, "--workflow-ref", WORKFLOW, "--event", "pull_request",
            "--gate-commit", SHA, "--gate-run-id", RUN, "--gate-run-attempt", ATTEMPT,
            "--gate-public-sha256", evidence.gate.public_result_sha256, "--github-output", str(output)]
    assert ci_release_gate.main(args) == 0
    assert output.read_text() == "test_summary=3 passed (1 public + 2 authenticated confidential)\n"
    assert json.loads(capsys.readouterr().out)["release_created"] is False
    public.write_bytes(b"tampered")
    before = output.read_bytes()
    assert ci_release_gate.main(args) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "BLOCKED" in captured.err
    assert output.read_bytes() == before


def test_release_workflow_consumes_same_run_json_only_after_reusable_full_gate():
    root = Path(__file__).resolve().parents[1]
    release = (root / ".github/workflows/release.yml").read_text()
    ci = (root / ".github/workflows/ci.yml").read_text()
    assert "needs: verify" in release and "uses: ./.github/workflows/ci.yml" in release
    assert "name: public-test-result-${{ github.run_id }}" in release
    assert "run-id: ${{ github.run_id }}" in release and "ref: ${{ github.sha }}" in release
    assert "pytest-summary-" not in release and "pytest-summary.txt" not in release
    assert release.index("python scripts/ci_release_gate.py") < release.index("gh release create")
    for field in ("verified_commit", "verified_run_id", "verified_run_attempt", "public_result_sha256"):
        assert "needs.verify.outputs." + field in release
        assert "jobs.full-gate.outputs." + field in ci
    assert "--github-output \"$GITHUB_OUTPUT\"" in ci
    assert "python scripts/ci_release_gate.py" in ci and "without releasing" in ci
    assert "continue-on-error" not in ci + release and "always()" not in release
    assert "contents: write" not in ci and "secrets." not in ci + release


def test_v2_contract_preserves_every_old_required_test_and_exact_private_partition():
    root = Path(__file__).resolve().parents[1]
    old = json.loads((root / "docs/CI_TEST_CONTRACT_V1.json").read_bytes())
    current = ci_contract.load_contract(root / "docs/CI_TEST_CONTRACT_V2.json")
    assert len(old["all_nodes"]) == 1133
    assert set(old["all_nodes"]).issubset(current["all_nodes"])
    assert current["private_nodes"] == old["private_nodes"] == list(ci_contract.PRIVATE_NODES)
    added = set(current["all_nodes"]) - set(old["all_nodes"])
    assert added and all(node.startswith("tests/test_ci_release_gate.py::") for node in added)
