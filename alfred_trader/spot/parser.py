"""Offline parser for captured Binance SPOT kline messages; never opens a socket."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Protocol

from .contracts import ParsedSpotCandle
from .validation import strict_json
from alfred_trader.evolution.authorization_contracts import canonical


class CapturedMessageTransport(Protocol):
    """Injected bytes only; this task intentionally supplies no network implementation."""
    def receive(self) -> bytes: ...


def _timestamp(value: object) -> datetime:
    if type(value) is not int or value < 0:
        raise ValueError("Explicit provider millisecond timestamp required.")
    try:
        return datetime.fromtimestamp(value / 1000, timezone.utc)
    except (OSError, OverflowError, ValueError) as exc:
        raise ValueError("Invalid provider timestamp.") from exc


def parse_spot_kline(payload: bytes) -> ParsedSpotCandle:
    try:
        data = strict_json(payload.decode("utf8"))
        if set(data) == {"stream", "data"}:
            data = data["data"]
        if data["e"] != "kline":
            raise ValueError("Provider kline message required.")
        kline = data["k"]
        if data["s"] != kline["s"] or not isinstance(kline["s"], str) or not kline["s"].isalnum():
            raise ValueError("Symbol identity conflict.")
        if kline["i"] != "15m" or type(kline["x"]) is not bool:
            raise ValueError("Explicit 15m provider finality required.")
        opened, closed = _timestamp(kline["t"]), _timestamp(kline["T"])
        if kline["t"] % 900000 or kline["T"] != kline["t"] + 899999:
            raise ValueError("Invalid candle grid/open/close timestamps.")
        numbers = [Decimal(str(kline[key])) for key in ("o", "h", "l", "c", "v")]
        o, h, l, c, v = numbers
        if any(not value.is_finite() for value in numbers) or min(o,h,l,c) <= 0 or v < 0 or h < max(o,c) or l > min(o,c) or h < l:
            raise ValueError("Invalid OHLCV values.")
        event = _timestamp(data["E"]) if "E" in data else None
        if event is not None and event < opened:
            raise ValueError("Provider event precedes candle.")
        if kline["x"] and event is not None and event < closed:
            raise ValueError("Provider final event precedes candle close.")
        metadata = {key: kline[key] for key in ("f", "L", "n") if key in kline}
        return ParsedSpotCandle(kline["s"].upper(), "15m", opened, closed, event,
            *(str(value) for value in numbers), kline["x"], canonical(metadata))
    except (KeyError, TypeError, UnicodeError, InvalidOperation) as exc:
        raise ValueError("Malformed spot kline payload.") from exc
