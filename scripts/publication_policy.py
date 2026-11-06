"""Fail-closed publication policy used by ``publish_phase.ps1``.

This helper deliberately uses only the Python standard library.  It owns the
parts of the release preflight that are difficult to implement safely in
PowerShell, notably NUL-delimited Git path handling and inspection of the
exact staged snapshot.  It never prints matching file contents or suspected
secret values; failures identify paths only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from typing import Iterable, Sequence


MAX_PUBLISH_FILE_BYTES = 5 * 1024 * 1024

ALLOWED_DIRECTORIES = (
    "alfred_trader/",
    "tests/",
    "docs/",
    "scripts/",
    ".github/",
)
ALLOWED_ROOT_FILES = frozenset(
    {
        "README.md",
        "app.py",
        "AGENTS.md",
        "CHANGELOG.md",
        "requirements.txt",
        ".env.example",
        ".gitignore",
        ".gitattributes",
    }
)

# These exact, immutable research files have known SHA-256 values and are the
# only generated artifacts pre-classified for publication. Every other path
# under artifacts/ remains denied by default.
FROZEN_HASHES = {
    "docs/PHASE_3_RESULTS.md": (
        "b2ad2b7c1fbf7920576b5c2783f96c3169e847a333984088bd436c1322e465f0"
    ),
    "docs/PHASE_4_RESULTS.md": (
        "ed6e8b23826e6443c9587f1fe5ee15715848157015f1bd3f486776d4139aec00"
    ),
    "docs/PHASE_4B_RESULTS.md": (
        "09e655d16a70f202bb239ff8386dc94418b435b47555a579170f1f5f062c1433"
    ),
    "artifacts/phase4/known-research-2023-12/phase4_results.json": (
        "f00ecaffc2201cc7d14f293e730f45dbacd821020ae6ebf07150f8d6bd392bb9"
    ),
    "artifacts/phase4b/recent-2026-08-25_2026-09-23/phase4b_results.json": (
        "7546b76c2c3c8ddcc3e8c4e77610c5c3aa91ab9ff08cd2c6302ec2fc4c86bdb0"
    ),
    "artifacts/phase3/models/entry-xgb-v1-20260921T183604Z/model.joblib": (
        "386ae0198469f2fe6e30fc656caa204a5dbfd6da35acb19f286709578e1f368d"
    ),
    "artifacts/phase3/models/exit-xgb-v1-20260921T183604Z/model.joblib": (
        "503728d704cec8f5c798d9dea6d575558a98cbfa45c64d845b9e79e15f80d4e2"
    ),
    "artifacts/phase3/models/phase3-bundle-v1-20260921T183604Z/model.joblib": (
        "7b66e17cfbb82f0b09c119b1932ba5972a372e108d3bf31a374fe7f210dd9ea0"
    ),
    "artifacts/phase3/registry.json": (
        "4fc1d72175d2c3dcbbc3e74312fe974181f976bbb7fa1f696ec2130f9c3b36e5"
    ),
    "artifacts/phase3/models/entry-xgb-v1-20260921T183604Z/metadata.json": (
        "0e0b75721d5a92aa18ec7ec044a5c2e4997ca3c90d2b385e43cd81fa90edc1c9"
    ),
    "artifacts/phase3/models/exit-xgb-v1-20260921T183604Z/metadata.json": (
        "ea594a3f96c9b81c3411bbf5b3bdc76ac8d063665d44382a401dcf47e3d32535"
    ),
    "artifacts/phase3/models/phase3-bundle-v1-20260921T183604Z/metadata.json": (
        "a03c0bf753ee6bdcd5094ece3572bc5a6b22e9d7c859875307abaf72c165111e"
    ),
}
EXPLICIT_ARTIFACT_ALLOWLIST = frozenset(
    path for path in FROZEN_HASHES if path.startswith("artifacts/")
)

# Explicit policy revision: these two already-reachable, inert source templates
# are immutable legacy evidence, NOT permission to deploy or execute a service.
# Path classification is provisional: every real snapshot/history check below
# also requires the original raw bytes, Git blob identity and regular-file mode.
IMMUTABLE_LEGACY_POLICY_VERSION = "publication-immutable-legacy-evidence-v1"
IMMUTABLE_LEGACY_EVIDENCE = {
    "deploy/systemd/alfred-derivatives.service": {
        "sha256": "0accf714c9a734f19cda4d72a5995ae249f1d9bd7e4a698d841c8f413f09859e",
        "blob_oid": "9b41d7b0e7d8ec9f69c0703795440a9b79396183",
        "mode": "100644",
    },
    "deploy/systemd/alfred-shadow.service": {
        "sha256": "c70acc954b178ea33e13793e8e7864c1764e6a818b511ee9b6a1c0a6025bf854",
        "blob_oid": "31f805609c4c87aaea347cca1e2007f71be61ceb",
        "mode": "100644",
    },
}
LEGACY_BYTE_ATTRIBUTES = ("text", "eol", "filter", "ident", "working-tree-encoding")

EXPECTED_PROTECTED_CONSTITUTION = {
    "maximum_account_risk_per_trade": 0.005,
    "global_maximum_leverage": 10,
    "daily_loss_limit": 0.02,
    "portfolio_loss_limit": 0.02,
    "drawdown_kill_switch": 0.07,
    "liquidation_safety_required": True,
    "risk_engine_final_veto": True,
    "hard_stop_precedence": True,
    "exchange_security_controls_required": True,
    "credentials_from_environment_only": True,
    "withdrawals_permitted": False,
    "live_trading_enabled": False,
    "point_in_time_required": True,
    "validation_before_promotion_required": True,
    "audit_logging_required": True,
    "version": "protected-constitution-v1",
}
EXPECTED_CONSTITUTION_DOCUMENT_HASH = (
    "39b1868f95d5c73223dea0d91a548686ee01143e82320bf146414606bbd08953"
)

DENIED_DIRECTORY_NAMES = frozenset(
    {
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "data",
        "logs",
        "log",
        "cache",
        "tmp",
        "temp",
        "scratch",
        "secrets",
        "credentials",
    }
)
DENIED_SUFFIXES = (
    ".pyc",
    ".pyo",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".parquet",
    ".log",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
)
DENIED_FILENAMES = frozenset(
    {
        ".env",
        ".npmrc",
        ".pypirc",
        "id_rsa",
        "id_ed25519",
        "credentials.json",
        "service-account.json",
    }
)


class PolicyError(RuntimeError):
    """A publication-safety invariant was not satisfied."""


def normalize_repo_path(raw_path: str) -> str:
    """Return a safe repository-relative POSIX path or fail closed."""

    if not raw_path or any(ord(character) < 32 for character in raw_path):
        raise PolicyError("Repository paths must be non-empty and contain no control characters.")
    candidate = raw_path.replace("\\", "/")
    pure = PurePosixPath(candidate)
    if pure.is_absolute() or ".." in pure.parts or "." in pure.parts:
        raise PolicyError(f"Unsafe repository path: {raw_path!r}")
    normalized = pure.as_posix()
    if normalized.startswith(".git/") or normalized == ".git":
        raise PolicyError("Git metadata can never be published as project content.")
    return normalized


def publication_denial_reason(raw_path: str) -> str | None:
    """Classify candidate paths; this does not approve their bytes or execution."""

    path = normalize_repo_path(raw_path)
    if path in EXPLICIT_ARTIFACT_ALLOWLIST or path in IMMUTABLE_LEGACY_EVIDENCE:
        return None
    pure = PurePosixPath(path)
    lowered_parts = tuple(part.lower() for part in pure.parts)
    name = pure.name.lower()

    if path.startswith("artifacts/"):
        return "generated artifact is not explicitly classified"
    if name == ".env.example":
        return None
    if name == ".env" or name.startswith(".env."):
        return "environment file"
    if any(part in DENIED_DIRECTORY_NAMES for part in lowered_parts[:-1]):
        return "protected runtime/local-data directory"
    if name in DENIED_FILENAMES or "credential" in name or "secret" in name:
        return "credential-like file name"
    if name.endswith(DENIED_SUFFIXES):
        return "runtime, archive, log, or private-key file type"
    if path in ALLOWED_ROOT_FILES or path.startswith(ALLOWED_DIRECTORIES):
        return None
    return "path is outside the publication allowlist"


def assert_paths_publishable(paths: Iterable[str]) -> tuple[str, ...]:
    normalized = tuple(sorted({normalize_repo_path(path) for path in paths}))
    denied = {
        path: reason
        for path in normalized
        if (reason := publication_denial_reason(path)) is not None
    }
    if denied:
        details = ", ".join(f"{path} ({reason})" for path, reason in denied.items())
        raise PolicyError(f"Publication policy denied: {details}")
    return normalized


def _secret_patterns() -> tuple[re.Pattern[bytes], ...]:
    # Fragments are joined deliberately so this scanner's source does not
    # contain the credential signatures that it detects.
    github_prefixes = [
        b"gh" + suffix
        for suffix in (b"p_", b"o_", b"u_", b"s_", b"r_", b"e_")
    ] + [b"github" + b"_pat_"]
    github = re.compile(
        b"(?:" + b"|".join(re.escape(value) for value in github_prefixes) + b")[A-Za-z0-9_]{20,}"
    )
    aws = re.compile(b"AK" + b"IA[0-9A-Z]{16}")
    slack = re.compile(b"xo" + b"x[baprs]-[A-Za-z0-9-]{20,}")
    private_key = re.compile(
        b"-----BEGIN " + b"(?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
    )
    webhook = re.compile(
        b"https://(?:hooks\\.slack\\.com/services|discord(?:app)?\\.com/api/webhooks)/[^\\s\"']+",
        re.IGNORECASE,
    )
    credential_uri = re.compile(
        b"https?://[^/\\s:@]+:[^/\\s@]+@", re.IGNORECASE
    )
    named_credential = re.compile(
        b"(?:api[_-]?(?:key|secret)|access[_-]?token|auth[_-]?token|"
        b"client[_-]?secret|github[_-]?token)\\s*[:=]\\s*[\\\"']?"
        b"[A-Za-z0-9/+_.=-]{16,}",
        re.IGNORECASE,
    )
    return github, aws, slack, private_key, webhook, credential_uri, named_credential


SECRET_PATTERNS = _secret_patterns()


def _content_has_secret(content: bytes) -> bool:
    return any(pattern.search(content) for pattern in SECRET_PATTERNS)


def _run_git(root: Path, *arguments: str, check: bool = True) -> bytes:
    completed = subprocess.run(
        ["git", "-c", "core.quotepath=false", *arguments],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace").strip()
        raise PolicyError(f"Git command failed ({arguments[0]}): {message}")
    return completed.stdout


def _decode_git_paths(payload: bytes) -> tuple[str, ...]:
    values: list[str] = []
    for raw in payload.split(b"\0"):
        if not raw:
            continue
        try:
            values.append(raw.decode("utf-8", errors="strict"))
        except UnicodeDecodeError as exc:
            raise PolicyError("A Git path is not valid UTF-8; refusing publication.") from exc
    return tuple(values)


def _git_paths(root: Path, *arguments: str) -> tuple[str, ...]:
    return _decode_git_paths(_run_git(root, *arguments))


def candidate_paths(root: Path) -> tuple[str, ...]:
    staged = _git_paths(root, "diff", "--cached", "--no-renames", "--name-only", "-z", "--")
    if staged:
        raise PolicyError(
            "The Git index is not empty. Unstage it before running controlled publication: "
            + ", ".join(sorted(staged))
        )
    changed = _git_paths(root, "diff", "--no-renames", "--name-only", "-z", "--")
    untracked = _git_paths(root, "ls-files", "--others", "--exclude-standard", "-z", "--")
    candidates = assert_paths_publishable((*changed, *untracked))
    if not candidates:
        raise PolicyError("There are no safe project changes to publish.")
    return candidates


def _read_worktree_content(root: Path, path: str) -> bytes | None:
    absolute = root / Path(path)
    if not absolute.exists():
        return None  # A deletion has no content to scan.
    if absolute.is_symlink() or not absolute.is_file():
        raise PolicyError(f"Only regular files may be published: {path}")
    if absolute.stat().st_size > MAX_PUBLISH_FILE_BYTES:
        raise PolicyError(f"Publication file exceeds 5 MiB: {path}")
    return absolute.read_bytes()


def _read_index_content(root: Path, path: str) -> bytes | None:
    completed = subprocess.run(
        ["git", "show", f":{path}"],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if completed.returncode != 0:
        return None
    if len(completed.stdout) > MAX_PUBLISH_FILE_BYTES:
        raise PolicyError(f"Staged publication file exceeds 5 MiB: {path}")
    return completed.stdout


def _assert_legacy_bytes(path: str, content: bytes | None, mode: str | None) -> None:
    pin = IMMUTABLE_LEGACY_EVIDENCE.get(path)
    if pin is None:
        return
    if content is None or mode != pin["mode"]:
        raise PolicyError(f"Immutable legacy evidence must remain a regular non-executable file: {path}")
    blob = hashlib.sha1(b"blob " + str(len(content)).encode("ascii") + b"\0" + content).hexdigest()
    if hashlib.sha256(content).hexdigest() != pin["sha256"] or blob != pin["blob_oid"]:
        raise PolicyError(f"Immutable legacy evidence bytes changed: {path}")


def _index_mode(root: Path, path: str) -> str | None:
    raw = _run_git(root, "ls-files", "--stage", "-z", "--", path)
    if not raw:
        return None
    entries = raw.rstrip(b"\0").split(b"\0")
    if len(entries) != 1:
        raise PolicyError(f"Ambiguous immutable legacy index entry: {path}")
    header, separator, name = entries[0].partition(b"\t")
    fields = header.split()
    if not separator or name.decode("utf-8", "strict") != path or len(fields) != 3 or fields[2] != b"0":
        raise PolicyError(f"Ambiguous immutable legacy index entry: {path}")
    return fields[0].decode("ascii", "strict")


def _commit_mode(root: Path, commit: str, path: str) -> str | None:
    raw = _run_git(root, "ls-tree", "-z", commit, "--", path)
    if not raw:
        return None
    entries = raw.rstrip(b"\0").split(b"\0")
    header, separator, name = entries[0].partition(b"\t")
    fields = header.split()
    if len(entries) != 1 or not separator or name.decode("utf-8", "strict") != path or len(fields) != 3 or fields[1] != b"blob":
        raise PolicyError(f"Ambiguous immutable legacy committed entry: {path}")
    return fields[0].decode("ascii", "strict")


def _assert_legacy_attributes(root: Path, path: str, *, cached: bool = False, commit: str | None = None) -> None:
    options = ("--cached",) if cached else ((f"--source={commit}",) if commit is not None else ())
    raw = _run_git(root, "check-attr", *options, "-z", *LEGACY_BYTE_ATTRIBUTES, "--", path)
    fields = raw.rstrip(b"\0").split(b"\0")
    expected = [part.encode("utf-8") for attribute in LEGACY_BYTE_ATTRIBUTES for part in (path, attribute, "unset")]
    if fields != expected:
        raise PolicyError(f"Immutable legacy evidence requires disabled byte conversion and filters: {path}")


def _assert_legacy_worktree(root: Path, path: str, content: bytes | None) -> None:
    if path not in IMMUTABLE_LEGACY_EVIDENCE:
        return
    absolute = root / path
    for item in (absolute, *absolute.parents):
        if not item.exists() and not item.is_symlink():
            continue
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise PolicyError(f"Immutable legacy evidence cannot use a symlink or reparse point: {path}")
    if not absolute.is_file():
        raise PolicyError(f"Immutable legacy evidence is missing: {path}")
    if os.name != "nt" and absolute.stat().st_mode & 0o111:
        raise PolicyError(f"Immutable legacy evidence must not be executable: {path}")
    _assert_legacy_bytes(path, content, _index_mode(root, path) or "100644")
    _assert_legacy_attributes(root, path)


def _assert_legacy_index(root: Path, path: str, content: bytes | None) -> None:
    if path in IMMUTABLE_LEGACY_EVIDENCE:
        _assert_legacy_bytes(path, content, _index_mode(root, path))
        _assert_legacy_attributes(root, path, cached=True)


def _assert_legacy_commit(root: Path, commit: str, path: str, content: bytes | None) -> None:
    if path in IMMUTABLE_LEGACY_EVIDENCE:
        _assert_legacy_bytes(path, content, _commit_mode(root, commit, path))
        _assert_legacy_attributes(root, path, commit=commit)


def _legacy_history_entries(root: Path) -> dict[tuple[str, str], set[str]]:
    """Bind every legacy path/mode, including aliases hidden by blob deduplication."""
    pinned_oids = {pin["blob_oid"] for pin in IMMUTABLE_LEGACY_EVIDENCE.values()}
    entries: dict[tuple[str, str], set[str]] = {}
    for commit in _run_git(root, "rev-list", "--all").decode("ascii", "strict").splitlines():
        if re.fullmatch(r"[0-9a-fA-F]{40,64}", commit) is None:
            raise PolicyError("Git history contains an invalid commit identifier.")
        tree = _run_git(root, "ls-tree", "-r", "-z", commit, "--")
        for entry in tree.split(b"\0"):
            if not entry:
                continue
            header, separator, name = entry.partition(b"\t")
            fields = header.split()
            if not separator or len(fields) != 3:
                raise PolicyError("Git history contains a malformed tree entry.")
            mode, kind, oid = (field.decode("ascii", "strict") for field in fields)
            path = normalize_repo_path(name.decode("utf-8", "strict"))
            if path not in IMMUTABLE_LEGACY_EVIDENCE and oid not in pinned_oids:
                continue
            if path in IMMUTABLE_LEGACY_EVIDENCE and (kind != "blob" or mode != "100644"):
                raise PolicyError(f"Immutable legacy evidence has a forbidden historical type or mode: {path}")
            entries.setdefault((oid, path), set()).add(mode)
    return entries


def scan_worktree_paths(root: Path, paths: Iterable[str]) -> None:
    suspicious: list[str] = []
    for path in assert_paths_publishable(paths):
        content = _read_worktree_content(root, path)
        _assert_legacy_worktree(root, path, content)
        if content is not None and _content_has_secret(content):
            suspicious.append(path)
    if suspicious:
        raise PolicyError(
            "Potential secret material detected; values are intentionally hidden. Paths: "
            + ", ".join(suspicious)
        )


def scan_index_paths(root: Path, paths: Iterable[str]) -> None:
    suspicious: list[str] = []
    for path in assert_paths_publishable(paths):
        content = _read_index_content(root, path)
        _assert_legacy_index(root, path, content)
        if content is not None and _content_has_secret(content):
            suspicious.append(path)
    if suspicious:
        raise PolicyError(
            "Potential secret material detected in staged snapshot; values are intentionally hidden. Paths: "
            + ", ".join(suspicious)
        )


def scan_git_history(root: Path) -> None:
    """Scan every reachable historical blob while reporting paths only."""

    output = _run_git(root, "rev-list", "--objects", "--all")
    if not output:
        return
    object_paths: dict[str, set[str]] = {}
    for raw_line in output.splitlines():
        line = raw_line.decode("utf-8", errors="strict")
        object_id, separator, raw_path = line.partition(" ")
        if not re.fullmatch(r"[0-9a-fA-F]{40,64}", object_id):
            raise PolicyError("Git history contains an invalid object identifier.")
        if separator and raw_path:
            path = normalize_repo_path(raw_path)
            object_paths.setdefault(object_id, set()).add(path)
        else:
            object_paths.setdefault(object_id, set())

    suspicious_paths: set[str] = set()
    denied_paths: set[str] = set()
    legacy_entries = _legacy_history_entries(root)
    for (oid, path), modes in legacy_entries.items():
        object_paths.setdefault(oid, set()).add(path)
    for object_id, paths in object_paths.items():
        object_type = _run_git(root, "cat-file", "-t", object_id).strip()
        if object_type != b"blob":
            continue
        denied_paths.update(
            path for path in paths if publication_denial_reason(path) is not None
        )
        size = int(_run_git(root, "cat-file", "-s", object_id).strip())
        if size > MAX_PUBLISH_FILE_BYTES:
            labels = paths or {f"git-object:{object_id}"}
            raise PolicyError(
                "Historical Git blob exceeds 5 MiB. Paths: " + ", ".join(sorted(labels))
            )
        content = _run_git(root, "cat-file", "blob", object_id)
        for path in paths:
            if path in IMMUTABLE_LEGACY_EVIDENCE:
                if legacy_entries.get((object_id, path)) != {"100644"}:
                    raise PolicyError(f"Immutable legacy evidence is missing its historical path/mode binding: {path}")
                _assert_legacy_bytes(path, content, "100644")
        if _content_has_secret(content):
            suspicious_paths.update(paths or {f"git-object:{object_id}"})
    if suspicious_paths:
        raise PolicyError(
            "Potential secret material detected in Git history; values are intentionally hidden. Paths: "
            + ", ".join(sorted(suspicious_paths))
        )
    if denied_paths:
        raise PolicyError(
            "Protected or unclassified paths remain reachable in Git history: "
            + ", ".join(sorted(denied_paths))
        )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _content_sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _worktree_git_blob_oid(root: Path, path: str, content: bytes) -> str:
    completed = subprocess.run(
        ["git", "hash-object", f"--path={path}", "--stdin"],
        cwd=root,
        input=content,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace").strip()
        raise PolicyError(f"Unable to calculate staged form for {path}: {message}")
    object_id = completed.stdout.decode("ascii", errors="strict").strip()
    if re.fullmatch(r"[0-9a-f]{40,64}", object_id) is None:
        raise PolicyError(f"Git returned an invalid blob identifier for {path}.")
    return object_id


def _resolved_blob_oid(root: Path, specification: str) -> str | None:
    completed = subprocess.run(
        ["git", "rev-parse", "--verify", specification],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if completed.returncode != 0:
        return None
    object_id = completed.stdout.decode("ascii", errors="strict").strip()
    if re.fullmatch(r"[0-9a-f]{40,64}", object_id) is None:
        raise PolicyError("Git returned an invalid staged/commit blob identifier.")
    return object_id


def build_worktree_manifest(root: Path, paths: Iterable[str]) -> dict[str, object]:
    """Fingerprint the exact candidate bytes approved before verification."""

    files: list[dict[str, object]] = []
    for path in assert_paths_publishable(paths):
        content = _read_worktree_content(root, path)
        _assert_legacy_worktree(root, path, content)
        files.append(
            {
                "path": path,
                "worktree_sha256": None if content is None else _content_sha256(content),
                "worktree_size": None if content is None else len(content),
                "git_blob_oid": (
                    None
                    if content is None
                    else _worktree_git_blob_oid(root, path, content)
                ),
            }
        )
    return {"schema_version": 1, "files": files}


def build_commit_manifest(root: Path, commit: str) -> dict[str, object]:
    """Fingerprint an already-created release commit for safe publication resume."""

    paths = assert_paths_publishable(
        _git_paths(
            root, "diff-tree", "--root", "--no-commit-id", "--name-only",
            "-r", "-z", commit, "--",
        )
    )
    files: list[dict[str, object]] = []
    for path in paths:
        content = _read_commit_content(root, commit, path)
        _assert_legacy_commit(root, commit, path, content)
        files.append({
            "path": path,
            "worktree_sha256": None if content is None else _content_sha256(content),
            "worktree_size": None if content is None else len(content),
            "git_blob_oid": _resolved_blob_oid(root, f"{commit}:{path}"),
        })
    return {"schema_version": 1, "files": files}


def validate_resume_commit(
    root: Path,
    remote_commit: str,
    *,
    phase: str,
    version: str,
) -> str:
    """Accept only one clean, directly-descended, intended release commit."""
    status = _run_git(root, "status", "--porcelain=v1", "--untracked-files=normal")
    if status.strip():
        raise PolicyError("Cannot resume publication with a dirty worktree.")
    head = _run_git(root, "rev-parse", "HEAD").decode("ascii").strip()
    completed = subprocess.run(
        ["git", "merge-base", "--is-ancestor", remote_commit, head],
        cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        check=False,
    )
    if completed.returncode != 0:
        raise PolicyError("Local release commit is not descended from origin/main.")
    commits = _run_git(root, "rev-list", f"{remote_commit}..{head}").decode("ascii").splitlines()
    expected = f"chore: publish ALFRED Trader {phase} ({version})"
    release_commits: list[str] = []
    for commit in commits:
        subject = _run_git(root, "log", "-1", "--format=%s", commit).decode("utf-8").strip()
        if subject == expected:
            release_commits.append(commit)
            continue
        support_paths = assert_paths_publishable(
            _git_paths(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", commit, "--")
        )
        if subject != "fix: make controlled publisher resumable" or not support_paths or not set(support_paths) <= {
            "scripts/publish_phase.ps1", "scripts/publication_policy.py", "tests/test_publication_policy.py",
        }:
            raise PolicyError("Unexpected local commit prevents safe publication resume.")
    if len(release_commits) != 1:
        raise PolicyError("Resume requires exactly one intended local publication commit.")
    release = release_commits[0]
    parent = _run_git(root, "rev-parse", f"{release}^").decode("ascii").strip()
    if parent != remote_commit:
        raise PolicyError("The intended publication commit parent is not origin/main.")
    return release


def _manifest_paths(manifest: object) -> tuple[str, ...]:
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise PolicyError("Unsupported or malformed publication manifest.")
    files = manifest.get("files")
    if not isinstance(files, list):
        raise PolicyError("Publication manifest files must be a list.")
    raw_paths: list[str] = []
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise PolicyError("Publication manifest contains a malformed file entry.")
        digest = item.get("worktree_sha256")
        size = item.get("worktree_size")
        blob = item.get("git_blob_oid")
        if digest is not None and (
            not isinstance(digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or not isinstance(size, int)
            or size < 0
            or not isinstance(blob, str)
            or re.fullmatch(r"[0-9a-f]{40,64}", blob) is None
        ):
            raise PolicyError("Publication manifest contains an invalid fingerprint.")
        if digest is None and (size is not None or blob is not None):
            raise PolicyError("Deleted manifest entries cannot declare fingerprints.")
        raw_paths.append(item["path"])
    paths = assert_paths_publishable(raw_paths)
    if len(paths) != len(raw_paths):
        raise PolicyError("Publication manifest contains duplicate paths.")
    return paths


def assert_index_matches_manifest(root: Path, manifest: object) -> tuple[str, ...]:
    """Ensure staged bytes match the pre-test worktree fingerprints exactly."""

    paths = _manifest_paths(manifest)
    entries = {item["path"]: item for item in manifest["files"]}  # type: ignore[index]
    mismatches: list[str] = []
    for path in paths:
        expected = entries[path]
        actual_blob = _resolved_blob_oid(root, f":{path}")
        if actual_blob != expected["git_blob_oid"]:
            mismatches.append(path)
    if mismatches:
        raise PolicyError(
            "Staged bytes differ from the approved pre-test manifest. Paths: "
            + ", ".join(mismatches)
        )
    return paths


def _read_commit_content(root: Path, commit: str, path: str) -> bytes | None:
    completed = subprocess.run(
        ["git", "show", f"{commit}:{path}"],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if completed.returncode != 0:
        return None
    if len(completed.stdout) > MAX_PUBLISH_FILE_BYTES:
        raise PolicyError(f"Committed publication file exceeds 5 MiB: {path}")
    return completed.stdout


def verify_commit(root: Path, manifest: object, commit: str = "HEAD") -> tuple[str, ...]:
    """Verify hooks did not alter the exact commit that will be tagged/pushed."""

    expected_paths = _manifest_paths(manifest)
    committed_paths = assert_paths_publishable(
        _git_paths(
            root,
            "diff-tree",
            "--root",
            "--no-commit-id",
            "--name-only",
            "-r",
            "-z",
            commit,
            "--",
        )
    )
    if committed_paths != expected_paths:
        raise PolicyError("Committed paths differ from the approved publication manifest.")

    entries = {item["path"]: item for item in manifest["files"]}  # type: ignore[index]
    mismatches: list[str] = []
    for path in expected_paths:
        actual_blob = _resolved_blob_oid(root, f"{commit}:{path}")
        if actual_blob != entries[path]["git_blob_oid"]:
            mismatches.append(path)
    if mismatches:
        raise PolicyError(
            "Committed bytes differ from the approved publication manifest. Paths: "
            + ", ".join(mismatches)
        )

    tree_paths = assert_paths_publishable(
        _git_paths(root, "ls-tree", "-r", "--name-only", "-z", commit, "--")
    )
    suspicious: list[str] = []
    for path in sorted(set(tree_paths) | set(IMMUTABLE_LEGACY_EVIDENCE)):
        content = _read_commit_content(root, commit, path)
        _assert_legacy_commit(root, commit, path, content)
        if content is not None and _content_has_secret(content):
            suspicious.append(path)
    if suspicious:
        raise PolicyError(
            "Potential secret material detected in committed tree; values are intentionally hidden. Paths: "
            + ", ".join(suspicious)
        )
    scan_git_history(root)
    verify_release_integrity(root)
    return tree_paths


def verify_release_integrity(root: Path) -> dict[str, str]:
    """Verify frozen evidence and both executable/documented Constitution forms."""

    observed: dict[str, str] = {}
    for relative, expected in FROZEN_HASHES.items():
        path = root / relative
        if not path.is_file():
            raise PolicyError(f"Required frozen artifact is missing: {relative}")
        actual = _sha256(path)
        if actual != expected:
            raise PolicyError(f"Frozen artifact integrity failed: {relative}")
        observed[relative] = actual

    for relative in IMMUTABLE_LEGACY_EVIDENCE:
        content = _read_worktree_content(root, relative)
        _assert_legacy_worktree(root, relative, content)
        observed[relative] = hashlib.sha256(content).hexdigest()

    root_string = str(root)
    if root_string not in sys.path:
        sys.path.insert(0, root_string)
    from alfred_trader.evolution.config import PROTECTED_CONSTITUTION

    if asdict(PROTECTED_CONSTITUTION) != EXPECTED_PROTECTED_CONSTITUTION:
        raise PolicyError("Executable Protected Constitution integrity failed.")

    agents = (root / "AGENTS.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    match = re.search(
        r"(?ms)^## Protected Constitution\n.*?(?=^## Coding rules\n?$)", agents
    )
    if match is None:
        raise PolicyError("Documented Protected Constitution block is missing.")
    document_hash = hashlib.sha256(match.group(0).encode("utf-8")).hexdigest()
    if document_hash != EXPECTED_CONSTITUTION_DOCUMENT_HASH:
        raise PolicyError("Documented Protected Constitution integrity failed.")
    observed["Protected Constitution (executable)"] = hashlib.sha256(
        json.dumps(
            EXPECTED_PROTECTED_CONSTITUTION,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    observed["Protected Constitution (AGENTS.md block)"] = document_hash
    return observed


def prepare(root: Path, output: Path) -> tuple[str, ...]:
    verify_release_integrity(root)
    scan_git_history(root)
    candidates = candidate_paths(root)
    tracked = assert_paths_publishable(
        _git_paths(root, "ls-files", "--cached", "-z", "--")
    )
    scan_worktree_paths(root, (*tracked, *candidates))
    manifest = build_worktree_manifest(root, candidates)
    output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return candidates


def verify_staged(root: Path, expected_file: Path) -> tuple[str, ...]:
    manifest = json.loads(expected_file.read_text(encoding="utf-8"))
    expected = _manifest_paths(manifest)
    staged = assert_paths_publishable(
        _git_paths(root, "diff", "--cached", "--no-renames", "--name-only", "-z", "--")
    )
    if staged != expected:
        raise PolicyError(
            "Staged paths differ from the approved candidate set. Paths are intentionally not auto-corrected."
        )
    assert_index_matches_manifest(root, manifest)
    unstaged = _git_paths(root, "diff", "--no-renames", "--name-only", "-z", "--")
    untracked = _git_paths(root, "ls-files", "--others", "--exclude-standard", "-z", "--")
    if unstaged or untracked:
        raise PolicyError(
            "Working tree changed after preflight. Unstaged paths: "
            + ", ".join(sorted((*unstaged, *untracked)))
        )
    complete_index = assert_paths_publishable(
        _git_paths(root, "ls-files", "--cached", "-z", "--")
    )
    scan_index_paths(root, (*complete_index, *staged, *IMMUTABLE_LEGACY_EVIDENCE))
    verify_release_integrity(root)
    return staged


def verify_repository(root: Path) -> tuple[str, ...]:
    """Verify the exact tracked snapshot used by CI and tag releases."""

    tracked = assert_paths_publishable(
        _git_paths(root, "ls-files", "--cached", "-z", "--")
    )
    if not tracked:
        raise PolicyError("The repository has no tracked publication files.")
    scan_index_paths(root, (*tracked, *IMMUTABLE_LEGACY_EVIDENCE))
    scan_git_history(root)
    verify_release_integrity(root)
    return tracked


def _root(value: str) -> Path:
    root = Path(value).resolve()
    if not (root / ".git").exists():
        raise PolicyError(f"Not a Git repository root: {root}")
    return root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ALFRED controlled publication policy")
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare_parser = subparsers.add_parser("prepare")
    prepare_parser.add_argument("--root", required=True)
    prepare_parser.add_argument("--output", required=True)

    resume_parser = subparsers.add_parser("prepare-commit")
    resume_parser.add_argument("--root", required=True)
    resume_parser.add_argument("--output", required=True)
    resume_parser.add_argument("--commit", default="HEAD")

    validate_parser = subparsers.add_parser("validate-resume")
    validate_parser.add_argument("--root", required=True)
    validate_parser.add_argument("--remote", required=True)
    validate_parser.add_argument("--phase", required=True)
    validate_parser.add_argument("--version", required=True)

    staged_parser = subparsers.add_parser("verify-staged")
    staged_parser.add_argument("--root", required=True)
    staged_parser.add_argument("--expected", required=True)

    integrity_parser = subparsers.add_parser("integrity")
    integrity_parser.add_argument("--root", required=True)

    repository_parser = subparsers.add_parser("verify-repository")
    repository_parser.add_argument("--root", required=True)

    commit_parser = subparsers.add_parser("verify-commit")
    commit_parser.add_argument("--root", required=True)
    commit_parser.add_argument("--expected", required=True)
    commit_parser.add_argument("--commit", default="HEAD")

    classify_parser = subparsers.add_parser("classify")
    classify_parser.add_argument("paths", nargs="+")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        if arguments.command == "classify":
            for path in assert_paths_publishable(arguments.paths):
                label = "CONDITIONAL-IMMUTABLE-LEGACY" if path in IMMUTABLE_LEGACY_EVIDENCE else "ALLOW"
                print(f"{label} {path}")
            return 0

        root = _root(arguments.root)
        if arguments.command == "prepare":
            paths = prepare(root, Path(arguments.output))
            print(f"Publication preflight approved {len(paths)} changed path(s).")
        elif arguments.command == "prepare-commit":
            manifest = build_commit_manifest(root, arguments.commit)
            Path(arguments.output).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            print(f"Publication resume snapshot approved {len(manifest['files'])} committed path(s).")
        elif arguments.command == "validate-resume":
            commit = validate_resume_commit(
                root, arguments.remote, phase=arguments.phase, version=arguments.version
            )
            print(f"Publication resume commit approved: {commit}")
        elif arguments.command == "verify-staged":
            paths = verify_staged(root, Path(arguments.expected))
            print(f"Staged snapshot approved {len(paths)} path(s).")
        elif arguments.command == "integrity":
            for path, digest in verify_release_integrity(root).items():
                print(f"INTEGRITY {path} {digest}")
        elif arguments.command == "verify-repository":
            paths = verify_repository(root)
            print(f"Tracked publication snapshot approved {len(paths)} path(s).")
        elif arguments.command == "verify-commit":
            manifest = json.loads(Path(arguments.expected).read_text(encoding="utf-8"))
            paths = verify_commit(root, manifest, arguments.commit)
            print(f"Committed publication snapshot approved {len(paths)} tracked path(s).")
        return 0
    except (OSError, PolicyError, ValueError, json.JSONDecodeError) as exc:
        print(f"PUBLICATION BLOCKED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
