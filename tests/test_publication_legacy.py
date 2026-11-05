"""Real local Git fixtures for the exact immutable-legacy classification.

Fixture commits/credential strings are synthetic tests, never human approvals.
No service is installed, executed or activated by these tests.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace

import pytest

from scripts import publication_policy as policy

ROOT = Path(__file__).resolve().parents[1]
PATHS = tuple(policy.IMMUTABLE_LEGACY_EVIDENCE)


def git(repository: Path, *args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=repository, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Synthetic Policy Fixture")
    git(root, "config", "user.email", "policy-fixture@example.invalid")
    for path in PATHS:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / path).read_bytes())
    (root / ".gitattributes").write_bytes((ROOT / ".gitattributes").read_bytes())
    git(root, "add", "--", ".gitattributes", *PATHS)
    git(root, "commit", "-q", "-m", "synthetic immutable legacy fixture")
    return root


def test_revision_is_exactly_two_original_path_blob_hash_mode_pins() -> None:
    assert policy.IMMUTABLE_LEGACY_POLICY_VERSION == "publication-immutable-legacy-evidence-v1"
    assert set(PATHS) == {
        "deploy/systemd/alfred-derivatives.service", "deploy/systemd/alfred-shadow.service",
    }
    for path, pin in policy.IMMUTABLE_LEGACY_EVIDENCE.items():
        raw = (ROOT / path).read_bytes()
        assert pin["mode"] == "100644"
        assert hashlib.sha256(raw).hexdigest() == pin["sha256"]
        assert hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() == pin["blob_oid"]


@pytest.mark.parametrize("context", ("worktree", "index", "commit", "history"))
def test_original_bytes_pass_all_actual_snapshot_contexts(repository: Path, context: str) -> None:
    if context == "worktree":
        policy.scan_worktree_paths(repository, PATHS)
    elif context == "index":
        policy.scan_index_paths(repository, PATHS)
    elif context == "commit":
        manifest = policy.build_commit_manifest(repository, "HEAD")
        assert {item["path"] for item in manifest["files"]} == {".gitattributes", *PATHS}
    else:
        policy.scan_git_history(repository)


@pytest.mark.parametrize("context", ("worktree", "index", "commit"))
@pytest.mark.parametrize("mutation", ("append", "CRLF", "truncate"))
def test_changed_legacy_bytes_are_not_whitelisted(repository: Path, context: str, mutation: str) -> None:
    path = PATHS[0]
    raw = (repository / path).read_bytes()
    changed = raw + b"\n" if mutation == "append" else (raw.replace(b"\n", b"\r\n") if mutation == "CRLF" else raw[1:])
    assert changed != raw
    (repository / path).write_bytes(changed)
    if context != "worktree":
        git(repository, "add", "--", path)
    if context == "commit":
        git(repository, "commit", "-q", "-m", "synthetic forbidden legacy change")
    with pytest.raises(policy.PolicyError, match="Immutable legacy evidence bytes changed"):
        if context == "worktree":
            policy.scan_worktree_paths(repository, (path,))
        elif context == "index":
            policy.scan_index_paths(repository, (path,))
        else:
            policy.build_commit_manifest(repository, "HEAD")


@pytest.mark.parametrize("context", ("worktree", "index", "commit"))
def test_legacy_deletion_is_not_an_implicit_feature_drop(repository: Path, context: str) -> None:
    path = PATHS[0]
    (repository / path).unlink()
    if context != "worktree":
        git(repository, "add", "-u", "--", path)
    if context == "commit":
        git(repository, "commit", "-q", "-m", "synthetic forbidden legacy deletion")
    with pytest.raises(policy.PolicyError, match="Immutable legacy evidence"):
        if context == "worktree":
            policy.scan_worktree_paths(repository, (path,))
        elif context == "index":
            policy.scan_index_paths(repository, (path,))
        else:
            policy.build_commit_manifest(repository, "HEAD")


@pytest.mark.parametrize("context", ("worktree", "index", "commit", "history"))
def test_executable_git_mode_is_denied_even_for_identical_bytes(repository: Path, context: str) -> None:
    path = PATHS[0]
    git(repository, "update-index", "--chmod=+x", "--", path)
    if context in {"commit", "history"}:
        git(repository, "commit", "-q", "-m", "synthetic forbidden executable mode")
    with pytest.raises(policy.PolicyError, match="Immutable legacy evidence"):
        if context == "worktree":
            policy.scan_worktree_paths(repository, (path,))
        elif context == "index":
            policy.scan_index_paths(repository, (path,))
        elif context == "commit":
            policy.build_commit_manifest(repository, "HEAD")
        else:
            policy.scan_git_history(repository)


@pytest.mark.parametrize("context", ("worktree", "index", "commit"))
def test_byte_conversion_or_filter_reenable_is_denied(repository: Path, context: str) -> None:
    attrs = repository / ".gitattributes"
    attrs.write_bytes(attrs.read_bytes() + b"\n/deploy/systemd/alfred-derivatives.service text eol=crlf\n")
    if context != "worktree":
        git(repository, "add", "--", ".gitattributes")
    if context == "commit":
        git(repository, "commit", "-q", "-m", "synthetic forbidden conversion rule")
    with pytest.raises(policy.PolicyError, match="disabled byte conversion and filters"):
        if context == "worktree":
            policy.scan_worktree_paths(repository, (PATHS[0],))
        elif context == "index":
            policy.scan_index_paths(repository, (PATHS[0],))
        else:
            policy._assert_legacy_commit(repository, "HEAD", PATHS[0], (repository / PATHS[0]).read_bytes())


def test_checkout_conversion_settings_do_not_change_pinned_legacy_bytes(repository: Path) -> None:
    before = {path: (repository / path).read_bytes() for path in PATHS}
    for path in PATHS:
        (repository / path).unlink()
    git(repository, "-c", "core.autocrlf=true", "checkout", "--", *PATHS)
    for path in PATHS:
        assert (repository / path).read_bytes() == before[path]


def test_legacy_parent_reparse_point_fails_closed(repository: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    parent = repository / "deploy"
    original = Path.lstat
    def reparse(path: Path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path == parent:
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_file_attributes=0x400)
        return info
    monkeypatch.setattr(Path, "lstat", reparse)
    with pytest.raises(policy.PolicyError, match="symlink or reparse point"):
        policy.scan_worktree_paths(repository, (PATHS[0],))


def test_bad_historical_version_still_denies_after_restoring_original_bytes(repository: Path) -> None:
    path = PATHS[0]
    original = (repository / path).read_bytes()
    (repository / path).write_bytes(original + b"# synthetic historical mutation\n")
    git(repository, "add", "--", path)
    git(repository, "commit", "-q", "-m", "synthetic forbidden historical version")
    (repository / path).write_bytes(original)
    git(repository, "add", "--", path)
    git(repository, "commit", "-q", "-m", "restore fixture tip only")
    with pytest.raises(policy.PolicyError, match="Immutable legacy evidence bytes changed"):
        policy.scan_git_history(repository)


def test_other_ref_bad_mode_cannot_hide_behind_clean_current_branch(repository: Path) -> None:
    git(repository, "checkout", "-q", "-b", "synthetic-bad-mode")
    # Linux tracks executable bits; align the disposable worktree with the
    # staged mode so the later checkout tests policy, not a dirty-mode conflict.
    target = repository / PATHS[0]
    target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    git(repository, "update-index", "--chmod=+x", "--", PATHS[0])
    git(repository, "commit", "-q", "-m", "synthetic forbidden historical mode")
    git(repository, "checkout", "-q", "main")
    assert git(repository, "status", "--porcelain=v1") == b""
    assert git(repository, "ls-files", "--stage", "--", PATHS[0]).split()[0] == b"100644"
    assert git(repository, "ls-tree", "synthetic-bad-mode", "--", PATHS[0]).split()[0] == b"100755"
    with pytest.raises(policy.PolicyError, match="forbidden historical type or mode"):
        policy.scan_git_history(repository)


def test_deleted_alias_with_same_blob_never_borrows_legacy_classification(repository: Path) -> None:
    alias = "deploy/systemd/borrowed.service"
    target = repository / alias
    target.write_bytes((repository / PATHS[0]).read_bytes())
    git(repository, "add", "--", alias)
    git(repository, "commit", "-q", "-m", "synthetic forbidden same-blob alias")
    target.unlink()
    git(repository, "add", "-u", "--", alias)
    git(repository, "commit", "-q", "-m", "delete fixture alias from tip only")
    with pytest.raises(policy.PolicyError, match="Protected or unclassified paths") as captured:
        policy.scan_git_history(repository)
    assert alias in str(captured.value)


@pytest.mark.parametrize("context", ("worktree", "index", "history", "commit"))
def test_credential_detection_still_runs_on_exact_legacy_bytes(repository: Path, context: str, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = (repository / PATHS[0]).read_bytes()
    manifest = policy.build_commit_manifest(repository, "HEAD")
    inspected = []
    def detector(content: bytes) -> bool:
        inspected.append(hashlib.sha256(content).hexdigest())
        return content == raw
    monkeypatch.setattr(policy, "_content_has_secret", detector)
    with pytest.raises(policy.PolicyError, match="Potential secret material"):
        if context == "worktree":
            policy.scan_worktree_paths(repository, PATHS)
        elif context == "index":
            policy.scan_index_paths(repository, PATHS)
        elif context == "history":
            policy.scan_git_history(repository)
        else:
            policy.verify_commit(repository, manifest)
    assert hashlib.sha256(raw).hexdigest() in inspected


def test_real_credential_pattern_in_mutated_legacy_file_is_not_exempt(repository: Path) -> None:
    raw = (repository / PATHS[0]).read_bytes()
    material = "gh" + "p_" + "SYNTHETIC" * 4
    (repository / PATHS[0]).write_bytes(raw + ("# " + material + "\n").encode())
    with pytest.raises(policy.PolicyError) as captured:
        policy.scan_worktree_paths(repository, (PATHS[0],))
    assert material not in str(captured.value)


@pytest.mark.parametrize("path", (
    "deploy/systemd/new.service", "deploy/systemd/ALFRED-shadow.service",
    "deploy/containers/compose.yml", "prototypes/checkpoint251e5s/protocol.py",
    "data/runtime.sqlite3", "credentials/new.json", "artifacts/new/model.joblib",
))
def test_no_directory_wide_deployment_prototype_or_data_allowance(path: str) -> None:
    with pytest.raises(policy.PolicyError, match="Publication policy denied"):
        policy.assert_paths_publishable((path,))


def test_path_only_cli_classification_is_explicitly_conditional(capsys: pytest.CaptureFixture[str]) -> None:
    assert policy.main(("classify", PATHS[0])) == 0
    output = capsys.readouterr().out
    assert output.startswith("CONDITIONAL-IMMUTABLE-LEGACY ")
    assert not output.startswith("ALLOW ")


def test_secret_regex_inventory_remains_exactly_unchanged() -> None:
    rows = [{"pattern_sha256": hashlib.sha256(p.pattern).hexdigest(), "flags": p.flags}
            for p in policy.SECRET_PATTERNS]
    assert len(rows) == 7
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert digest == "b9a5c39ab4297511d4da65cd283e144a60b98eee2e079fab91697c680d85c6b3"
