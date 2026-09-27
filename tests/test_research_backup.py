from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from alfred_trader.research_backup import create_backup, restore_backup, verify_backup


def _fixture(root: Path) -> None:
    data = root / "data"; data.mkdir(parents=True)
    with sqlite3.connect(data / "phase9_shadow.sqlite3") as db:
        db.execute("create table decision_traces(trace_id text, fingerprint text)")
        db.executemany("insert into decision_traces values (?,?)", [("t1", "f1"), ("t2", "f2")])
    with sqlite3.connect(data / "phase10_shadow_evidence.sqlite3") as db:
        db.executescript("create table outcomes(trace_id text); create table evidence_windows(window_id text, fingerprint text)")
        db.execute("insert into outcomes values ('t1')"); db.execute("insert into evidence_windows values ('w1','wf1')")


def test_manifest_hashes_integrity_and_counts(tmp_path):
    _fixture(tmp_path / "root")
    backup = create_backup(tmp_path / "root", tmp_path / "backups")
    manifest = verify_backup(backup)
    assert manifest["status"] == "COMPLETE"
    assert manifest["metadata"]["trace_count"] == 2
    assert manifest["metadata"]["outcome_count"] == 1


def test_incomplete_and_corrupt_backup_rejected(tmp_path):
    root = tmp_path / "root"; _fixture(root); backup = create_backup(root, tmp_path / "backups")
    manifest_path = backup / "backup_manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["status"] = "INCOMPLETE"; manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError, match="COMPLETE"): verify_backup(backup)
    manifest["status"] = "COMPLETE"; manifest_path.write_text(json.dumps(manifest))
    file_path = backup / "files/data/phase9_shadow.sqlite3"; file_path.write_bytes(file_path.read_bytes() + b"x")
    with pytest.raises(RuntimeError, match="mismatch"): verify_backup(backup)


def test_restore_requires_confirmation_and_empty_isolated_destination(tmp_path):
    root = tmp_path / "root"; _fixture(root); backup = create_backup(root, tmp_path / "backups")
    with pytest.raises(RuntimeError, match="confirmation"): restore_backup(backup, tmp_path / "restore", root=root)
    restored = restore_backup(backup, tmp_path / "restore", root=root, confirm=True)
    assert (restored / "data/phase9_shadow.sqlite3").exists()
    with pytest.raises(RuntimeError, match="empty"): restore_backup(backup, restored, root=root, confirm=True)


def test_secrets_and_git_ignored_backup_artifacts_excluded(tmp_path):
    root = tmp_path / "root"; _fixture(root)
    (root / "data/.env").write_text("TOKEN=secret")
    (root / "data/runtime.log").write_text("secret")
    backup = create_backup(root, tmp_path / "backups")
    paths = [item["path"] for item in json.loads((backup / "backup_manifest.json").read_text())["files"]]
    assert "data/.env" not in paths and "data/runtime.log" not in paths
