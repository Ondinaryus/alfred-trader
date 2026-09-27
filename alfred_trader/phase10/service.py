"""Small supervised cross-platform entry point for Research Operations."""
from __future__ import annotations

import argparse
import os
import signal
import time
from datetime import datetime, timezone

from alfred_trader.phase9 import ShadowStore, ShadowTradingRunner
from .runner import ShadowEvidenceRunner
from .store import EvidenceStore


def main() -> int:
    parser = argparse.ArgumentParser(description="Run public-data ALFRED shadow evidence service.")
    parser.add_argument("--interval-seconds", type=float, default=60.0)
    parser.add_argument("--phase9-database", default="data/phase9_shadow.sqlite3")
    parser.add_argument("--evidence-database", default="data/phase10_shadow_evidence.sqlite3")
    parser.add_argument("--stop-file", default="data/alfred_phase10_shadow.stop")
    parser.add_argument("--symbol", action="append", dest="symbols")
    args = parser.parse_args()
    if args.interval_seconds < 1:
        raise SystemExit("interval must be at least one second")
    symbols = tuple(args.symbols or ("BTCUSDT", "ETHUSDT", "SOLUSDT"))
    lock_path = os.path.join(os.path.dirname(args.evidence_database), "alfred_phase10_shadow.lock")
    os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
    lock_handle = open(lock_path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            lock_handle.seek(0)
            try:
                msvcrt.locking(lock_handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                lock_handle.close()
                return 0
        else:
            import fcntl
            try:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                lock_handle.close()
                return 0
    except Exception:
        lock_handle.close()
        raise
    phase9_store = ShadowStore(args.phase9_database)
    evidence = EvidenceStore(args.evidence_database)
    evidence_runner = ShadowEvidenceRunner(evidence, phase9_store)
    stop_file = args.stop_file
    evidence_runner.start()
    stopping = False

    def request_stop(_signum, _frame):
        nonlocal stopping
        stopping = True
        evidence_runner.request_stop()

    signal.signal(signal.SIGINT, request_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_stop)
    while not stopping:
        if __import__("os").path.exists(stop_file):
            __import__("os").remove(stop_file)
            break
        point = datetime.now(timezone.utc)
        # This process only calls the existing public-data Phase 9 runner and
        # the append-only evidence layer. It has no authenticated execution path.
        ShadowTradingRunner(phase9_store).run_once(
            as_of=point, symbols=symbols, refresh_public_data=True
        )
        evidence_runner.run_once(as_of=point)
        deadline = time.monotonic() + args.interval_seconds
        while not stopping and time.monotonic() < deadline:
            if os.path.exists(stop_file):
                try:
                    os.remove(stop_file)
                except OSError:
                    pass
                stopping = True
                break
            time.sleep(min(0.25, max(0.01, deadline - time.monotonic())))
    evidence_runner.stop()
    lock_handle.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
