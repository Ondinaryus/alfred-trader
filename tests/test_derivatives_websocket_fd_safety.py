from alfred_trader.derivatives.streaming import (
    BoundedPublicStreamCollector,
    PublicStreamKind,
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


def test_stop_is_cooperative_and_does_not_close_connection_from_caller_thread():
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


def test_default_factory_disables_websockets_keepalive(monkeypatch):
    captured = {}
    marker = object()

    def fake_connect(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return marker

    monkeypatch.setattr("websockets.sync.client.connect", fake_connect)

    url = public_stream_url("BTCUSDT", PublicStreamKind.AGG_TRADE)
    result = default_websocket_connection_factory(url)

    assert result is marker
    assert captured["url"] == url
    assert captured["kwargs"]["ping_interval"] is None
    assert captured["kwargs"]["open_timeout"] == 10
    assert captured["kwargs"]["close_timeout"] == 5
