"""Durable, deduplicated operational alerts for the derivatives archive.

The alerting layer is deliberately independent from collection logic.  It
stores only sanitized operational context, keeps the existing ``LocalAlert``
ledger readable, and treats optional webhook delivery as best effort.  A
webhook failure must never stop or restart the collector.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Iterator, Mapping, Protocol
from urllib.parse import urlsplit

from .operations import (
    AlertSeverity,
    ArchiveOperationsStore,
    LocalAlert,
)


DEFAULT_ALERT_COOLDOWN = timedelta(minutes=5)
ALERT_STATE_SCHEMA_VERSION = "phase4d-alert-state-v1"


def _utc(value: datetime, name: str = "timestamp") -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware UTC.")
    return value.astimezone(timezone.utc)


def _required(value: str, name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{name} cannot be empty.")
    return normalized


_URL = re.compile(r"https?://[^\s\"']+", re.IGNORECASE)
_BEARER = re.compile(r"\bBearer\s+[^\s,;]+", re.IGNORECASE)
_NAMED_SECRET = re.compile(
    r"\b(api[_-]?(?:key|secret)|access[_-]?token|auth[_-]?token|"
    r"client[_-]?secret|password|credential)\s*[:=]\s*[^\s,;]+",
    re.IGNORECASE,
)
_TOKEN = re.compile(
    r"\b(?:gh[pousre]_|github_pat_)[A-Za-z0-9_]{12,}", re.IGNORECASE
)
_SENSITIVE_KEYS = (
    "authorization",
    "credential",
    "password",
    "secret",
    "token",
    "api_key",
    "apikey",
    "webhook",
    "url",
)


def _sanitize_string(value: str) -> str:
    sanitized = _URL.sub("<redacted-url>", value)
    sanitized = _BEARER.sub("Bearer <redacted>", sanitized)
    sanitized = _NAMED_SECRET.sub(lambda match: f"{match.group(1)}=<redacted>", sanitized)
    return _TOKEN.sub("<redacted-token>", sanitized)


def sanitize_alert_value(value: object, *, key: str | None = None) -> object:
    """Return a JSON-safe value with credential-like content removed."""

    if key is not None and any(part in key.lower() for part in _SENSITIVE_KEYS):
        return "<redacted>"
    if isinstance(value, Mapping):
        return {
            str(item_key): sanitize_alert_value(item, key=str(item_key))
            for item_key, item in value.items()
        }
    if isinstance(value, (tuple, list, set)):
        return [sanitize_alert_value(item) for item in value]
    if isinstance(value, str):
        return _sanitize_string(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _sanitize_string(str(value))


class AlertLifecycleStatus(str, Enum):
    OPEN = "OPEN"
    RECOVERED = "RECOVERED"


@dataclass(frozen=True)
class AlertEvent:
    """One operational alert occurrence.

    ``alert_key`` is stable for one condition, for example
    ``BTCUSDT:DEPTH:SOURCE_STALE``.  Recovery events reuse that key and set
    ``recovery=True`` so they bypass the normal cooldown exactly once.
    """

    alert_key: str
    timestamp: datetime
    severity: AlertSeverity
    event: str
    component: str
    message: str
    symbol: str | None = None
    service_instance_id: str | None = None
    collector_instance_id: str | None = None
    health_summary: Mapping[str, object] = field(default_factory=dict)
    metadata: Mapping[str, object] = field(default_factory=dict)
    cooldown: timedelta = DEFAULT_ALERT_COOLDOWN
    recovery: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "alert_key", _required(self.alert_key, "alert_key"))
        object.__setattr__(self, "timestamp", _utc(self.timestamp))
        object.__setattr__(self, "severity", AlertSeverity(self.severity))
        object.__setattr__(self, "event", _required(self.event, "event").upper())
        object.__setattr__(self, "component", _required(self.component, "component").upper())
        object.__setattr__(self, "message", _required(self.message, "message"))
        if self.symbol is not None:
            object.__setattr__(self, "symbol", _required(self.symbol, "symbol").upper())
        if self.service_instance_id is not None:
            object.__setattr__(
                self,
                "service_instance_id",
                _required(self.service_instance_id, "service_instance_id"),
            )
        if self.collector_instance_id is not None:
            object.__setattr__(
                self,
                "collector_instance_id",
                _required(self.collector_instance_id, "collector_instance_id"),
            )
        if self.cooldown.total_seconds() < 0:
            raise ValueError("Alert cooldown cannot be negative.")
        object.__setattr__(self, "health_summary", dict(self.health_summary))
        object.__setattr__(self, "metadata", dict(self.metadata))

    def safe_payload(self) -> Mapping[str, object]:
        """Return the provider payload without credentials or webhook URLs."""

        return {
            "timestamp": self.timestamp.isoformat(),
            "severity": self.severity.value,
            "event": self.event,
            "component": self.component,
            "symbol": self.symbol,
            "message": sanitize_alert_value(self.message),
            "service_instance_id": self.service_instance_id,
            "collector_instance_id": self.collector_instance_id,
            "health_summary": sanitize_alert_value(self.health_summary),
            "metadata": sanitize_alert_value(self.metadata),
            "recovery": self.recovery,
        }


@dataclass(frozen=True)
class AlertProviderResult:
    provider: str
    attempted: bool
    delivered: bool
    error: str | None = None


class AlertProvider(Protocol):
    """Replaceable alert-delivery adapter."""

    @property
    def name(self) -> str: ...

    def send(self, event: AlertEvent) -> AlertProviderResult: ...


@dataclass(frozen=True)
class AlertState:
    alert_key: str
    first_seen: datetime
    last_seen: datetime
    last_sent: datetime | None
    occurrence_count: int
    cooldown: timedelta
    severity: AlertSeverity
    event: str
    status: AlertLifecycleStatus
    latest_payload: Mapping[str, object]


@dataclass(frozen=True)
class AlertDecision:
    state: AlertState
    should_send: bool
    reason: str


@dataclass(frozen=True)
class AlertDispatchResult:
    decision: AlertDecision
    provider_results: tuple[AlertProviderResult, ...] = ()

    @property
    def emitted(self) -> bool:
        return self.decision.should_send


class AlertLedger:
    """Additive durable deduplication state stored beside Phase 4C operations."""

    def __init__(self, database: str | Path | ArchiveOperationsStore) -> None:
        self.path = Path(database.path if isinstance(database, ArchiveOperationsStore) else database)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS phase4d_alert_state (
                   alert_key TEXT PRIMARY KEY,
                   first_seen TEXT NOT NULL,
                   last_seen TEXT NOT NULL,
                   last_sent TEXT,
                   occurrence_count INTEGER NOT NULL,
                   cooldown_seconds REAL NOT NULL,
                   severity TEXT NOT NULL,
                   event TEXT NOT NULL,
                   status TEXT NOT NULL,
                   latest_payload_json TEXT NOT NULL,
                   schema_version TEXT NOT NULL)"""
            )

    @staticmethod
    def _state(row: sqlite3.Row) -> AlertState:
        return AlertState(
            alert_key=str(row["alert_key"]),
            first_seen=datetime.fromisoformat(str(row["first_seen"])).astimezone(timezone.utc),
            last_seen=datetime.fromisoformat(str(row["last_seen"])).astimezone(timezone.utc),
            last_sent=(
                None
                if row["last_sent"] is None
                else datetime.fromisoformat(str(row["last_sent"])).astimezone(timezone.utc)
            ),
            occurrence_count=int(row["occurrence_count"]),
            cooldown=timedelta(seconds=float(row["cooldown_seconds"])),
            severity=AlertSeverity(str(row["severity"])),
            event=str(row["event"]),
            status=AlertLifecycleStatus(str(row["status"])),
            latest_payload=json.loads(str(row["latest_payload_json"])),
        )

    def get(self, alert_key: str) -> AlertState | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM phase4d_alert_state WHERE alert_key=?",
                (_required(alert_key, "alert_key"),),
            ).fetchone()
        return None if row is None else self._state(row)

    def all(self) -> tuple[AlertState, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM phase4d_alert_state ORDER BY last_seen DESC,alert_key"
            ).fetchall()
        return tuple(self._state(row) for row in rows)

    def record(self, event: AlertEvent) -> AlertDecision:
        safe_payload = json.dumps(
            event.safe_payload(), sort_keys=True, separators=(",", ":")
        )
        ranks = {
            AlertSeverity.INFO: 0,
            AlertSeverity.WARNING: 1,
            AlertSeverity.ERROR: 2,
            AlertSeverity.CRITICAL: 3,
        }
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM phase4d_alert_state WHERE alert_key=?",
                (event.alert_key,),
            ).fetchone()
            if row is None:
                first_seen = event.timestamp
                occurrence_count = 1
                should_send = True
                reason = "FIRST_OCCURRENCE"
                stored_severity = event.severity
                previous_status = None
            else:
                previous = self._state(row)
                if event.timestamp < previous.last_seen:
                    raise ValueError("Alert timestamp cannot precede the durable last_seen value.")
                first_seen = previous.first_seen
                occurrence_count = previous.occurrence_count + 1
                previous_status = previous.status
                escalation = (
                    not event.recovery
                    and previous.status is AlertLifecycleStatus.OPEN
                    and ranks[event.severity] > ranks[previous.severity]
                )
                recovery = (
                    event.recovery
                    and previous.status is not AlertLifecycleStatus.RECOVERED
                )
                reopened = (
                    not event.recovery
                    and previous.status is AlertLifecycleStatus.RECOVERED
                )
                cooldown_elapsed = (
                    previous.last_sent is None
                    or event.timestamp - previous.last_sent >= event.cooldown
                )
                if escalation:
                    should_send, reason = True, "ESCALATED"
                elif recovery:
                    should_send, reason = True, "RECOVERED"
                elif reopened:
                    should_send, reason = True, "REOPENED"
                elif cooldown_elapsed:
                    should_send, reason = True, "COOLDOWN_ELAPSED"
                else:
                    should_send, reason = False, "COOLDOWN_SUPPRESSED"

                if event.recovery or reopened:
                    stored_severity = event.severity
                else:
                    stored_severity = max(
                        (previous.severity, event.severity), key=ranks.__getitem__
                    )

            status = (
                AlertLifecycleStatus.RECOVERED
                if event.recovery
                else AlertLifecycleStatus.OPEN
            )
            previous_last_sent = None if row is None else row["last_sent"]
            last_sent = (
                event.timestamp.isoformat()
                if should_send
                else previous_last_sent
            )
            connection.execute(
                """INSERT INTO phase4d_alert_state (
                   alert_key,first_seen,last_seen,last_sent,occurrence_count,
                   cooldown_seconds,severity,event,status,latest_payload_json,
                   schema_version)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(alert_key) DO UPDATE SET
                   last_seen=excluded.last_seen,
                   last_sent=excluded.last_sent,
                   occurrence_count=excluded.occurrence_count,
                   cooldown_seconds=excluded.cooldown_seconds,
                   severity=excluded.severity,
                   event=excluded.event,
                   status=excluded.status,
                   latest_payload_json=excluded.latest_payload_json,
                   schema_version=excluded.schema_version""",
                (
                    event.alert_key,
                    first_seen.isoformat(),
                    event.timestamp.isoformat(),
                    last_sent,
                    occurrence_count,
                    event.cooldown.total_seconds(),
                    stored_severity.value,
                    event.event,
                    status.value,
                    safe_payload,
                    ALERT_STATE_SCHEMA_VERSION,
                ),
            )
            persisted = connection.execute(
                "SELECT * FROM phase4d_alert_state WHERE alert_key=?",
                (event.alert_key,),
            ).fetchone()
        assert persisted is not None
        return AlertDecision(self._state(persisted), should_send, reason)


class LocalLogAlertProvider:
    """Persist sanitized emitted alerts in the existing Phase 4C ledger."""

    name = "LOCAL_LOG"

    def __init__(
        self,
        operations: ArchiveOperationsStore,
        *,
        logger: logging.Logger | None = None,
    ) -> None:
        self.operations = operations
        self.logger = logger or logging.getLogger("alfred.derivatives.alerts")

    def send(self, event: AlertEvent) -> AlertProviderResult:
        payload = dict(event.safe_payload())
        message = str(payload["message"])
        digest = hashlib.sha256(
            "|".join(
                (
                    event.alert_key,
                    event.timestamp.isoformat(),
                    event.event,
                    event.severity.value,
                    str(event.recovery),
                )
            ).encode("utf-8")
        ).hexdigest()[:24]
        alert = LocalAlert(
            alert_id=f"phase4d-alert-{digest}",
            timestamp=event.timestamp,
            severity=event.severity,
            event=event.event,
            message=message,
            collector_id=event.collector_instance_id,
            symbol=event.symbol,
            stream=event.component,
            details={
                "alert_key": event.alert_key,
                "service_instance_id": event.service_instance_id,
                "component": event.component,
                "health_summary": payload["health_summary"],
                "metadata": payload["metadata"],
                "recovery": event.recovery,
            },
        )
        self.operations.emit_alert(alert)
        self.logger.log(
            getattr(logging, event.severity.value, logging.INFO),
            json.dumps(payload, sort_keys=True, separators=(",", ":")),
        )
        return AlertProviderResult(self.name, attempted=True, delivered=True)


WebhookTransport = Callable[[str, bytes, Mapping[str, str], float], None]


def _post_json(
    url: str,
    body: bytes,
    headers: Mapping[str, str],
    timeout_seconds: float,
) -> None:
    request = urllib.request.Request(
        url, data=body, headers=dict(headers), method="POST"
    )
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        if not 200 <= int(response.status) < 300:
            raise OSError("Webhook returned a non-success status.")


class GenericWebhookAlertProvider:
    """Optional unauthenticated generic webhook adapter.

    The configured URL remains in memory only and is never placed in a payload,
    error string, log record, or SQLite row.
    """

    name = "GENERIC_WEBHOOK"

    def __init__(
        self,
        url: str | None,
        *,
        timeout_seconds: float = 5.0,
        transport: WebhookTransport = _post_json,
    ) -> None:
        normalized = None if url is None or not url.strip() else url.strip()
        if normalized is not None:
            parsed = urlsplit(normalized)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("Generic webhook must use an HTTP(S) URL.")
            if parsed.username is not None or parsed.password is not None:
                raise ValueError("Generic webhook URL cannot contain embedded credentials.")
        if timeout_seconds <= 0:
            raise ValueError("Webhook timeout must be positive.")
        self._url = normalized
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    @classmethod
    def from_environment(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        timeout_seconds: float = 5.0,
        transport: WebhookTransport = _post_json,
    ) -> "GenericWebhookAlertProvider":
        values = os.environ if environ is None else environ
        return cls(
            values.get("ALFRED_ALERT_WEBHOOK_URL"),
            timeout_seconds=timeout_seconds,
            transport=transport,
        )

    @property
    def enabled(self) -> bool:
        return self._url is not None

    def send(self, event: AlertEvent) -> AlertProviderResult:
        if self._url is None:
            return AlertProviderResult(
                self.name, attempted=False, delivered=False
            )
        body = json.dumps(
            event.safe_payload(), sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        try:
            self._transport(
                self._url,
                body,
                {"Content-Type": "application/json", "User-Agent": "ALFRED-Trader"},
                self.timeout_seconds,
            )
        except Exception as exc:  # Delivery is intentionally best effort.
            return AlertProviderResult(
                self.name,
                attempted=True,
                delivered=False,
                error=f"{type(exc).__name__}: webhook delivery failed",
            )
        return AlertProviderResult(self.name, attempted=True, delivered=True)


class AlertDispatcher:
    """Apply durable cooldown policy, then isolate each provider delivery."""

    def __init__(
        self,
        operations: ArchiveOperationsStore,
        *,
        providers: Iterable[AlertProvider] = (),
        include_environment_webhook: bool = True,
        logger: logging.Logger | None = None,
    ) -> None:
        self.ledger = AlertLedger(operations)
        selected: list[AlertProvider] = [
            LocalLogAlertProvider(operations, logger=logger)
        ]
        selected.extend(providers)
        if include_environment_webhook:
            webhook = GenericWebhookAlertProvider.from_environment()
            if webhook.enabled:
                selected.append(webhook)
        unique: list[AlertProvider] = []
        names: set[str] = set()
        for provider in selected:
            if provider.name not in names:
                unique.append(provider)
                names.add(provider.name)
        self.providers = tuple(unique)

    def emit(self, event: AlertEvent) -> AlertDispatchResult:
        decision = self.ledger.record(event)
        if not decision.should_send:
            return AlertDispatchResult(decision)
        results: list[AlertProviderResult] = []
        for provider in self.providers:
            try:
                results.append(provider.send(event))
            except Exception as exc:  # One provider may not affect another.
                results.append(
                    AlertProviderResult(
                        provider.name,
                        attempted=True,
                        delivered=False,
                        error=f"{type(exc).__name__}: provider delivery failed",
                    )
                )
        return AlertDispatchResult(decision, tuple(results))


__all__ = [
    "ALERT_STATE_SCHEMA_VERSION",
    "DEFAULT_ALERT_COOLDOWN",
    "AlertDecision",
    "AlertDispatchResult",
    "AlertDispatcher",
    "AlertEvent",
    "AlertLedger",
    "AlertLifecycleStatus",
    "AlertProvider",
    "AlertProviderResult",
    "AlertSeverity",
    "AlertState",
    "GenericWebhookAlertProvider",
    "LocalLogAlertProvider",
    "sanitize_alert_value",
]
