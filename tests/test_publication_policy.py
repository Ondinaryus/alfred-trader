from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from scripts.publication_policy import (
    PolicyError,
    assert_index_matches_manifest,
    assert_paths_publishable,
    build_worktree_manifest,
    validate_resume_commit,
    publication_denial_reason,
    scan_git_history,
    scan_worktree_paths,
    verify_commit,
    verify_release_integrity,
)


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "path",
    (
        "alfred_trader/decision.py",
        "tests/test_decision.py",
        "docs/MASTER_SPEC.md",
        "scripts/publish_phase.ps1",
        ".github/workflows/ci.yml",
        "README.md",
        "app.py",
        "AGENTS.md",
        "CHANGELOG.md",
        "requirements.txt",
        ".env.example",
        ".gitignore",
        ".gitattributes",
    ),
)
def test_publication_allowlist(path: str) -> None:
    assert publication_denial_reason(path) is None


@pytest.mark.parametrize(
    "path",
    (
        ".env",
        ".env.production",
        ".venv/Lib/site.py",
        "data/evolution.db",
        "data/derivatives_intelligence/raw/events.parquet",
        "logs/collector.log",
        "cache/object.bin",
        "tmp/output.txt",
        "scratch/test.sqlite3",
        "secrets/key.txt",
        "credentials/service-account.json",
        "artifacts/new-unreviewed-model/model.joblib",
        "CODEX_START_PROMPT.md",
    ),
)
def test_publication_denylist(path: str) -> None:
    assert publication_denial_reason(path) is not None
    with pytest.raises(PolicyError, match="Publication policy denied"):
        assert_paths_publishable((path,))


def test_only_frozen_research_artifacts_are_explicitly_classified() -> None:
    assert publication_denial_reason(
        "artifacts/phase3/models/entry-xgb-v1-20260921T183604Z/model.joblib"
    ) is None
    assert publication_denial_reason("artifacts/phase3/models/new/model.joblib") is not None


def test_secret_scan_reports_path_without_value(tmp_path: Path) -> None:
    target = tmp_path / "docs" / "example.md"
    target.parent.mkdir()
    secret_value = "gh" + "p_" + "A" * 32
    target.write_text(f"credential={secret_value}\n", encoding="utf-8")

    with pytest.raises(PolicyError) as captured:
        scan_worktree_paths(tmp_path, ("docs/example.md",))

    message = str(captured.value)
    assert "docs/example.md" in message
    assert secret_value not in message


def test_secret_scan_detects_named_credentials_without_printing_value(
    tmp_path: Path,
) -> None:
    target = tmp_path / "docs" / "configuration.md"
    target.parent.mkdir()
    secret_value = "example-real-looking-value-123456789"
    target.write_text(f"api_key={secret_value}\n", encoding="utf-8")

    with pytest.raises(PolicyError) as captured:
        scan_worktree_paths(tmp_path, ("docs/configuration.md",))

    message = str(captured.value)
    assert "docs/configuration.md" in message
    assert secret_value not in message


def test_frozen_artifacts_and_protected_constitution_are_unchanged() -> None:
    result = verify_release_integrity(ROOT)
    assert result["docs/PHASE_3_RESULTS.md"].startswith("b2ad2b7")
    assert result["Protected Constitution (AGENTS.md block)"].startswith("39b1868")


def test_publisher_never_uses_blanket_git_add() -> None:
    script = (ROOT / "scripts" / "publish_phase.ps1").read_text(encoding="utf-8")
    forbidden = "git" + " add" + " ."
    assert forbidden not in script.lower()
    assert "-Executable 'git' -Arguments @('add', '--'" in script


def test_publisher_pushes_main_and_tag_atomically() -> None:
    script = (ROOT / "scripts" / "publish_phase.ps1").read_text(encoding="utf-8")
    assert "@('push', '--atomic', 'origin', 'main'" in script


def test_publisher_resume_path_is_explicit_and_does_not_recommit() -> None:
    script = (ROOT / "scripts" / "publish_phase.ps1").read_text(encoding="utf-8")
    assert "[switch] $Resume" in script
    assert "validate-resume" in script
    assert "prepare-commit" in script
    assert "Resuming verified local publication commit; no duplicate commit will be created." in script


def _git(repository: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repository, check=True,
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout.strip()


def _resume_repository(tmp_path: Path) -> tuple[Path, str, str]:
    repository = tmp_path / "resume-repo"
    repository.mkdir()
    _git(repository, "init", "-q")
    _git(repository, "checkout", "-q", "-b", "main")
    _git(repository, "config", "user.email", "test@example.invalid")
    _git(repository, "config", "user.name", "Test Publisher")
    (repository / "README.md").write_text("base\n", encoding="utf-8")
    _git(repository, "add", "README.md")
    _git(repository, "commit", "-m", "base")
    base = _git(repository, "rev-parse", "HEAD")
    (repository / "README.md").write_text("release\n", encoding="utf-8")
    _git(repository, "commit", "-am", "chore: publish ALFRED Trader Phase 8 - Unified Intelligence and Regime Brain (v0.8.0)")
    return repository, base, _git(repository, "rev-parse", "HEAD")


def test_resume_accepts_one_clean_commit_after_timeout(tmp_path: Path) -> None:
    repository, base, head = _resume_repository(tmp_path)
    assert validate_resume_commit(
        repository, base,
        phase="Phase 8 - Unified Intelligence and Regime Brain",
        version="v0.8.0",
    ) == head
    assert _git(repository, "rev-list", "--count", f"{base}..HEAD") == "1"


def test_resume_rejects_dirty_worktree(tmp_path: Path) -> None:
    repository, base, _ = _resume_repository(tmp_path)
    (repository / "dirty.txt").write_text("unexpected\n", encoding="utf-8")
    with pytest.raises(PolicyError, match="dirty worktree"):
        validate_resume_commit(
            repository, base,
            phase="Phase 8 - Unified Intelligence and Regime Brain",
            version="v0.8.0",
        )


def test_resume_rejects_divergent_remote_or_unexpected_commit(tmp_path: Path) -> None:
    repository, base, _ = _resume_repository(tmp_path)
    _git(repository, "checkout", "-q", "-b", "other", base)
    _git(repository, "commit", "--allow-empty", "-m", "unexpected remote")
    divergent = _git(repository, "rev-parse", "HEAD")
    _git(repository, "checkout", "-q", "main")
    with pytest.raises(PolicyError, match="not descended|exactly one|intended"):
        validate_resume_commit(
            repository, divergent,
            phase="Phase 8 - Unified Intelligence and Regime Brain",
            version="v0.8.0",
        )


def test_publisher_keeps_duplicate_tag_guard_for_resume() -> None:
    script = (ROOT / "scripts" / "publish_phase.ps1").read_text(encoding="utf-8")
    assert 'Local tag $Version already exists' in script
    assert 'Remote tag $Version already exists' in script


def test_publisher_has_secure_credential_manager_fallback() -> None:
    script = (ROOT / "scripts" / "publish_phase.ps1").read_text(encoding="utf-8")
    assert "git credential-manager get --no-ui" in script
    assert "credential fill" not in script
    assert "--get-urlmatch credential.useHttpPath" in script
    assert "$RemoteCredentialPath = $RemoteSlug" in script
    assert '"path=$CredentialPath"' in script
    assert "'GCM_INTERACTIVE',\n            'Never'" in script
    assert "'GIT_TERMINAL_PROMPT',\n            '0'" in script
    assert "[System.Net.Http.HttpClient]::new()" in script
    assert "$Client.SendAsync($Request).GetAwaiter().GetResult()" in script
    assert "Invoke-RestMethod" not in script
    assert "$Request.Headers.Remove('Authorization')" in script
    assert "$Error.RemoveAt(0)" in script
    assert "Git Credential Manager returned no GitHub credential" in script
    assert "if ($null -eq $Repository)" in script
    assert "GitHub CLI is required" not in script


def test_release_checks_remote_annotated_tag_type() -> None:
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8"
    )
    assert 'git/ref/tags/$GITHUB_REF_NAME' in workflow
    assert "if [ \"$tag_type\" != \"tag\" ]" in workflow


def test_staged_bytes_must_match_pretest_manifest(tmp_path: Path) -> None:
    import subprocess

    repository = tmp_path / "repo"
    target = repository / "docs" / "example.md"
    target.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repository, check=True)
    target.write_text("approved bytes\n", encoding="utf-8")
    manifest = build_worktree_manifest(repository, ("docs/example.md",))

    target.write_text("changed after tests\n", encoding="utf-8")
    subprocess.run(["git", "add", "--", "docs/example.md"], cwd=repository, check=True)

    with pytest.raises(PolicyError, match="Staged bytes differ"):
        assert_index_matches_manifest(repository, manifest)


def test_manifest_accounts_for_git_eol_normalization(tmp_path: Path) -> None:
    import subprocess

    repository = tmp_path / "repo"
    script = repository / "scripts" / "example.ps1"
    script.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repository, check=True)
    (repository / ".gitattributes").write_text("*.ps1 text eol=lf\n", encoding="utf-8")
    script.write_bytes(b"Write-Host 'safe'\r\n")
    manifest = build_worktree_manifest(repository, ("scripts/example.ps1",))
    subprocess.run(["git", "add", "--", "scripts/example.ps1"], cwd=repository, check=True)

    assert assert_index_matches_manifest(repository, manifest) == ("scripts/example.ps1",)


def test_git_history_secret_scan_reports_path_after_deletion(tmp_path: Path) -> None:
    import subprocess

    repository = tmp_path / "repo"
    target = repository / "docs" / "removed.md"
    target.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repository, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repository, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.invalid"],
        cwd=repository,
        check=True,
    )
    secret_value = "gh" + "p_" + "B" * 32
    target.write_text(secret_value, encoding="utf-8")
    subprocess.run(["git", "add", "docs/removed.md"], cwd=repository, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "fixture"], cwd=repository, check=True)
    target.unlink()
    subprocess.run(["git", "add", "-u"], cwd=repository, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "remove fixture"], cwd=repository, check=True)

    with pytest.raises(PolicyError) as captured:
        scan_git_history(repository)
    assert "docs/removed.md" in str(captured.value)
    assert secret_value not in str(captured.value)


def test_git_history_rejects_deleted_protected_data(tmp_path: Path) -> None:
    import subprocess

    repository = tmp_path / "repo"
    target = repository / "data" / "runtime.sqlite3"
    target.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repository, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repository, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.invalid"],
        cwd=repository,
        check=True,
    )
    target.write_bytes(b"not-a-real-database")
    subprocess.run(["git", "add", "-f", "data/runtime.sqlite3"], cwd=repository, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "fixture"], cwd=repository, check=True)
    target.unlink()
    subprocess.run(["git", "add", "-u"], cwd=repository, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "remove fixture"], cwd=repository, check=True)

    with pytest.raises(PolicyError, match="Protected or unclassified paths"):
        scan_git_history(repository)


def test_committed_tree_must_match_approved_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    repository = tmp_path / "repo"
    target = repository / "docs" / "example.md"
    target.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repository, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repository, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.invalid"],
        cwd=repository,
        check=True,
    )
    # A complete publication snapshot now preserves the two immutable legacy
    # templates; this small fixture still does not exercise model artifacts.
    legacy_paths = (
        "deploy/systemd/alfred-derivatives.service",
        "deploy/systemd/alfred-shadow.service",
    )
    for path in legacy_paths:
        destination = repository / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((ROOT / path).read_bytes())
    (repository / ".gitattributes").write_bytes((ROOT / ".gitattributes").read_bytes())
    target.write_text("approved\n", encoding="utf-8")
    manifest = build_worktree_manifest(repository, ("docs/example.md", ".gitattributes", *legacy_paths))
    subprocess.run(["git", "add", "--", "docs/example.md", ".gitattributes", *legacy_paths], cwd=repository, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "fixture"], cwd=repository, check=True)

    monkeypatch.setattr(
        "scripts.publication_policy.verify_release_integrity", lambda _root: {}
    )
    assert "docs/example.md" in verify_commit(repository, manifest)
