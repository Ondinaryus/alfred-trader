from __future__ import annotations

import sqlite3
from pathlib import Path

from alfred_trader.migration_dry_run import validate_instance


def test_dry_run_reads_without_leases_or_writes(tmp_path):
    data = tmp_path / "data"; data.mkdir()
    with sqlite3.connect(data / "phase9_shadow.sqlite3") as db:
        db.execute("create table decision_traces(trace_id text)"); db.execute("insert into decision_traces values ('t1')")
    with sqlite3.connect(data / "phase10_shadow_evidence.sqlite3") as db:
        db.execute("create table outcomes(trace_id text)"); db.execute("create table evidence_windows(window_id text, fingerprint text)")
        db.execute("insert into outcomes values ('t1')"); db.execute("insert into evidence_windows values ('w2','fp')")
    result = validate_instance(tmp_path)
    assert result["decision_traces"] == 1 and result["outcomes"] == 1
    assert result["lease_acquired"] is False and result["writes_performed"] is False
