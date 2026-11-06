"""Opt-in, public-only Phase 5–8 supervisor. Importing does not start it."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import signal
import sqlite3
import threading
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from alfred_trader.news.adapters import DEFAULT_ADAPTERS as NEWS_ADAPTERS
from alfred_trader.news.contracts import AvailabilityStatus, SourceHealth as NewsHealth
from alfred_trader.news.store import NewsMacroStore
from alfred_trader.phase6.adapters import DEFAULT_ADAPTERS as PHASE6_ADAPTERS
from alfred_trader.phase6.contracts import Phase6Availability, Phase6Health
from alfred_trader.phase6.store import Phase6Store
from alfred_trader.phase7.adapters import DEFAULT_ADAPTERS as PHASE7_ADAPTERS
from alfred_trader.phase7.contracts import Availability as Phase7Availability, SourceHealth as Phase7Health
from alfred_trader.phase7.store import Phase7Store
from alfred_trader.phase8.contracts import RegimeSnapshot, RegimeTransition, fingerprint_payload
from alfred_trader.phase8.inputs import DEFAULT_FRESHNESS_LIMITS, build_unified_snapshot
from alfred_trader.phase8.store import Phase8Store, _jsonable

LOG = logging.getLogger("alfred.intelligence")
UTC = timezone.utc
VERSION = "intelligence-service-v0.11"
GROUPS = {
    "phase5": (("events", "save_event", "published_at"), ("macro", "save_macro", "effective_at")),
    "phase6": (("on_chain", "save_on_chain", "observed_at"), ("narratives", "save_narrative", "observed_at")),
    "phase7": (("candidates", "save_candidate", "discovered_at"), ("pools", "save_pool", "observed_at"),
               ("risks", "save_risk", "observed_at")),
}


def utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC)


@dataclass(frozen=True)
class FreshnessPolicy:
    poll_seconds: int
    max_age_seconds: int
    max_backoff_seconds: int = 86400

    def __post_init__(self) -> None:
        if min(self.poll_seconds, self.max_age_seconds, self.max_backoff_seconds) < 1:
            raise ValueError("poll, freshness and backoff intervals must be positive")


DEFAULT_POLICIES: Mapping[str, FreshnessPolicy] = {
    "phase5": FreshnessPolicy(3600, 86400),
    "phase6": FreshnessPolicy(3600, 86400),
    "phase7": FreshnessPolicy(3600, 86400),
    "phase8": FreshnessPolicy(900, 7200),
}
# Overrides prevent repeated calls to slow daily sources or to unavailable capabilities.
SOURCE_POLICIES: Mapping[tuple[str, str], FreshnessPolicy] = {
    **{("phase5", name): FreshnessPolicy(86400, 259200) for name in
       ("US Treasury", "FRED SP500", "FRED NASDAQCOM", "FRED VIXCLS", "FRED DTWEXBGS",
        "BLS CPI", "BLS Employment Situation")},
    ("phase6", "mempool.space"): FreshnessPolicy(900, 3600),
    ("phase6", "Blockchain.com Charts"): FreshnessPolicy(21600, 172800),
    **{(component, name): FreshnessPolicy(86400, 86400) for component, name in (
        ("phase6", "Exchange flows / whale transfers"), ("phase6", "Stablecoin flows / bridges"),
        ("phase7", "Holder concentration / LP lock / admin authorities"),
        ("phase7", "Honeypot / transfer restriction simulation"))},
}


@dataclass(frozen=True)
class IntelligenceConfig:
    news_path: Path = Path("data/news_macro.sqlite3")
    phase6_path: Path = Path("data/phase6_intelligence.sqlite3")
    phase7_path: Path = Path("data/phase7_token_risk.sqlite3")
    phase8_path: Path = Path("data/phase8_unified_intelligence.sqlite3")
    historical_path: Path = Path("data/alfred_historical.sqlite3")
    derivatives_path: Path = Path("data/alfred_derivatives_features.sqlite3")
    health_path: Path = Path("data/intelligence_service.sqlite3")
    symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    policies: Mapping[str, FreshnessPolicy] = field(default_factory=lambda: dict(DEFAULT_POLICIES))
    source_policies: Mapping[tuple[str, str], FreshnessPolicy] = field(default_factory=lambda: dict(SOURCE_POLICIES))
    phase8_freshness: Mapping[str, timedelta] = field(default_factory=lambda: dict(DEFAULT_FRESHNESS_LIMITS))

    def policy(self, component: str, source: str) -> FreshnessPolicy:
        return self.source_policies.get((component, source), self.policies[component])


@dataclass(frozen=True)
class SourceState:
    component: str
    source: str
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    last_observation_at: datetime | None = None
    freshness_state: str = "UNAVAILABLE"
    failure_count: int = 0
    last_error: str | None = None
    row_count: int = 0
    next_attempt_at: datetime | None = None
    failed: bool = False
    empty: bool = True
    explicitly_unavailable: bool = False
    regime_started_at: datetime | None = None


def freshness(state: SourceState, as_of: datetime, policy: FreshnessPolicy) -> str:
    point = utc(as_of)
    observed = state.last_observation_at
    if state.explicitly_unavailable or observed is None or utc(observed) > point:
        return "UNAVAILABLE"
    if point - utc(observed) > timedelta(seconds=policy.max_age_seconds):
        return "STALE"
    return "DEGRADED" if state.failed or state.empty else "HEALTHY"


class IntelligenceHealthStore:
    """Operational state only; append-only evidence is owned by its phase store."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS source_status (
                component TEXT NOT NULL, source TEXT NOT NULL, payload_json TEXT NOT NULL,
                PRIMARY KEY(component, source))""")

    def get(self, component: str, source: str) -> SourceState | None:
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT payload_json FROM source_status WHERE component=? AND source=?",
                             (component, source)).fetchone()
        return decode_state(json.loads(row[0])) if row else None

    def save(self, state: SourceState) -> None:
        payload = asdict(state)
        for key in ("last_attempt_at", "last_success_at", "last_observation_at", "next_attempt_at", "regime_started_at"):
            payload[key] = utc(payload[key]).isoformat() if payload[key] else None
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR REPLACE INTO source_status VALUES (?,?,?)",
                       (state.component, state.source, json.dumps(payload, sort_keys=True)))


def decode_state(payload: dict[str, Any]) -> SourceState:
    for key in ("last_attempt_at", "last_success_at", "last_observation_at", "next_attempt_at", "regime_started_at"):
        payload[key] = datetime.fromisoformat(payload[key]) if payload.get(key) else None
    return SourceState(**payload)


def _stats(store: Any, component: str, source: str, as_of: datetime) -> tuple[int, datetime | None]:
    count = 0
    newest: datetime | None = None
    with store._connect() as db:
        for group, _, observed_field in GROUPS[component]:
            table = "macro_records" if group == "macro" else group
            count += db.execute(f"SELECT COUNT(*) FROM {table} WHERE source=? AND received_at<=?",
                                (source, as_of.isoformat())).fetchone()[0]
            # Phase 5 macro and Phase 7 candidate observation clocks are in
            # immutable payloads, not an indexed table column.
            column = {"effective_at", "published_at", "observed_at"}
            order = observed_field if observed_field in column else "received_at"
            rows = db.execute(f"SELECT payload_json FROM {table} WHERE source=? AND received_at<=? "
                              f"ORDER BY {order} DESC LIMIT 10", (source, as_of.isoformat())).fetchall()
            for (raw,) in rows:
                record = json.loads(raw)
                observed = record.get(observed_field) or record.get("published_at") or record["received_at"]
                if observed_field == "discovered_at":
                    observed = record["discovered_at"]
                instant = min(utc(datetime.fromisoformat(observed)), utc(datetime.fromisoformat(record["received_at"])))
                if instant <= as_of and (newest is None or instant > newest):
                    newest = instant
    return count, newest


def _regime(payload: Mapping[str, Any]) -> RegimeSnapshot:
    data = dict(payload)
    data["as_of"] = datetime.fromisoformat(data["as_of"])
    data["transition_history"] = tuple(RegimeTransition(
        transition_id=row["transition_id"], as_of=datetime.fromisoformat(row["as_of"]),
        previous_regime=row["previous_regime"], new_regime=row["new_regime"],
        reasons=tuple(row["reasons"]), fingerprint=row["fingerprint"])
        for row in data.get("transition_history", ())[-1:])
    return RegimeSnapshot(**data)


def _digest(payload: Any) -> str:
    """Stable evidence identity excluding as_of and elapsed-age counters."""
    payload = _jsonable(payload)
    domains = ("market", "derivatives", "news_events", "macro", "on_chain", "narrative", "token_discovery")
    data = {name: {key: payload[name][key] for key in
           ("availability", "observed_at", "received_at", "values", "unknowns", "provenance", "quality")}
            for name in domains}
    for domain, field in (("news_events", "event_recency_seconds"),
                          ("macro", "macro_event_proximity_hours")):
        data[domain]["values"] = {key: value for key, value in data[domain]["values"].items() if key != field}
    data["overall_regime"] = payload["regime"]["overall"]
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class IntelligenceSupervisor:
    def __init__(self, config: IntelligenceConfig = IntelligenceConfig(), *,
                 adapters: Mapping[str, Iterable[Any]] | None = None,
                 build_snapshot: Callable[..., Any] = build_unified_snapshot,
                 clock: Callable[[], datetime] | None = None) -> None:
        self.config = config
        self.adapters = {"phase5": NEWS_ADAPTERS, "phase6": PHASE6_ADAPTERS, "phase7": PHASE7_ADAPTERS}
        if adapters is not None:
            self.adapters.update({key: tuple(value) for key, value in adapters.items()})
        self.build_snapshot = build_snapshot
        self.clock = clock or (lambda: datetime.now(UTC))
        self.stop_event = threading.Event()
        self.health = IntelligenceHealthStore(config.health_path)
        self._source_initialized: set[tuple[str, str]] = set()
        self._phase8_index_ready = False

    def _store(self, component: str) -> Any:
        return {"phase5": lambda: NewsMacroStore(self.config.news_path),
                "phase6": lambda: Phase6Store(self.config.phase6_path),
                "phase7": lambda: Phase7Store(self.config.phase7_path)}[component]()

    def _refresh_source(self, component: str, adapter: Any, point: datetime, *, live: bool = False) -> None:
        source = str(adapter.source)
        old = self.health.get(component, source) or SourceState(component, source)
        if old.next_attempt_at and old.next_attempt_at > point:
            return
        policy = self.config.policy(component, source)
        failed = unavailable = False
        error = None
        seen = 0
        count, observed = old.row_count, old.last_observation_at
        inserted = 0
        source_key = (component, source)
        LOG.info("refresh started component=%s source=%s", component, source)
        try:
            store = self._store(component)
            result = adapter.fetch(received_at=point)
            completed = utc(self.clock()) if live else point
            if completed < point:
                raise ValueError("system clock moved backwards during source fetch")
            records = [(record, save, field) for group, save, field in GROUPS[component]
                       for record in getattr(result, group)]
            if live:
                completed_records = []
                for record, save, field in records:
                    changes = {"received_at": completed}
                    # Current-value adapters stamp the supplied request time
                    # as their observation. Do not claim that a value returned
                    # later was known when the request began.
                    for name in ("observed_at", "discovered_at", "published_at"):
                        if getattr(record, name, None) == point:
                            changes[name] = completed
                    completed_records.append((replace(record, **changes), save, field))
                records = completed_records
            for record, _, field in records:
                observed_at = getattr(record, field, None) or record.received_at
                if utc(record.received_at) > completed or utc(observed_at) > completed:
                    raise ValueError("future evidence rejected before any insertion")
            status = getattr(getattr(result, "health", None), "status", None)
            unavailable = status is not None and status.value in {"UNAVAILABLE", "SOURCE_LIMITED"}
            if unavailable and records:
                raise ValueError("unavailable source returned records; rejected before insertion")
            pool_hashes = {}
            if component == "phase7" and source == "GeckoTerminal":
                for record, save, _ in records:
                    if save == "save_pool":
                        bucket = int(record.received_at.timestamp()) // policy.poll_seconds
                        pool_hashes[record.fingerprint] = fingerprint_payload({
                            "version": VERSION, "source": source, "chain": record.chain,
                            "pool": record.pool_address.lower(), "bucket": bucket,
                            "raw": record.raw_payload,
                            "market": (record.liquidity_usd, record.volume_24h_usd,
                                       record.price_usd, record.buy_count, record.sell_count),
                        })
                if any(save == "save_risk" and record.evidence.get("pool_fingerprint") not in pool_hashes
                       for record, save, _ in records):
                    raise ValueError("token risk has no matching pool observation")
            for record, save, _ in records:
                # These are live observations of unchanged public values, not
                # immutable historical events. The v0.11 fingerprint includes
                # a bounded observation bucket so identical prices/fees do not
                # mask that a *new* sample was actually received. Replay of the
                # same bucket remains idempotent. Other records keep v1 identity.
                if component == "phase6" and source in {"mempool.space", "DefiLlama"}:
                    bucket = int(record.received_at.timestamp()) // policy.poll_seconds
                    record = replace(record, fingerprint=fingerprint_payload({
                        "version": VERSION, "source": source, "chain": record.chain,
                        "entity": record.entity, "metric": record.metric,
                        "bucket": bucket, "raw": record.fingerprint,
                    }))
                if component == "phase7" and source == "GeckoTerminal":
                    if save == "save_pool":
                        record = replace(record, fingerprint=pool_hashes[record.fingerprint])
                    elif save == "save_risk":
                        parent = pool_hashes.get(record.evidence.get("pool_fingerprint"))
                        if parent is None:
                            raise ValueError("token risk has no matching pool observation")
                        record = replace(record, evidence={**record.evidence, "pool_fingerprint": parent},
                            fingerprint=fingerprint_payload({"version": VERSION, "pool": parent,
                                "chain": record.chain, "token": record.token_address.lower()}))
                if getattr(store, save)(record):
                    inserted += 1
                    sample = getattr(record, next(field for _, method, field in GROUPS[component] if method == save), None)
                    sample = sample or getattr(record, "published_at", None) or record.received_at
                    sample = min(utc(sample), utc(record.received_at))
                    if observed is None or sample > observed:
                        observed = sample
            seen = len(records)
            limited = status is not None and status.value not in {"HEALTHY", "AVAILABLE"}
            error = str(getattr(result.health, "error", "") or "")[:240] if unavailable else None
            health_class, healthy, degraded = {"phase5": (NewsHealth, AvailabilityStatus.HEALTHY, AvailabilityStatus.DEGRADED),
                "phase6": (Phase6Health, Phase6Availability.HEALTHY, Phase6Availability.DEGRADED),
                "phase7": (Phase7Health, Phase7Availability.HEALTHY, Phase7Availability.DEGRADED)}[component]
            health = result.health or health_class(source, adapter.reliability,
                healthy if seen else degraded, completed, records_seen=seen)
            if live and result.health:
                health = replace(health, checked_at=completed)
            if not seen and health.status.value in {"HEALTHY", "AVAILABLE"}:
                health = replace(health, status=degraded)
            store.save_health(health)
            if source_key not in self._source_initialized:
                count, observed = _stats(store, component, source, completed)
                self._source_initialized.add(source_key)
            else:
                count += inserted
            LOG.info("source success component=%s source=%s records=%d inserted=%d rows=%d",
                     component, source, seen, inserted, count)
        except Exception as exc:
            self._source_initialized.discard(source_key)  # reconcile a partial write on the next successful poll
            failed = True
            error = f"{type(exc).__name__}: {exc}"[:240]
            LOG.warning("source failure component=%s source=%s error=%s", component, source, error)
            # A failed HTTP call never marks an old observation as refreshed.
        failures = old.failure_count + 1 if failed else 0
        backoff = min(policy.max_backoff_seconds, policy.poll_seconds * 2 ** min(failures, 8)) if failed else policy.poll_seconds
        settled = completed if not failed else (max(point, utc(self.clock())) if live else point)
        state = replace(old, last_attempt_at=point, last_success_at=settled if not failed and not unavailable else old.last_success_at,
                        last_observation_at=observed, failure_count=failures, last_error=error,
                        row_count=count, next_attempt_at=settled + timedelta(seconds=backoff),
                        failed=failed, empty=seen == 0 or (not failed and limited), explicitly_unavailable=unavailable)
        state = replace(state, freshness_state=freshness(state, settled, policy))
        self.health.save(state)
        if state.freshness_state != old.freshness_state:
            LOG.info("freshness transition component=%s source=%s %s->%s",
                     component, source, old.freshness_state, state.freshness_state)
        if failed:
            LOG.info("retry/backoff component=%s source=%s seconds=%d", component, source, backoff)

    def _refresh_phase8(self, point: datetime) -> None:
        for symbol in self.config.symbols:
            old = self.health.get("phase8", symbol) or SourceState("phase8", symbol)
            if old.next_attempt_at and old.next_attempt_at > point:
                continue
            policy = self.config.policy("phase8", symbol)
            try:
                store = Phase8Store(self.config.phase8_path)
                previous = None
                previous_digest = None
                with store._connect() as db:
                    if not self._phase8_index_ready:
                        db.execute("""CREATE INDEX IF NOT EXISTS intelligence_v011_symbol_as_of_idx
                            ON unified_snapshots(json_extract(payload_json, '$.market.values.symbol'), as_of DESC)""")
                        self._phase8_index_ready = True
                    row = db.execute("""SELECT payload_json FROM unified_snapshots
                        WHERE json_extract(payload_json, '$.market.values.symbol')=? AND as_of<=?
                        ORDER BY as_of DESC LIMIT 1""", (symbol, point.isoformat())).fetchone()
                if row:
                    payload = json.loads(row[0])
                    previous = _regime(payload["regime"])
                    previous_digest = _digest(payload)
                    # Operational anchor persists across restarts. Legacy rows
                    # without an anchor conservatively wait one full duration.
                    anchor = old.regime_started_at or (previous.transition_history[-1].as_of
                        if previous.transition_history else previous.as_of)
                    previous = replace(previous, as_of=anchor)
                snapshot = self.build_snapshot(point, symbol=symbol,
                    historical_path=self.config.historical_path, derivatives_path=self.config.derivatives_path,
                    news_path=self.config.news_path, phase6_path=self.config.phase6_path,
                    phase7_path=self.config.phase7_path, previous=previous,
                    freshness_limits=dict(self.config.phase8_freshness))
                digest = _digest(snapshot)
                inserted = False
                if previous_digest != digest:
                    # Phase 8 v1 fingerprint omits evidence values. The opt-in
                    # service supplies a versioned *new* identity; existing v1
                    # rows and consumers remain untouched.
                    identity = fingerprint_payload({"version": VERSION, "symbol": symbol,
                        "as_of": point.isoformat(), "evidence_digest": digest})
                    inserted = store.save_snapshot(replace(snapshot, fingerprint=identity))
                LOG.info("Phase 8 snapshot %s symbol=%s", "produced" if inserted else "skipped", symbol)
                latest = max((item.observed_at for item in (snapshot.market, snapshot.derivatives,
                    snapshot.news_events, snapshot.macro, snapshot.on_chain, snapshot.narrative, snapshot.token_discovery)
                    if item.availability.value == "AVAILABLE" and item.observed_at), default=None)
                domains = (snapshot.market, snapshot.derivatives, snapshot.news_events, snapshot.macro,
                           snapshot.on_chain, snapshot.narrative, snapshot.token_discovery)
                partial = any(item.availability.value != "AVAILABLE" for item in domains)
                regime_started = (old.regime_started_at or previous.as_of) if previous is not None and (
                    previous.overall == snapshot.regime.overall) else point
                state = replace(old, last_attempt_at=point, last_success_at=point if latest else old.last_success_at,
                    last_observation_at=latest, row_count=store.snapshot_count(), failure_count=0,
                    failed=False, empty=latest is None or partial, explicitly_unavailable=False, last_error=None,
                    next_attempt_at=point + timedelta(seconds=policy.poll_seconds), regime_started_at=regime_started)
                state = replace(state, freshness_state=freshness(state, point, policy))
            except Exception as exc:
                failures = old.failure_count + 1
                backoff = min(policy.max_backoff_seconds, policy.poll_seconds * 2 ** min(failures, 8))
                LOG.warning("Phase 8 source failure symbol=%s error=%s; retry in %ds", symbol, exc, backoff)
                state = replace(old, last_attempt_at=point, failure_count=failures, failed=True,
                    last_error=f"{type(exc).__name__}: {exc}"[:240],
                    next_attempt_at=point + timedelta(seconds=backoff))
                state = replace(state, freshness_state=freshness(state, point, policy))
            self.health.save(state)
            if old.freshness_state != state.freshness_state:
                LOG.info("freshness transition component=phase8 source=%s %s->%s",
                         symbol, old.freshness_state, state.freshness_state)

    def run_cycle(self, as_of: datetime | None = None) -> None:
        point = utc(as_of or self.clock())
        for component in ("phase5", "phase6", "phase7"):
            for adapter in self.adapters[component]:
                self._refresh_source(component, point=utc(self.clock()) if as_of is None else point,
                                     adapter=adapter, live=as_of is None)
                if self.stop_event.is_set():
                    return
        self._refresh_phase8(utc(self.clock()) if as_of is None else point)

    def stop(self) -> None:
        self.stop_event.set()

    def run_forever(self) -> None:
        LOG.info("intelligence supervisor started")
        try:
            while not self.stop_event.is_set():
                self.run_cycle()
                if self.stop_event.is_set():
                    break
                now = utc(self.clock())
                due = [state.next_attempt_at for component in ("phase5", "phase6", "phase7")
                       for adapter in self.adapters[component]
                       if (state := self.health.get(component, adapter.source)) and state.next_attempt_at]
                due.extend(state.next_attempt_at for symbol in self.config.symbols
                           if (state := self.health.get("phase8", symbol)) and state.next_attempt_at)
                delay = min(((item - now).total_seconds() for item in due), default=60.0)
                self.stop_event.wait(max(1.0, delay))
        finally:
            LOG.info("intelligence supervisor stopped")


def main() -> int:
    parser = argparse.ArgumentParser(description="Opt-in public Phase 5–8 intelligence supervisor")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--poll-seconds", type=int, help="Override all source polling intervals (>=60)")
    args = parser.parse_args()
    if args.poll_seconds is not None and args.poll_seconds < 60:
        parser.error("public-source polling must be >=60 seconds")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    base = args.data_dir
    policies = dict(DEFAULT_POLICIES)
    sources = dict(SOURCE_POLICIES)
    if args.poll_seconds:
        policies = {name: replace(policy, poll_seconds=args.poll_seconds) for name, policy in policies.items()}
        sources = {name: replace(policy, poll_seconds=args.poll_seconds) for name, policy in sources.items()}
    config = IntelligenceConfig(news_path=base / "news_macro.sqlite3",
        phase6_path=base / "phase6_intelligence.sqlite3", phase7_path=base / "phase7_token_risk.sqlite3",
        phase8_path=base / "phase8_unified_intelligence.sqlite3", health_path=base / "intelligence_service.sqlite3",
        historical_path=base / "alfred_historical.sqlite3",
        derivatives_path=base / "alfred_derivatives_features.sqlite3", policies=policies, source_policies=sources)
    base.mkdir(parents=True, exist_ok=True)
    # A second foreground instance must not double the public request rate or
    # compete for operational status. This is an OS lock, not a stale PID file.
    with (base / "intelligence_service.lock").open("a+b") as lock:
        lock.seek(0, 2)
        if lock.tell() == 0:
            lock.write(b"\0")
            lock.flush()
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise SystemExit("intelligence supervisor already running (lock unavailable)") from exc
        supervisor = IntelligenceSupervisor(config)
        signal.signal(signal.SIGTERM, lambda *_: supervisor.stop())
        signal.signal(signal.SIGINT, lambda *_: supervisor.stop())
        supervisor.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
