from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.derivatives.alerts import (
    AlertDispatcher,
    AlertEvent,
    AlertLedger,
    AlertLifecycleStatus,
    AlertProviderResult,
    AlertSeverity,
    GenericWebhookAlertProvider,
)
from alfred_trader.derivatives.operations import (
    AlertSeverity as LegacyAlertSeverity,
    ArchiveOperationsStore,
)


UTC = timezone.utc
T0 = datetime(2026, 9, 26, 12, tzinfo=UTC)


def _event(**changes) -> AlertEvent:
    values = {
        "alert_key": "BTCUSDT:DEPTH:SOURCE_STALE",
        "timestamp": T0,
        "severity": AlertSeverity.WARNING,
        "event": "SOURCE_STALE",
        "component": "ORDERBOOK",
        "symbol": "BTCUSDT",
        "message": "Depth feed has exceeded its source-specific cadence.",
        "service_instance_id": "service-a",
        "collector_instance_id": "collector-a",
        "health_summary": {"state": "STALE"},
        "metadata": {"age_seconds": 3.5},
        "cooldown": timedelta(minutes=10),
    }
    values.update(changes)
    return AlertEvent(**values)


def test_alert_severity_is_compatible_with_existing_operations_contract() -> None:
    assert AlertSeverity is LegacyAlertSeverity
    assert {AlertSeverity.INFO, AlertSeverity.WARNING, AlertSeverity.CRITICAL}


def test_local_provider_persists_sanitized_alert_and_durable_state(tmp_path) -> None:
    operations = ArchiveOperationsStore(tmp_path / "operations.sqlite3")
    dispatcher = AlertDispatcher(
        operations, include_environment_webhook=False
    )
    secret = "gh" + "p_" + "A" * 32
    event = _event(
        message=f"Failed callback https://example.invalid/hooks/{secret}",
        metadata={"api_key": secret, "diagnostic": f"Bearer {secret}"},
    )

    result = dispatcher.emit(event)

    assert result.emitted
    assert result.decision.reason == "FIRST_OCCURRENCE"
    assert result.provider_results == (
        AlertProviderResult("LOCAL_LOG", True, True),
    )
    persisted = operations.alerts()
    assert len(persisted) == 1
    encoded = json.dumps(
        {"message": persisted[0].message, "details": persisted[0].details}
    )
    assert secret not in encoded
    assert "<redacted" in encoded
    state = AlertLedger(operations).get(event.alert_key)
    assert state is not None
    assert state.first_seen == T0
    assert state.last_seen == T0
    assert state.last_sent == T0
    assert state.occurrence_count == 1
    assert state.cooldown == timedelta(minutes=10)
    assert state.status is AlertLifecycleStatus.OPEN


def test_duplicate_alert_is_suppressed_during_cooldown_and_survives_reopen(
    tmp_path,
) -> None:
    operations = ArchiveOperationsStore(tmp_path / "operations.sqlite3")
    first_dispatcher = AlertDispatcher(
        operations, include_environment_webhook=False
    )
    assert first_dispatcher.emit(_event()).emitted
    duplicate = first_dispatcher.emit(
        _event(timestamp=T0 + timedelta(minutes=1))
    )

    assert not duplicate.emitted
    assert duplicate.decision.reason == "COOLDOWN_SUPPRESSED"
    assert duplicate.decision.state.occurrence_count == 2
    assert duplicate.decision.state.last_sent == T0
    assert len(operations.alerts()) == 1

    # A new process reads the same durable alert-key state.
    restarted_dispatcher = AlertDispatcher(
        ArchiveOperationsStore(operations.path),
        include_environment_webhook=False,
    )
    after_cooldown = restarted_dispatcher.emit(
        _event(timestamp=T0 + timedelta(minutes=11))
    )
    assert after_cooldown.emitted
    assert after_cooldown.decision.reason == "COOLDOWN_ELAPSED"
    assert after_cooldown.decision.state.occurrence_count == 3
    assert len(operations.alerts()) == 2


def test_severity_escalation_bypasses_cooldown_without_repeated_storm(tmp_path) -> None:
    operations = ArchiveOperationsStore(tmp_path / "operations.sqlite3")
    dispatcher = AlertDispatcher(operations, include_environment_webhook=False)
    dispatcher.emit(_event())

    critical = dispatcher.emit(
        _event(
            timestamp=T0 + timedelta(seconds=1),
            severity=AlertSeverity.CRITICAL,
            message="Depth recovery failed repeatedly.",
        )
    )
    lower_repeat = dispatcher.emit(
        _event(
            timestamp=T0 + timedelta(seconds=2),
            severity=AlertSeverity.ERROR,
        )
    )

    assert critical.emitted
    assert critical.decision.reason == "ESCALATED"
    assert critical.decision.state.severity is AlertSeverity.CRITICAL
    assert not lower_repeat.emitted
    assert lower_repeat.decision.state.severity is AlertSeverity.CRITICAL
    assert len(operations.alerts()) == 2


def test_recovery_alert_is_emitted_once_and_new_failure_reopens_incident(tmp_path) -> None:
    operations = ArchiveOperationsStore(tmp_path / "operations.sqlite3")
    dispatcher = AlertDispatcher(operations, include_environment_webhook=False)
    dispatcher.emit(_event())
    recovered_event = _event(
        timestamp=T0 + timedelta(seconds=1),
        severity=AlertSeverity.INFO,
        event="SOURCE_RECOVERED",
        message="Depth feed recovered.",
        recovery=True,
    )

    recovered = dispatcher.emit(recovered_event)
    repeated_recovery = dispatcher.emit(
        replace(recovered_event, timestamp=T0 + timedelta(seconds=2))
    )
    reopened = dispatcher.emit(
        _event(timestamp=T0 + timedelta(seconds=3))
    )

    assert recovered.emitted and recovered.decision.reason == "RECOVERED"
    assert recovered.decision.state.status is AlertLifecycleStatus.RECOVERED
    assert not repeated_recovery.emitted
    assert reopened.emitted and reopened.decision.reason == "REOPENED"
    assert reopened.decision.state.status is AlertLifecycleStatus.OPEN
    assert len(operations.alerts()) == 3


def test_optional_webhook_is_inert_when_environment_is_not_configured() -> None:
    calls = []
    provider = GenericWebhookAlertProvider.from_environment(
        {}, transport=lambda *args: calls.append(args)
    )

    result = provider.send(_event())

    assert not provider.enabled
    assert result == AlertProviderResult(
        "GENERIC_WEBHOOK", attempted=False, delivered=False
    )
    assert calls == []


def test_webhook_receives_only_sanitized_generic_payload() -> None:
    captured = {}
    secret = "github" + "_pat_" + "B" * 24

    def transport(url, body, headers, timeout):
        captured.update(
            url=url,
            payload=json.loads(body),
            headers=dict(headers),
            timeout=timeout,
        )

    provider = GenericWebhookAlertProvider(
        "https://alerts.example.invalid/receive/private-value",
        transport=transport,
    )
    result = provider.send(
        _event(
            message=f"Authorization: Bearer {secret}",
            metadata={"webhook_url": "https://secret.invalid/value", "note": secret},
        )
    )

    assert result.delivered
    assert captured["url"].startswith("https://alerts.example.invalid/")
    encoded = json.dumps(captured["payload"])
    assert secret not in encoded
    assert "secret.invalid" not in encoded
    assert captured["payload"]["component"] == "ORDERBOOK"
    assert captured["payload"]["symbol"] == "BTCUSDT"
    assert captured["headers"]["Content-Type"] == "application/json"


def test_webhook_failure_is_isolated_and_does_not_expose_url_or_exception(
    tmp_path,
) -> None:
    secret_url = "https://alerts.example.invalid/receive/super-secret"

    def fail(*_args):
        raise RuntimeError("delivery failed with super-secret")

    webhook = GenericWebhookAlertProvider(secret_url, transport=fail)
    operations = ArchiveOperationsStore(tmp_path / "operations.sqlite3")
    dispatcher = AlertDispatcher(
        operations,
        providers=(webhook,),
        include_environment_webhook=False,
    )

    result = dispatcher.emit(_event())

    assert result.emitted
    assert result.provider_results[0].delivered  # Local persistence succeeded.
    webhook_result = result.provider_results[1]
    assert webhook_result.attempted and not webhook_result.delivered
    assert webhook_result.error == "RuntimeError: webhook delivery failed"
    assert "super-secret" not in json.dumps(result, default=str)
    assert len(operations.alerts()) == 1


def test_invalid_webhook_and_naive_alert_timestamps_are_rejected() -> None:
    with pytest.raises(ValueError, match=r"HTTP\(S\)"):
        GenericWebhookAlertProvider("file:///tmp/hook")
    with pytest.raises(ValueError, match="embedded credentials"):
        GenericWebhookAlertProvider(
            "https://" + "user:password@" + "example.invalid/hook"
        )
    with pytest.raises(ValueError, match="timezone"):
        _event(timestamp=datetime(2026, 9, 26, 12))


def test_out_of_order_occurrence_cannot_corrupt_durable_dedup_state(tmp_path) -> None:
    operations = ArchiveOperationsStore(tmp_path / "operations.sqlite3")
    dispatcher = AlertDispatcher(operations, include_environment_webhook=False)
    dispatcher.emit(_event(timestamp=T0 + timedelta(minutes=2)))

    with pytest.raises(ValueError, match="cannot precede"):
        dispatcher.emit(_event(timestamp=T0 + timedelta(minutes=1)))

    state = dispatcher.ledger.get("BTCUSDT:DEPTH:SOURCE_STALE")
    assert state is not None
    assert state.last_seen == T0 + timedelta(minutes=2)
    assert state.occurrence_count == 1
