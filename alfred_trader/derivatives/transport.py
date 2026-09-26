"""Central public Binance REST transport with bounded rate/retry behavior.

Only unauthenticated GET requests are supported.  The transport cannot attach
API keys or call account/order endpoints.
"""

from __future__ import annotations

import json
import math
import socket
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from json import JSONDecodeError
from time import monotonic as _monotonic, sleep as _sleep
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .validation import DerivativesNetworkError, DerivativesValidationError


@dataclass(frozen=True)
class RateLimitPolicy:
    max_weight: int = 1_000
    window_seconds: float = 300.0

    def __post_init__(self) -> None:
        if self.max_weight <= 0:
            raise ValueError("max_weight must be positive.")
        if self.window_seconds <= 0 or not math.isfinite(self.window_seconds):
            raise ValueError("window_seconds must be finite and positive.")


class SlidingWindowRateLimiter:
    """Small injected-clock limiter suitable for REST jobs and deterministic tests."""

    def __init__(
        self,
        policy: RateLimitPolicy | None = None,
        *,
        clock: Callable[[], float] = _monotonic,
        sleep: Callable[[float], None] = _sleep,
    ) -> None:
        self.policy = policy or RateLimitPolicy()
        self._clock = clock
        self._sleep = sleep
        self._events: deque[tuple[float, int]] = deque()
        self._weight = 0

    def acquire(self, weight: int = 1) -> None:
        if weight <= 0 or weight > self.policy.max_weight:
            raise ValueError("Request weight must be within the configured window budget.")
        now = self._clock()
        self._expire(now)
        while self._weight + weight > self.policy.max_weight:
            oldest_time, _ = self._events[0]
            delay = max(0.0, oldest_time + self.policy.window_seconds - now)
            self._sleep(delay)
            now = self._clock()
            self._expire(now)
        self._events.append((now, weight))
        self._weight += weight

    def _expire(self, now: float) -> None:
        boundary = now - self.policy.window_seconds
        while self._events and self._events[0][0] <= boundary:
            _, weight = self._events.popleft()
            self._weight -= weight


class BinancePublicRestTransport:
    """Bounded unauthenticated JSON GET adapter for public USD-M data."""

    def __init__(
        self,
        *,
        base_url: str = "https://fapi.binance.com",
        timeout_seconds: float = 10.0,
        max_retries: int = 4,
        backoff_seconds: float = 0.5,
        max_retry_delay_seconds: float = 60.0,
        opener: Callable[..., Any] = urlopen,
        sleep: Callable[[float], None] = _sleep,
        limiter: SlidingWindowRateLimiter | None = None,
    ) -> None:
        if timeout_seconds <= 0 or not math.isfinite(timeout_seconds):
            raise ValueError("timeout_seconds must be finite and positive.")
        if max_retries < 0:
            raise ValueError("max_retries cannot be negative.")
        if backoff_seconds < 0 or not math.isfinite(backoff_seconds):
            raise ValueError("backoff_seconds must be finite and non-negative.")
        if max_retry_delay_seconds < 0 or not math.isfinite(max_retry_delay_seconds):
            raise ValueError("max_retry_delay_seconds must be finite and non-negative.")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.max_retry_delay_seconds = max_retry_delay_seconds
        self._opener = opener
        self._sleep = sleep
        self._limiter = limiter or SlidingWindowRateLimiter(sleep=sleep)

    def get_json(
        self, path: str, params: Mapping[str, object], *, weight: int = 1
    ) -> Any:
        if not path.startswith(("/fapi/", "/futures/data/")):
            raise ValueError("Only Binance public USD-M market-data paths are allowed.")
        # Reject authenticated account/trading endpoints by endpoint name, not
        # by a substring scan: the genuinely public research route
        # ``globalLongShortAccountRatio`` contains the word ``account``.
        endpoint = path.rsplit("/", 1)[-1].lower()
        forbidden = {
            "order",
            "batchorders",
            "allorders",
            "openorder",
            "openorders",
            "account",
            "balance",
            "positionrisk",
            "income",
            "listenkey",
        }
        if endpoint in forbidden:
            raise ValueError("Authenticated account or trading paths are not allowed.")
        query = urlencode(params)
        url = f"{self.base_url}{path}" + (f"?{query}" if query else "")
        request = Request(
            url,
            method="GET",
            headers={"User-Agent": "ALFRED-Trader-Derivatives-Research/4B"},
        )
        for attempt in range(self.max_retries + 1):
            self._limiter.acquire(weight)
            try:
                response = self._opener(request, timeout=self.timeout_seconds)
                try:
                    raw = response.read()
                finally:
                    close = getattr(response, "close", None)
                    if callable(close):
                        close()
                try:
                    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                    return json.loads(text)
                except (JSONDecodeError, UnicodeDecodeError) as exc:
                    raise DerivativesValidationError(
                        "Binance returned an unreadable public-data response."
                    ) from exc
            except HTTPError as exc:
                retryable = exc.code in {418, 429} or 500 <= exc.code <= 599
                if not retryable or attempt >= self.max_retries:
                    raise DerivativesNetworkError(
                        f"Binance public-data request failed with HTTP {exc.code}: "
                        f"{self._http_error_detail(exc)}"
                    ) from exc
                self._sleep(self._retry_delay(attempt, exc.headers))
            except (URLError, TimeoutError, socket.timeout) as exc:
                if attempt >= self.max_retries:
                    raise DerivativesNetworkError(
                        "Could not reach Binance public derivatives data after "
                        f"{attempt + 1} attempts."
                    ) from exc
                self._sleep(self._retry_delay(attempt, None))
        raise DerivativesNetworkError("Binance public request exhausted its retry budget.")

    def _retry_delay(self, attempt: int, headers: Mapping[str, str] | None) -> float:
        retry_after = self._parse_retry_after(headers)
        delay = retry_after if retry_after is not None else self.backoff_seconds * (2**attempt)
        return min(max(delay, 0.0), self.max_retry_delay_seconds)

    @staticmethod
    def _parse_retry_after(headers: Mapping[str, str] | None) -> float | None:
        if headers is None or headers.get("Retry-After") is None:
            return None
        value = headers["Retry-After"]
        try:
            return max(float(value), 0.0)
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max((retry_at - datetime.now(timezone.utc)).total_seconds(), 0.0)
            except (TypeError, ValueError, OverflowError):
                return None

    @staticmethod
    def _http_error_detail(exc: HTTPError) -> str:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            message = payload.get("msg") if isinstance(payload, dict) else None
        except (JSONDecodeError, UnicodeDecodeError, OSError):
            message = None
        return str(message or exc.reason or "unknown Binance error")


__all__ = [
    "BinancePublicRestTransport",
    "RateLimitPolicy",
    "SlidingWindowRateLimiter",
]
