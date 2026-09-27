"""Read-only VPS migration validation; it never acquires leases or writes evidence."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from urllib.request import Request, urlopen


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=10)


def _sqlite(path: Path) -> dict[str, object]:
    db = _ro(path)
    try:
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {"path": str(path), "integrity": integrity, "tables": tables}
    finally:
        db.close()


def validate_instance(root: Path, *, network: bool = False) -> dict[str, object]:
    root = root.resolve()
    if not root.is_dir(): raise ValueError(f"Migration root does not exist: {root}")
    databases = sorted((root / "data").rglob("*.sqlite3")) + sorted((root / "data").rglob("*.db"))
    database_checks = [_sqlite(path) for path in databases]
    if any(item["integrity"] != "ok" for item in database_checks): raise RuntimeError("SQLite integrity check failed")
    phase9 = root / "data/phase9_shadow.sqlite3"; phase10 = root / "data/phase10_shadow_evidence.sqlite3"
    if not phase9.exists() or not phase10.exists(): raise RuntimeError("Phase 9/10 evidence stores are required")
    db = _ro(phase9)
    try: traces = db.execute("SELECT COUNT(*) FROM decision_traces").fetchone()[0]
    finally: db.close()
    db = _ro(phase10)
    try:
        outcomes = db.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0]
        windows = db.execute("SELECT window_id,fingerprint FROM evidence_windows ORDER BY window_id").fetchall()
    finally: db.close()
    parquet = sorted((root / "data").rglob("*.parquet"))
    parquet_readable = 0
    if parquet:
        try:
            import pyarrow.parquet as pq
            for path in parquet: pq.ParquetFile(path).metadata; parquet_readable += 1
        except ImportError:
            import pandas as pd
            for path in parquet: pd.read_parquet(path, engine="auto"); parquet_readable += 1
    result: dict[str, object] = {"root": str(root), "databases": len(database_checks), "parquet_files": len(parquet),
        "parquet_readable": parquet_readable, "decision_traces": traces, "outcomes": outcomes,
        "evidence_windows": [{"window_id": row[0], "fingerprint": row[1]} for row in windows],
        "lease_acquired": False, "writes_performed": False, "network": {"checked": False, "results": {}}}
    if network:
        urls = {"binance_public": "https://fapi.binance.com/fapi/v1/ping"}
        for name, url in urls.items():
            try:
                request = Request(url, method="GET", headers={"User-Agent": "ALFRED-migration-check"})
                with urlopen(request, timeout=10) as response: result["network"]["results"][name] = response.status == 200
            except Exception as exc: result["network"]["results"][name] = f"unavailable: {type(exc).__name__}"
        result["network"]["checked"] = True
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only ALFRED migration dry run")
    parser.add_argument("--root", required=True); parser.add_argument("--network", action="store_true")
    args = parser.parse_args()
    print(json.dumps(validate_instance(Path(args.root), network=args.network), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__": raise SystemExit(main())
