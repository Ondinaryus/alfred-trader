"""Fail-closed backup, verification, and isolated restore for ALFRED research data."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MANIFEST = "backup_manifest.json"
EXCLUDED_PARTS = {".venv", "__pycache__", "cache", "tmp", "temp", "logs", "secrets", "credentials"}
EXCLUDED_NAMES = {".env", ".env.local", ".env.production", "_netrc", ".netrc"}
EXCLUDED_SUFFIXES = {".log", ".pid", ".lock", ".stop", ".tmp"}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _git(root: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True)
        return result.stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def _safe_source(path: Path, root: Path) -> bool:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    if any(part.lower() in EXCLUDED_PARTS for part in relative.parts):
        return False
    if path.name.lower() in EXCLUDED_NAMES or path.suffix.lower() in EXCLUDED_SUFFIXES:
        return False
    if path.is_symlink() or not path.is_file():
        return False
    return True


def _sources(root: Path, destination: Path) -> list[Path]:
    result: list[Path] = []
    destination = destination.resolve()
    for path in (root / "data").rglob("*") if (root / "data").exists() else ():
        if path.resolve() == destination or destination in path.resolve().parents:
            continue
        if _safe_source(path, root):
            result.append(path)
    return sorted(result)


def _sqlite_backup(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    source_db = sqlite3.connect(f"file:{source.resolve()}?mode=ro", uri=True, timeout=30)
    target_db = sqlite3.connect(target)
    try:
        source_db.backup(target_db, pages=256, sleep=0.05)
        target_db.commit()
        check = target_db.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise RuntimeError(f"SQLite integrity check failed for {source}: {check}")
    finally:
        source_db.close(); target_db.close()


def _copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.suffix.lower() in {".sqlite", ".sqlite3", ".db"}:
        _sqlite_backup(source, target)
    else:
        shutil.copy2(source, target)


def _metadata(root: Path, files: list[dict[str, Any]]) -> dict[str, Any]:
    values: dict[str, Any] = {"trace_count": None, "outcome_count": None, "evidence_windows": []}
    phase9 = root / "data/phase9_shadow.sqlite3"
    phase10 = root / "data/phase10_shadow_evidence.sqlite3"
    if phase9.exists():
        db = sqlite3.connect(f"file:{phase9.resolve()}?mode=ro", uri=True)
        try:
            values["trace_count"] = db.execute("SELECT COUNT(*) FROM decision_traces").fetchone()[0]
        finally: db.close()
    if phase10.exists():
        db = sqlite3.connect(f"file:{phase10.resolve()}?mode=ro", uri=True)
        try:
            values["outcome_count"] = db.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0]
            rows = db.execute("SELECT window_id,fingerprint FROM evidence_windows ORDER BY window_id").fetchall()
            values["evidence_windows"] = [{"window_id": row[0], "fingerprint": row[1]} for row in rows]
        finally: db.close()
    return values


def _manifest(root: Path, backup_id: str, created_at: str, files: list[dict[str, Any]], metadata: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "COMPLETE", "backup_id": backup_id, "created_at": created_at,
        "git_commit": _git(root, "rev-parse", "HEAD"), "git_tag": _git(root, "describe", "--tags", "--exact-match") or None,
        "constitution_version": "protected-constitution-v1", "metadata": metadata,
        "files": files,
        "security_exclusions": sorted((*EXCLUDED_PARTS, *EXCLUDED_NAMES, *EXCLUDED_SUFFIXES)),
    }


def create_backup(root: Path, destination: Path, *, retain: int = 0) -> Path:
    root = root.resolve(); destination = destination.resolve(); destination.mkdir(parents=True, exist_ok=True)
    backup_id = "alfred-research-" + _now().strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    incomplete = destination / ("." + backup_id + ".incomplete")
    final = destination / backup_id
    if incomplete.exists() or final.exists(): raise RuntimeError("Backup identity collision; refusing to continue.")
    incomplete.mkdir()
    entries: list[dict[str, Any]] = []
    try:
        for source in _sources(root, destination):
            relative = source.relative_to(root).as_posix(); target = incomplete / "files" / relative
            _copy(source, target)
            entries.append({"path": relative, "size": target.stat().st_size, "sha256": _sha(target), "kind": "sqlite" if source.suffix.lower() in {".sqlite", ".sqlite3", ".db"} else ("parquet" if source.suffix.lower() == ".parquet" else "file")})
        metadata = _metadata(root, entries)
        manifest = _manifest(root, backup_id, _now().isoformat(), entries, metadata)
        manifest_path = incomplete / MANIFEST
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        verify_backup(incomplete, root=root)
        # ``shutil.move`` is used instead of Path.rename for Windows volume
        # compatibility; validity is still gated by the COMPLETE manifest.
        shutil.move(str(incomplete), str(final))
    except Exception:
        shutil.rmtree(incomplete, ignore_errors=True)
        raise
    if retain > 0:
        complete = sorted((p for p in destination.iterdir() if p.is_dir() and not p.name.startswith(".")), key=lambda p: p.name, reverse=True)
        verified = [p for p in complete if _is_complete(p)]
        for old in verified[retain:]:
            # A verified newer COMPLETE backup exists before any old copy is removed.
            shutil.rmtree(old)
    return final


def _is_complete(path: Path) -> bool:
    try: return json.loads((path / MANIFEST).read_text(encoding="utf-8")).get("status") == "COMPLETE"
    except (OSError, ValueError): return False


def _integrity(path: Path, kind: str) -> None:
    if kind == "sqlite":
        db = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
        try:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok": raise RuntimeError(f"SQLite integrity failed: {path}")
        finally: db.close()
    elif kind == "parquet":
        try:
            import pyarrow.parquet as parquet
            parquet.ParquetFile(path).metadata
        except ImportError:
            import pandas as pd
            pd.read_parquet(path, engine="auto")


def verify_backup(backup: Path, *, root: Path | None = None) -> dict[str, Any]:
    backup = backup.resolve(); manifest_path = backup / MANIFEST
    if not manifest_path.is_file(): raise RuntimeError("Backup manifest is missing.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("status") != "COMPLETE": raise RuntimeError("Backup is not COMPLETE.")
    for item in manifest.get("files", []):
        path = backup / "files" / item["path"]
        if not path.is_file(): raise RuntimeError(f"Backup file is missing: {item['path']}")
        if path.stat().st_size != item["size"] or _sha(path) != item["sha256"]: raise RuntimeError(f"Hash/size mismatch: {item['path']}")
        _integrity(path, item["kind"])
    metadata = manifest.get("metadata", {})
    for name, table, expected in (("trace_count", "decision_traces", metadata.get("trace_count")), ("outcome_count", "outcomes", metadata.get("outcome_count"))):
        if expected is None: continue
        relative = "data/phase9_shadow.sqlite3" if name == "trace_count" else "data/phase10_shadow_evidence.sqlite3"
        candidate = backup / "files" / relative
        db = sqlite3.connect(f"file:{candidate.resolve()}?mode=ro", uri=True)
        try:
            actual = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        finally: db.close()
        if actual != expected: raise RuntimeError(f"Manifest {name} mismatch: {actual} != {expected}")
    for item in metadata.get("evidence_windows", []):
        candidate = backup / "files/data/phase10_shadow_evidence.sqlite3"
        db = sqlite3.connect(f"file:{candidate.resolve()}?mode=ro", uri=True)
        try:
            row = db.execute("SELECT fingerprint FROM evidence_windows WHERE window_id=?", (item["window_id"],)).fetchone()
        finally: db.close()
        if row is None or row[0] != item["fingerprint"]: raise RuntimeError(f"Evidence window fingerprint mismatch: {item['window_id']}")
    return manifest


def restore_backup(backup: Path, destination: Path, *, root: Path, confirm: bool = False) -> Path:
    if not confirm: raise RuntimeError("Restore requires explicit confirmation.")
    destination = destination.resolve(); root = root.resolve()
    if destination == root or destination == root / "data" or root in destination.parents:
        raise RuntimeError("Refusing restore into the active repository or its data directory.")
    if destination.exists(): raise RuntimeError("Restore destination must be a new empty path; active data will not be overwritten.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    manifest = verify_backup(backup, root=root)
    temp = destination.parent / ("." + destination.name + ".restore-incomplete")
    if temp.exists(): shutil.rmtree(temp)
    temp.mkdir()
    try:
        for item in manifest["files"]:
            source = backup / "files" / item["path"]; target = temp / item["path"]
            target.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(source, target)
        for item in manifest["files"]:
            target = temp / item["path"]
            if _sha(target) != item["sha256"]: raise RuntimeError(f"Restored hash mismatch: {item['path']}")
        temp.rename(destination)
    except Exception:
        shutil.rmtree(temp, ignore_errors=True); raise
    return destination


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup"); b.add_argument("--root", required=True); b.add_argument("--destination", required=True); b.add_argument("--retain", type=int, default=0)
    v = sub.add_parser("verify"); v.add_argument("--backup", required=True)
    r = sub.add_parser("restore"); r.add_argument("--backup", required=True); r.add_argument("--destination", required=True); r.add_argument("--root", required=True); r.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    if args.command == "backup": print(create_backup(Path(args.root), Path(args.destination), retain=args.retain)); return 0
    if args.command == "verify": print(json.dumps(verify_backup(Path(args.backup)), indent=2)); return 0
    print(restore_backup(Path(args.backup), Path(args.destination), root=Path(args.root), confirm=args.confirm)); return 0


if __name__ == "__main__": raise SystemExit(main())
