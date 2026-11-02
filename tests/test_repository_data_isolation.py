"""Regression checks for unsafe implicit stores and the repository data guard."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import research_database_hashes
from alfred_trader.phase9 import ShadowStore, ShadowTradingRunner
from alfred_trader.phase10 import EvidenceStore, ShadowEvidenceRunner


def test_research_hash_guard_detects_changed_added_and_deleted_databases(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    existing = data / "phase9_shadow.sqlite3"
    deleted = data / "phase10_shadow_evidence.sqlite3"
    nested = data / "derivatives_intelligence"
    nested.mkdir()
    sidecar = nested / "manifest.sqlite3-wal"
    existing.write_bytes(b"old")
    deleted.write_bytes(b"old")
    before = research_database_hashes(tmp_path)
    existing.write_bytes(b"new")
    deleted.unlink()
    (data / "evolution.db").write_bytes(b"added")
    sidecar.write_bytes(b"journal")
    after = research_database_hashes(tmp_path)
    changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    assert changed == {
        "data/phase9_shadow.sqlite3", "data/phase10_shadow_evidence.sqlite3",
        "data/evolution.db", "data/derivatives_intelligence/manifest.sqlite3-wal",
    }


def test_library_construction_requires_explicit_paths_and_stores(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(TypeError):
        ShadowStore()
    with pytest.raises(TypeError):
        EvidenceStore()
    with pytest.raises(TypeError):
        ShadowTradingRunner()
    with pytest.raises(TypeError):
        ShadowEvidenceRunner()
    assert not (tmp_path / "data").exists()
