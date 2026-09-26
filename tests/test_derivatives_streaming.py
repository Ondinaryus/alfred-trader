from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.derivatives.streaming import (
    BINANCE_DEPTH_FUTURES_WS,
    BINANCE_PUBLIC_FUTURES_WS,
    BoundedPublicStreamCollector,
    PublicStreamKind,
    ReconnectPolicy,
    StreamLifecycleState,
    default_websocket_connection_factory,
    public_stream_url,
)


UTC = timezone.utc


class FakeConnection:
    def __init__(self, payloads):
        self.payloads = iter(payloads)
        self.closed = False

    def recv(self, timeout=None):
        return next(self.payloads)

    def close(self):
        self.closed = True


class IdleConnection:
    def __init__(self):
        self.closed = False

    def recv(self, timeout=None):
        raise TimeoutError("no event before receive deadline")

    def close(self):
        self.closed = True


def test_public_stream_urls_expose_market_data_only():
    assert public_stream_url("BTCUSDT", PublicStreamKind.AGG_TRADE) == (
        f"{BINANCE_PUBLIC_FUTURES_WS}/btcusdt@aggTrade"
    )
    assert public_stream_url("BTCUSDT", PublicStreamKind.FORCE_ORDER).endswith(
        "/btcusdt@forceOrder"
    )
    assert public_stream_url("BTCUSDT", PublicStreamKind.DIFF_DEPTH) == (
        f"{BINANCE_DEPTH_FUTURES_WS}/btcusdt@depth@100ms"
    )
    for forbidden in ("apiKey", "signature", "listenKey", "/order"):
        assert forbidden not in public_stream_url("BTCUSDT", PublicStreamKind.AGG_TRADE)


def test_default_factory_rejects_non_public_or_authenticated_host_before_connect():
    with pytest.raises(ValueError, match="Only the public"):
        default_websocket_connection_factory("wss://example.com/private/order")


def test_collector_requires_a_bounded_run():
    collector = BoundedPublicStreamCollector(
        symbol="BTCUSDT",
        stream_kind=PublicStreamKind.AGG_TRADE,
        connection_factory=lambda _: FakeConnection([]),
    )
    with pytest.raises(ValueError, match="bounded"):
        collector.start(lambda *_: None)


def test_stream_collector_reconnects_records_gap_and_closes_connections():
    base = datetime(2026, 9, 20, tzinfo=UTC)
    ticks = iter(base + timedelta(seconds=i) for i in range(20))
    created: list[FakeConnection] = []
    attempts = 0

    def factory(_):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("test disconnect")
        connection = FakeConnection(['{"e":"aggTrade","a":1}'])
        created.append(connection)
        return connection

    sleeps: list[float] = []
    seen: list[dict[str, object]] = []
    collector = BoundedPublicStreamCollector(
        symbol="BTCUSDT",
        stream_kind=PublicStreamKind.AGG_TRADE,
        connection_factory=factory,
        reconnect_policy=ReconnectPolicy(
            initial_backoff_seconds=0.25,
            maximum_backoff_seconds=1,
            max_reconnects=2,
        ),
        clock=lambda: next(ticks),
        sleep=sleeps.append,
    )
    result = collector.start(lambda payload, _: seen.append(payload), max_events=1)

    assert result.event_count == 1
    assert result.reconnect_count == 1
    assert len(result.gaps) == 1
    assert "test disconnect" in result.gaps[0].reason
    assert sleeps == [0.25]
    assert created[0].closed
    assert collector.state is StreamLifecycleState.SHUTDOWN
    assert seen == [{"e": "aggTrade", "a": 1}]


def test_stream_stop_is_graceful_and_idempotent():
    connection = FakeConnection(['{"e":"forceOrder"}'])
    collector = BoundedPublicStreamCollector(
        symbol="ETHUSDT",
        stream_kind=PublicStreamKind.FORCE_ORDER,
        connection_factory=lambda _: connection,
    )

    def on_event(*_):
        collector.stop()

    result = collector.start(on_event, max_events=2)
    collector.shutdown()
    assert result.event_count == 1
    assert result.stopped_by_request
    assert connection.closed
    assert collector.state is StreamLifecycleState.SHUTDOWN


def test_idle_event_stream_timeout_is_connected_runtime_not_a_gap():
    connection = IdleConnection()
    ticks = iter((0.0, 0.0, 0.0, 6.0))
    collector = BoundedPublicStreamCollector(
        symbol="BTCUSDT",
        stream_kind=PublicStreamKind.FORCE_ORDER,
        connection_factory=lambda _: connection,
        monotonic=lambda: next(ticks),
    )
    result = collector.start(lambda *_: None, max_runtime_seconds=5.0)
    assert result.event_count == 0
    assert result.reconnect_count == 0
    assert result.gaps == ()
    assert connection.closed
