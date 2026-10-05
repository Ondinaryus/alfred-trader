import socket
import threading

from alfred_trader.derivatives.streaming import (
    BoundedPublicStreamCollector,
    PublicStreamKind,
    _FDQuiescingWebSocketConnection,
    default_websocket_connection_factory,
    public_stream_url,
)


class DummyConnection:
    def __init__(self):
        self.close_calls = 0

    def recv(self, timeout=None):
        raise TimeoutError

    def close(self):
        self.close_calls += 1


def test_stop_is_cooperative_and_does_not_cross_thread_close():
    connection = DummyConnection()

    collector = BoundedPublicStreamCollector(
        symbol="BTCUSDT",
        stream_kind=PublicStreamKind.AGG_TRADE,
        connection_factory=lambda url: connection,
    )

    collector._connection = connection
    collector.stop()

    assert collector._stop_event.is_set()
    assert collector._connection is connection
    assert connection.close_calls == 0


class FakeSocket:
    def __init__(self, actions):
        self.actions = actions

    def shutdown(self, how):
        assert how == socket.SHUT_RDWR
        self.actions.append("shutdown")

    def close(self):
        self.actions.append("close")


class FakeRecvMessages:
    def __init__(self, actions):
        self.actions = actions

    def close(self):
        self.actions.append("assembler_close")


class FakeRecvThread:
    def __init__(self, actions):
        self.actions = actions
        self._alive = True

    def join(self, timeout=None):
        self.actions.append(("join", timeout))
        self._alive = False

    def is_alive(self):
        return self._alive


class FakeInternalConnection:
    def __init__(self):
        self.actions = []
        self.socket = FakeSocket(self.actions)
        self.recv_events_thread = FakeRecvThread(self.actions)
        self.recv_messages = FakeRecvMessages(self.actions)
        self.protocol_mutex = threading.Lock()

    def recv(self, timeout=None):
        return "payload"


def test_fd_safe_close_quiesces_receiver_before_descriptor_close():
    inner = FakeInternalConnection()

    connection = _FDQuiescingWebSocketConnection(
        inner,
        close_timeout_seconds=10,
    )

    connection.close()

    assert inner.actions == [
        "shutdown",
        "assembler_close",
        ("join", 10),
        "close",
    ]


def test_default_factory_disables_keepalive_and_wraps_connection(monkeypatch):
    captured = {}
    marker = FakeInternalConnection()

    def fake_connect(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return marker

    monkeypatch.setattr(
        "websockets.sync.client.connect",
        fake_connect,
    )

    url = public_stream_url(
        "BTCUSDT",
        PublicStreamKind.AGG_TRADE,
    )

    result = default_websocket_connection_factory(url)

    assert isinstance(result, _FDQuiescingWebSocketConnection)
    assert result._connection is marker
    assert captured["url"] == url
    assert captured["kwargs"]["ping_interval"] is None
    assert captured["kwargs"]["open_timeout"] == 10
    assert captured["kwargs"]["close_timeout"] == 5
