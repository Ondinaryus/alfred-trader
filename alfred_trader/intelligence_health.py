"""Read-only JSON audit of Phase 5–8 evidence and operational freshness."""

from __future__ import annotations

import argparse
import json
import sqlite3
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .intelligence_service import (
    GROUPS, IntelligenceConfig, SourceState, decode_state, freshness, utc,
)

TABLES = {
    "phase5": ("events", "macro_records"),
    "phase6": ("on_chain", "narratives"),
    "phase7": ("candidates", "pools", "risks"),
    "phase8": ("unified_snapshots", "regime_transitions"),
}
DATABASES = {
    "phase5": "news_macro.sqlite3", "phase6": "phase6_intelligence.sqlite3",
    "phase7": "phase7_token_risk.sqlite3", "phase8": "phase8_unified_intelligence.sqlite3",
}


def _open(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    return db


def _time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _serialized_state(state: SourceState, as_of: datetime, config: IntelligenceConfig) -> dict[str, Any]:
    payload = asdict(replace(state, freshness_state=freshness(state, as_of, config.policy(state.component, state.source))))
    return {key: value.isoformat() if isinstance(value, datetime) else value for key, value in payload.items()}


def _source_summary(db: sqlite3.Connection, component: str, source: str,
                    legacy: dict[str, Any] | None, state: SourceState | None,
                    point: datetime, config: IntelligenceConfig) -> dict[str, Any]:
    count = 0
    newest: datetime | None = None
    for group, _, field in GROUPS[component]:
        table = "macro_records" if group == "macro" else group
        count += db.execute(f"SELECT COUNT(*) FROM {table} WHERE source=? AND received_at<=?",
                            (source, point.isoformat())).fetchone()[0]
        order = {"macro_records": "COALESCE(effective_at, received_at)",
                 "candidates": "json_extract(payload_json, '$.discovered_at')"}.get(table, field)
        rows = db.execute(f"SELECT payload_json FROM {table} WHERE source=? AND received_at<=? "
                          f"ORDER BY {order} DESC, received_at DESC LIMIT 20",
                          (source, point.isoformat())).fetchall()
        for (raw,) in rows:
            payload = json.loads(raw)
            observed = _time(payload.get(field) or payload.get("published_at") or payload["received_at"])
            received = _time(payload["received_at"])
            if observed and received and observed <= point and received <= point:
                sample = min(observed, received)
                newest = max(newest, sample) if newest else sample
    if state is None:
        # Legacy health is informational, not a service success checkpoint.
        # A DB containing only historical rows cannot become healthy on its own.
        state = SourceState(component, source, last_attempt_at=_time(legacy.get("checked_at")) if legacy else None,
                            last_observation_at=newest, row_count=count,
                            explicitly_unavailable=bool(legacy and legacy.get("status") in {"UNAVAILABLE", "SOURCE_LIMITED"}),
                            empty=True, last_error=legacy.get("error") if legacy else None)
    else:
        state = replace(state, row_count=count, last_observation_at=newest)
    status = freshness(state, point, config.policy(component, source))
    return {"source": source, "last_attempt_at": state.last_attempt_at.isoformat() if state.last_attempt_at else None,
            "last_success_at": state.last_success_at.isoformat() if state.last_success_at else None,
            "last_observation_at": newest.isoformat() if newest else None,
            "freshness_state": status, "failure_count": state.failure_count,
            "last_error": state.last_error, "row_count": count}


def audit(data_dir: Path = Path("data"), *, as_of: datetime | None = None,
          config: IntelligenceConfig | None = None) -> dict[str, Any]:
    """Never creates a database, initializes a store, or starts a public adapter."""
    point = utc(as_of or datetime.now(timezone.utc))
    policy = config or IntelligenceConfig()
    states: dict[tuple[str, str], SourceState] = {}
    health_db = _open(data_dir / "intelligence_service.sqlite3")
    if health_db:
        with health_db:
            try:
                for (raw,) in health_db.execute("SELECT payload_json FROM source_status"):
                    state = decode_state(json.loads(raw))
                    states[state.component, state.source] = state
            except sqlite3.Error:
                pass
        health_db.close()
    components: dict[str, Any] = {}
    for component, filename in DATABASES.items():
        path = data_dir / filename
        entry: dict[str, Any] = {"database": filename, "exists": path.is_file(), "tables": {}, "sources": []}
        db = _open(path)
        if db is None:
            entry["freshness_state"] = "UNAVAILABLE"
            components[component] = entry
            continue
        try:
            for table in TABLES[component]:
                count, newest = db.execute(f"SELECT COUNT(*), MAX(as_of) FROM {table}").fetchone() if component == "phase8" else (
                    db.execute(f"SELECT COUNT(*), MAX(received_at) FROM {table}").fetchone())
                entry["tables"][table] = {"count": count, "newest_timestamp": newest}
            if component == "phase8":
                entry["latest_snapshot_at"] = entry["tables"]["unified_snapshots"]["newest_timestamp"]
                latest = db.execute("SELECT payload_json FROM unified_snapshots WHERE as_of<=? ORDER BY as_of DESC LIMIT 1",
                                    (point.isoformat(),)).fetchone()
                if latest:
                    payload = json.loads(latest[0])
                    available = [payload[name] for name in
                        ("market", "derivatives", "news_events", "macro", "on_chain", "narrative", "token_discovery")
                        if payload[name]["availability"] == "AVAILABLE"]
                    observed = max((_time(item.get("observed_at")) for item in available if item.get("observed_at")), default=None)
                    component_state = SourceState(component, "unified", last_observation_at=observed,
                        empty=len(available) < 7)
                    entry["freshness_state"] = freshness(component_state, point, policy.policies["phase8"])
                else:
                    entry["freshness_state"] = "UNAVAILABLE"
                entry["sources"] = [_serialized_state(state, point, policy)
                    for (part, _), state in sorted(states.items()) if part == component]
            else:
                legacy = {row[0]: json.loads(row[1]) for row in db.execute("SELECT source,payload_json FROM source_health")}
                known = set(legacy) | {source for part, source in states if part == component}
                for group, _, _ in GROUPS[component]:
                    table = "macro_records" if group == "macro" else group
                    known.update(row[0] for row in db.execute(f"SELECT DISTINCT source FROM {table}"))
                entry["sources"] = [_source_summary(db, component, name, legacy.get(name),
                    states.get((component, name)), point, policy) for name in sorted(known)]
                statuses = [source["freshness_state"] for source in entry["sources"]]
                entry["freshness_state"] = ("DEGRADED" if any(item == "HEALTHY" for item in statuses)
                    and any(item != "HEALTHY" for item in statuses) else
                    "HEALTHY" if statuses and all(item == "HEALTHY" for item in statuses) else
                    "STALE" if any(item == "STALE" for item in statuses) else "UNAVAILABLE")
        except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
            entry["freshness_state"] = "UNAVAILABLE"
            entry["error"] = f"{type(exc).__name__}: {exc}"[:200]
        finally:
            db.close()
        components[component] = entry
    return {"schema_version": "intelligence-health-v0.11", "as_of": point.isoformat(), "components": components}


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only JSON audit of local Phase 5–8 databases")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()
    print(json.dumps(audit(args.data_dir), sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
