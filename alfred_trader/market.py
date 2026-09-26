from __future__ import annotations

import json
import math
import socket
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from json import JSONDecodeError
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .domain import Candle, MarketData, utc_now


class MarketDataError(RuntimeError):
    """A human-readable failure from a read-only market-data connector."""


class MarketDataAdapter(ABC):
    """Interface for public, read-only market-data providers."""

    @abstractmethod
    def fetch_market_data(
        self, symbol: str, timeframe: str, *, limit: int = 200
    ) -> MarketData:
        """Return recent candles, the latest price, and 24-hour volume."""


class BinancePublicMarketData(MarketDataAdapter):
    """Unauthenticated Binance spot-market data; never places orders."""

    SUPPORTED_TIMEFRAMES = frozenset({"1m", "5m", "15m", "30m", "1h", "4h", "1d"})

    def __init__(
        self,
        *,
        base_url: str = "https://api.binance.com/api/v3",
        timeout_seconds: float = 8.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def fetch_market_data(
        self, symbol: str, timeframe: str, *, limit: int = 200
    ) -> MarketData:
        normalized_symbol = symbol.strip().upper()
        if not normalized_symbol.isalnum():
            raise MarketDataError("Symbol must contain only letters and numbers.")
        if timeframe not in self.SUPPORTED_TIMEFRAMES:
            raise MarketDataError(f"Unsupported timeframe: {timeframe}.")
        if not 30 <= limit <= 1_000:
            raise MarketDataError("Candle limit must be between 30 and 1,000.")

        candles_payload = self._get_json(
            "/klines",
            {"symbol": normalized_symbol, "interval": timeframe, "limit": limit},
        )
        ticker_payload = self._get_json("/ticker/24hr", {"symbol": normalized_symbol})

        if not isinstance(candles_payload, list) or not candles_payload:
            raise MarketDataError("The exchange returned no candle data.")
        if not isinstance(ticker_payload, dict):
            raise MarketDataError("The exchange returned an invalid ticker response.")

        candles = tuple(
            self._parse_candle(row, normalized_symbol, timeframe) for row in candles_payload
        )
        if any(
            later.open_time <= earlier.open_time
            for earlier, later in zip(candles, candles[1:])
        ):
            raise MarketDataError("The exchange returned candles out of chronological order.")

        latest_price = self._positive_float(ticker_payload.get("lastPrice"), "latest price")
        volume_24h = self._non_negative_float(
            ticker_payload.get("quoteVolume"), "24-hour quote volume"
        )

        return MarketData(
            symbol=normalized_symbol,
            timeframe=timeframe,
            candles=candles,
            latest_price=latest_price,
            volume_24h=volume_24h,
            source="Binance public spot API (read-only)",
            fetched_at=utc_now(),
        )

    def _get_json(self, path: str, params: dict[str, object]) -> Any:
        url = f"{self.base_url}{path}?{urlencode(params)}"
        request = Request(url, headers={"User-Agent": "ALFRED-Trader-Paper-MVP/1.0"})
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                payload = response.read().decode("utf-8")
        except HTTPError as exc:
            detail = self._http_error_detail(exc)
            raise MarketDataError(
                f"Exchange request failed with HTTP {exc.code}: {detail}"
            ) from exc
        except (URLError, TimeoutError, socket.timeout) as exc:
            raise MarketDataError(
                "Could not reach the exchange market-data service. "
                "Check the network and try again."
            ) from exc

        try:
            return json.loads(payload)
        except (JSONDecodeError, UnicodeDecodeError) as exc:
            raise MarketDataError("The exchange returned an unreadable response.") from exc

    @staticmethod
    def _http_error_detail(exc: HTTPError) -> str:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            message = payload.get("msg") if isinstance(payload, dict) else None
        except (JSONDecodeError, UnicodeDecodeError, OSError):
            message = None
        return str(message or exc.reason or "unknown exchange error")

    @classmethod
    def _parse_candle(cls, row: Any, symbol: str, timeframe: str) -> Candle:
        if not isinstance(row, list) or len(row) < 7:
            raise MarketDataError("The exchange returned a malformed candle.")
        try:
            open_time = datetime.fromtimestamp(float(row[0]) / 1_000, tz=timezone.utc)
            close_time = datetime.fromtimestamp(float(row[6]) / 1_000, tz=timezone.utc)
            open_price = cls._positive_float(row[1], "candle open")
            high = cls._positive_float(row[2], "candle high")
            low = cls._positive_float(row[3], "candle low")
            close = cls._positive_float(row[4], "candle close")
            volume = cls._non_negative_float(row[5], "candle volume")
        except (TypeError, ValueError, OSError, OverflowError) as exc:
            raise MarketDataError("The exchange returned a malformed candle.") from exc

        if high < max(open_price, close) or low > min(open_price, close) or low > high:
            raise MarketDataError("The exchange returned an internally inconsistent candle.")

        return Candle(
            symbol=symbol,
            timeframe=timeframe,
            open_time=open_time,
            close_time=close_time,
            open=open_price,
            high=high,
            low=low,
            close=close,
            volume=volume,
        )

    @staticmethod
    def _positive_float(value: object, label: str) -> float:
        try:
            number = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise MarketDataError(f"The exchange returned an invalid {label}.") from exc
        if not math.isfinite(number) or number <= 0:
            raise MarketDataError(f"The exchange returned an invalid {label}.")
        return number

    @staticmethod
    def _non_negative_float(value: object, label: str) -> float:
        try:
            number = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise MarketDataError(f"The exchange returned an invalid {label}.") from exc
        if not math.isfinite(number) or number < 0:
            raise MarketDataError(f"The exchange returned an invalid {label}.")
        return number
