"""Session-wide guard against test writes to repository research databases."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
DB_SUFFIXES = (".sqlite3", ".db")
SIDECARS = ("-wal", "-shm", "-journal")


def research_database_hashes(root: Path) -> dict[str, str]:
    """Fingerprint all SQLite files and journals in the repository's data tree."""
    data = root / "data"
    result: dict[str, str] = {}
    if not data.is_dir():
        return result
    for path in sorted(data.rglob("*")):
        if not path.is_file():
            continue
        name = path.name.lower()
        if not (name.endswith(DB_SUFFIXES) or any(name.endswith(db + journal)
                for db in DB_SUFFIXES for journal in SIDECARS)):
            continue
        with path.open("rb") as handle:
            result[path.relative_to(root).as_posix()] = hashlib.file_digest(handle, "sha256").hexdigest()
    return result


@pytest.fixture(scope="session", autouse=True)
def preserve_repository_research_databases():
    before = research_database_hashes(ROOT)
    yield
    after = research_database_hashes(ROOT)
    changed = sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
    assert not changed, "Automated tests modified repository research data: " + ", ".join(changed)
