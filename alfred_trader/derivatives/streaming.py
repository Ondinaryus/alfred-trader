"""Bounded public WebSocket collection lifecycle with explicit coverage gaps."""

from __future__ import annotations

import json
import math
import socket
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Callable, Protocol


BINANCE_PUBLIC_FUTURES_WS = "wss://fstream.binance.com/market/ws"
BINANCE_DEPTH_FUTURES_WS = "wss://fstream.binance.com/public/ws"


class PublicStreamKind(str, Enum):
    AGG_TRADE = "aggTrade"
    FORCE_ORDER = "forceOrder"
    DIFF_DEPTH = "depth"


class StreamLifecycleState(str, Enum):
    STOPPED = "STOPPED"
    CONNECTING = "CONNECTING"
    RUNNING = "RUNNING"
    BACKING_OFF = "BACKING_OFF"
    SHUTDOWN = "SHUTDOWN"


class StreamConnection(Protocol):
    def recv(self, timeout: float | None = None) -> str | bytes: ...

    def close(self) -> None: ...


def public_stream_url(
    symbol: str,
    kind: PublicStreamKind,
    *,
    depth_speed_ms: int = 100,
) -> str:
    """Return an unauthenticated market-data URL only."""

    normalized = str(symbol).strip().lower()
    if not normalized or not normalized.isalnum():
        raise ValueError("symbol must be an alphanumeric market symbol.")
    if kind is PublicStreamKind.AGG_TRADE:
        stream = f"{normalized}@aggTrade"
    elif kind is PublicStreamKind.FORCE_ORDER:
        stream = f"{normalized}@forceOrder"
    else:
        if depth_speed_ms not in {100, 500}:
            raise ValueError("Binance diff-depth speed must be 100 or 500 ms.")
        stream = f"{normalized}@depth@{depth_speed_ms}ms"
    base = (
        BINANCE_DEPTH_FUTURES_WS
        if kind is PublicStreamKind.DIFF_DEPTH
        else BINANCE_PUBLIC_FUTURES_WS
    )
    return f"{base}/{stream}"


@dataclass(frozen=True)
class ReconnectPolicy:
    initial_backoff_seconds: float = 0.5
    maximum_backoff_seconds: float = 30.0
    multiplier: float = 2.0
    max_reconnects: int = 5

    def __post_init__(self) -> None:
        if (
            not math.isfinite(self.initial_backoff_seconds)
            or self.initial_backoff_seconds < 0
            or not math.isfinite(self.maximum_backoff_seconds)
            or self.maximum_backoff_seconds < self.initial_backoff_seconds
            or not math.isfinite(self.multiplier)
            or self.multiplier < 1
            or self.max_reconnects < 0
        ):
            raise ValueError("Reconnect policy values are invalid.")

    def delay(self, reconnect_number: int) -> float:
        if reconnect_number < 1:
            raise ValueError("reconnect_number starts at one.")
        return min(
            self.maximum_backoff_seconds,
            self.initial_backoff_seconds * self.multiplier ** (reconnect_number - 1),
        )


@dataclass(frozen=True)
class StreamCoverageGap:
    symbol: str
    stream_kind: PublicStreamKind
    started_at: datetime
    ended_at: datetime
    reason: str
    recovered: bool = False

    def __post_init__(self) -> None:
        if self.started_at.tzinfo is None or self.ended_at.tzinfo is None:
            raise ValueError("Coverage-gap timestamps must be timezone-aware.")
        if self.ended_at < self.started_at:
            raise ValueError("Coverage gap cannot end before it starts.")


@dataclass(frozen=True)
class StreamRunResult:
    event_count: int
    reconnect_count: int
    gaps: tuple[StreamCoverageGap, ...]
    started_at: datetime
    ended_at: datetime
    stopped_by_request: bool


class BoundedPublicStreamCollector:
    """Collect a public stream with bounded retries and deterministic shutdown.

    The caller must supply ``max_events`` and/or ``max_runtime_seconds``.  This
    prevents accidental unbounded loops when the collector is invoked by a UI
    or test.  A separate CLI may deliberately restart bounded runs.
    """

    def __init__(
        self,
        *,
        symbol: str,
        stream_kind: PublicStreamKind,
        connection_factory: Callable[[str], StreamConnection],
        reconnect_policy: ReconnectPolicy | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        receive_timeout_seconds: float = 5.0,
    ) -> None:
        if receive_timeout_seconds <= 0 or not math.isfinite(receive_timeout_seconds):
            raise ValueError("receive_timeout_seconds must be finite and positive.")
        self.symbol = str(symbol).strip().upper()
        self.stream_kind = stream_kind
        self.url = public_stream_url(self.symbol, stream_kind)
        self._connection_factory = connection_factory
        self.policy = reconnect_policy or ReconnectPolicy()
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self.receive_timeout_seconds = receive_timeout_seconds
        self.state = StreamLifecycleState.STOPPED
        self._stop_event = threading.Event()
        self._connection: StreamConnection | None = None

    def start(
        self,
        on_event: Callable[[dict[str, object], datetime], None],
        *,
        max_events: int | None = None,
        max_runtime_seconds: float | None = None,
        on_gap: Callable[[StreamCoverageGap], None] | None = None,
    ) -> StreamRunResult:
        if max_events is None and max_runtime_seconds is None:
            raise ValueError("A bounded collector requires max_events or max_runtime_seconds.")
        if max_events is not None and max_events <= 0:
            raise ValueError("max_events must be positive.")
        if max_runtime_seconds is not None and (
            max_runtime_seconds <= 0 or not math.isfinite(max_runtime_seconds)
        ):
            raise ValueError("max_runtime_seconds must be finite and positive.")
        if self.state not in {StreamLifecycleState.STOPPED, StreamLifecycleState.SHUTDOWN}:
            raise RuntimeError("Collector is already running.")

        self._stop_event.clear()
        started_at = self._utc_now()
        start_tick = self._monotonic()
        reconnects = 0
        count = 0
        gaps: list[StreamCoverageGap] = []
        stopped_by_request = False
        gap_started: datetime | None = None
        gap_reason = ""
        try:
            while not self._stop_event.is_set():
                if max_events is not None and count >= max_events:
                    break
                if (
                    max_runtime_seconds is not None
                    and self._monotonic() - start_tick >= max_runtime_seconds
                ):
                    break
                self.state = StreamLifecycleState.CONNECTING
                try:
                    self._connection = self._connection_factory(self.url)
                    connected_at = self._utc_now()
                    if gap_started is not None:
                        gap = StreamCoverageGap(
                            symbol=self.symbol,
                            stream_kind=self.stream_kind,
                            started_at=gap_started,
                            ended_at=connected_at,
                            reason=gap_reason,
                            # Connectivity resumed.  The outage itself is
                            # recovered, although source-limited events missed
                            # during it are still handled separately by the
                            # persistent Phase 4C DataGap registry.
                            recovered=True,
                        )
                        gaps.append(gap)
                        if on_gap is not None:
                            on_gap(gap)
                        gap_started = None
                    self.state = StreamLifecycleState.RUNNING
                    while not self._stop_event.is_set():
                        if max_events is not None and count >= max_events:
                            break
                        if (
                            max_runtime_seconds is not None
                            and self._monotonic() - start_tick >= max_runtime_seconds
                        ):
                            break
                        try:
                            raw = self._connection.recv(timeout=self.receive_timeout_seconds)
                        except TimeoutError:
                            # An event-driven public stream can be legitimately
                            # silent (especially forceOrder). A receive timeout
                            # leaves the socket usable and is connected runtime,
                            # not evidence of a disconnect or missing event.
                            if (
                                max_runtime_seconds is not None
                                and self._monotonic() - start_tick
                                >= max_runtime_seconds
                            ):
                                break
                            continue
                        received_at = self._utc_now()
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8")
                        payload = json.loads(raw)
                        if not isinstance(payload, dict):
                            raise ValueError("Public stream event must be a JSON object.")
                        on_event(payload, received_at)
                        count += 1
                    if self._stop_event.is_set():
                        stopped_by_request = True
                    break
                except (KeyboardInterrupt, SystemExit):
                    self._stop_event.set()
                    stopped_by_request = True
                    break
                except Exception as exc:
                    if gap_started is None:
                        gap_started = self._utc_now()
                        gap_reason = f"{type(exc).__name__}: {exc}"
                    if reconnects >= self.policy.max_reconnects:
                        break
                    reconnects += 1
                    self.state = StreamLifecycleState.BACKING_OFF
                    self._sleep(self.policy.delay(reconnects))
                finally:
                    self._close_connection()
        finally:
            ended_at = self._utc_now()
            if gap_started is not None:
                gap = StreamCoverageGap(
                    symbol=self.symbol,
                    stream_kind=self.stream_kind,
                    started_at=gap_started,
                    ended_at=ended_at,
                    reason=gap_reason,
                    recovered=False,
                )
                gaps.append(gap)
                if on_gap is not None:
                    on_gap(gap)
            self._close_connection()
            self.state = StreamLifecycleState.SHUTDOWN
        return StreamRunResult(
            event_count=count,
            reconnect_count=reconnects,
            gaps=tuple(gaps),
            started_at=started_at,
            ended_at=ended_at,
            stopped_by_request=stopped_by_request,
        )

    def stop(self) -> None:
        # Cooperative stop only.  Closing a TLS WebSocket from a different
        # thread while recv() and library background workers are still using
        # it can race with OS file-descriptor reuse.  The bounded recv timeout
        # wakes the collector promptly; its owning start() thread then closes
        # the connection from its own finally block.
        self._stop_event.set()

    shutdown = stop

    def _close_connection(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:
                # The coverage gap already records stream failure; shutdown
                # remains best-effort and must not leak the active reference.
                pass

    def _utc_now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Stream clock must return a timezone-aware datetime.")
        value = value.astimezone(timezone.utc)
        return value.replace(microsecond=(value.microsecond // 1_000) * 1_000)



class _FDQuiescingWebSocketConnection:
    """Prevent a closed WebSocket FD from being reused while TLS still writes.

    websockets.sync owns a background recv_events thread.  A bounded ALFRED
    session must not release the OS descriptor while that thread can still
    execute SSL/TLS send_data().  Shutdown interrupts network I/O without
    releasing the descriptor; only after the receiver has terminated may the
    descriptor be closed and become eligible for OS reuse.
    """

    def __init__(
        self,
        connection,
        *,
        close_timeout_seconds: float = 10.0,
    ) -> None:
        self._connection = connection
        self._close_timeout_seconds = close_timeout_seconds

    def recv(self, timeout: float | None = None) -> str | bytes:
        return self._connection.recv(timeout=timeout)

    def close(self) -> None:
        connection = self._connection
        sock = connection.socket
        recv_thread = connection.recv_events_thread

        # shutdown() interrupts recv()/TLS I/O but, unlike close(), keeps the
        # descriptor allocated.  Therefore a late TLS syscall cannot target a
        # newly opened SQLite/Parquet file with the same integer descriptor.
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

        # recv_events can also pause when the assembler queue is full. Closing
        # the assembler releases that path before waiting for the worker.
        try:
            with connection.protocol_mutex:
                connection.recv_messages.close()
        except Exception:
            # Receiver shutdown remains authoritative.  Never close the OS
            # descriptor early merely because assembler cleanup was redundant.
            pass

        if recv_thread is not threading.current_thread():
            recv_thread.join(self._close_timeout_seconds)

            if recv_thread.is_alive():
                # Safety beats descriptor cleanup: a shutdown socket whose FD
                # remains allocated cannot corrupt an unrelated file.  The
                # receiver retains responsibility for its normal final close.
                raise TimeoutError(
                    "WebSocket recv_events thread did not quiesce before "
                    "the FD-safe close deadline."
                )

        # recv_events normally closes the socket in its finally block. This
        # second close is intentionally idempotent and occurs only after join.
        try:
            sock.close()
        except OSError:
            pass



def default_websocket_connection_factory(url: str) -> StreamConnection:
    """Open a public Binance market stream; no headers, keys, or auth exist."""

    if not url.startswith(
        (f"{BINANCE_PUBLIC_FUTURES_WS}/", f"{BINANCE_DEPTH_FUTURES_WS}/")
    ):
        raise ValueError("Only the public Binance futures market-stream host is allowed.")
    from websockets.sync.client import connect

    connection = connect(
        url,
        open_timeout=10,
        close_timeout=5,
        # ALFRED owns bounded lifecycle and reconnect policy.
        ping_interval=None,
    )
    return _FDQuiescingWebSocketConnection(
        connection,
        close_timeout_seconds=10,
    )


__all__ = [
    "BINANCE_DEPTH_FUTURES_WS",
    "BINANCE_PUBLIC_FUTURES_WS",
    "BoundedPublicStreamCollector",
    "PublicStreamKind",
    "ReconnectPolicy",
    "StreamCoverageGap",
    "StreamLifecycleState",
    "StreamRunResult",
    "default_websocket_connection_factory",
    "public_stream_url",
]
