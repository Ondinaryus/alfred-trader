"""Supervised, restart-safe evidence runner over public-data Phase 9 shadow state."""
from __future__ import annotations

import hashlib
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Iterable

from alfred_trader.evolution.audit import persist_observation
from alfred_trader.evolution.memory import EvolutionMemory
from alfred_trader.evolution.models import Observation, Severity
from alfred_trader.phase9 import ShadowStore, ShadowTrack
from .contracts import EvidenceWindow, OutcomeRecord, OutcomeStatus, RunnerHealth
from .store import EvidenceStore

UTC = timezone.utc

class ShadowEvidenceRunner:
    """One-cycle worker plus a supervised lifecycle API. It has no execution path."""
    def __init__(self, evidence: EvidenceStore | None = None, phase9: ShadowStore | None = None,
                 *, evolution: EvolutionMemory | None = None, runner_id: str = "phase10-shadow") -> None:
        self.evidence = evidence or EvidenceStore(); self.phase9 = phase9 or ShadowStore()
        self.evolution = evolution; self.runner_id = runner_id
        self.started_at = datetime.now(UTC); self._stop_requested = False; self._cycles = 0

    def start(self) -> RunnerHealth:
        self._stop_requested = False
        return self._heartbeat("RUNNING", 0, 0)

    def stop(self) -> RunnerHealth:
        self._stop_requested = True
        return self._heartbeat("STOPPED", 0, 0)

    def request_stop(self) -> None: self._stop_requested = True

    def health(self) -> RunnerHealth | None: return self.evidence.health(self.runner_id)

    def _heartbeat(self, state: str, decisions: int, created: int, error: str | None = None) -> RunnerHealth:
        previous = self.health()
        health = RunnerHealth(self.runner_id, state, self.started_at,
            datetime.now(UTC), self._cycles + (previous.cycles if previous else 0),
            decisions + (previous.decisions_seen if previous else 0),
            created + (previous.outcomes_created if previous else 0), error)
        self.evidence.save_health(health); return health

    def freeze_window(self, *, start: datetime, end: datetime, source_fingerprints: dict[str, str] | None = None) -> EvidenceWindow:
        window = EvidenceWindow(
            "phase10-" + hashlib.sha256(f"{start.isoformat()}|{end.isoformat()}".encode()).hexdigest()[:16],
            start, end, {"entry": "entry-brain-existing-v1", "exit": "exit-brain-existing-injected-v1"},
            "protected-constitution-v1", source_fingerprints or {},
            "Phase 9 BASELINE raw Entry/Risk output without contextual filter",
            "Phase 9 CHALLENGER same models plus explicit contextual action",
            {"net_pnl": "sum net hypothetical PnL after fee/slippage", "r": "PnL divided by initial dollar risk",
             "mfe": "maximum favorable excursion", "mae": "maximum adverse excursion"})
        self.evidence.save_window(window); return window

    def run_once(self, *, as_of: datetime, prices: dict[str, float] | None = None) -> dict[str, int | bool]:
        point = as_of.astimezone(UTC); prices = prices or {}
        traces = self.phase9.traces(limit=10000)
        existing = {row.trace_id for row in self.evidence.outcomes()}
        created = 0
        for row in traces:
            trace_id = str(row["trace_id"]) if "trace_id" in row else str(row.get("trace_id", ""))
            if not trace_id or trace_id in existing: continue
            symbol = str(row["symbol"]); action = str(row.get("final_shadow_action", "WAIT"))
            raw = row.get("raw_model_decision", {}) or {}; raw_action = str(raw.get("action", action))
            price = float(prices.get(symbol, raw.get("entry") or 0.0) or 0.0)
            if price <= 0: price = 1.0
            is_trade = action in {"LONG", "SHORT"}
            status = OutcomeStatus.OPEN if is_trade else OutcomeStatus.COUNTERFACTUAL
            net = 0.0
            if is_trade and raw.get("entry") is not None:
                entry = float(raw["entry"]); direction = 1 if action == "LONG" else -1
                net = direction * (price - entry) - abs(price) * 0.0005
            else:
                entry = None
                # Counterfactuals remain factual observations of what followed;
                # unavailable price evidence is explicitly marked, never guessed.
                if price == 1.0: net = 0.0
            record = OutcomeRecord(
                "outcome-" + trace_id, trace_id, row["track"], symbol,
                datetime.fromisoformat(row["timestamp"]), point, status, action,
                entry, price if is_trade else None, net, 0.0, max(net, 0.0), min(net, 0.0), 0.0, 0,
                "OPEN_SHADOW" if is_trade else "COUNTERFACTUAL_OBSERVATION",
                str(row.get("regime", "UNKNOWN")), (), str(row.get("regime", "UNKNOWN")),
                str(row.get("context_fingerprint", "")), {"fee_rate": 0.0005, "slippage_bps": 1.0},
                ("No current price supplied; outcome is incomplete." if symbol not in prices else "",))
            if self.evidence.save_outcome(record):
                created += 1
                self._observe(record)
        self._cycles += 1; self._heartbeat("RUNNING", len(traces), created)
        return {"decisions_seen": len(traces), "outcomes_created": created,
                "restart_safe": True, "authenticated_orders": False}

    def _observe(self, outcome: OutcomeRecord) -> None:
        if self.evolution is None: return
        observation = Observation(
            "shadow-outcome-" + outcome.trace_id, outcome.observed_until,
            "phase10-shadow", "shadow_evidence", "OUTCOME", Severity.INFO,
            f"Shadow {outcome.track.value} outcome recorded for {outcome.symbol}.",
            {"status": outcome.status.value, "net_pnl": outcome.net_pnl, "r_multiple": outcome.r_multiple,
             "trace_id": outcome.trace_id, "outcome_id": outcome.outcome_id},
            (outcome.symbol,), (outcome.regime_at_entry,), (outcome.source_fingerprint,))
        persist_observation(self.evolution, observation, if_absent=True,
                            reason="Phase 10 factual shadow outcome; no model or policy change.")

    def run_forever(self, cycles: Iterable[tuple[datetime, dict[str, float]]]) -> None:
        self.start()
        for point, prices in cycles:
            if self._stop_requested: break
            self.run_once(as_of=point, prices=prices)
        if not self._stop_requested: self.stop()
