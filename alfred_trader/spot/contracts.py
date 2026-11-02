"""Immutable acquisition evidence, distinct from training and market decisions."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum
import hashlib

from alfred_trader.evolution.authorization_contracts import canonical, fingerprint, require
from alfred_trader.evolution.outcome_contracts import utc


def byte_hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


class Provenance(str, Enum):
    OBSERVED_LIVE = "OBSERVED_LIVE"
    RETROSPECTIVE_UNATTESTED = "RETROSPECTIVE_UNATTESTED"


@dataclass(frozen=True)
class CaptureContext:
    source: str
    exchange: str
    endpoint: str
    transport: str
    session_id: str
    local_sequence: int
    received_at: datetime
    collector_version: str
    provenance: Provenance
    clock_health: str = "UNKNOWN"
    uncertainty_seconds: float | None = None
    market_type: str = "SPOT"
    version: str = "spot-capture-v1"

    def __post_init__(self) -> None:
        import math
        require(self.source, self.exchange, self.endpoint, self.transport, self.session_id, self.collector_version)
        object.__setattr__(self, "received_at", utc(self.received_at))
        object.__setattr__(self, "provenance", Provenance(self.provenance))
        if (self.market_type != "SPOT" or self.version != "spot-capture-v1"
            or type(self.local_sequence) is not int or self.local_sequence < 0
            or self.clock_health not in {"HEALTHY", "UNKNOWN", "UNHEALTHY"}
            or self.uncertainty_seconds is not None and (isinstance(self.uncertainty_seconds, bool)
                or not math.isfinite(self.uncertainty_seconds) or self.uncertainty_seconds < 0)):
            raise ValueError("Invalid spot capture/clock metadata.")


@dataclass(frozen=True)
class RawSpotMessage:
    message_id: str
    context: CaptureContext
    payload_hex: str
    payload_hash: str

    @property
    def fingerprint(self) -> str:
        return fingerprint(asdict(self))


@dataclass(frozen=True)
class RawStorageReceipt:
    message_id: str
    message_fingerprint: str
    durable_storage_at: datetime
    clock_order_verified: bool
    version: str = "spot-raw-storage-receipt-v1"


@dataclass(frozen=True)
class ParsedSpotCandle:
    symbol: str
    timeframe: str
    open_at: datetime
    close_at: datetime
    source_event_at: datetime | None
    open: str
    high: str
    low: str
    close: str
    volume: str
    provider_final: bool
    update_metadata_json: str
    parser_version: str = "binance-spot-kline-v1"
    provider_sequence_guarantee: str = "NOT_SUPPLIED"

    @property
    def candle_key(self) -> str:
        return canonical([self.symbol, self.timeframe, self.open_at])

    @property
    def fingerprint(self) -> str:
        return fingerprint(asdict(self))


@dataclass(frozen=True)
class SpotObservation:
    observation_id: str
    message_id: str
    candle_version_id: str
    candle_fingerprint: str
    durable_storage_at: datetime
    validated_at: datetime
    available_at: datetime | None
    provenance: Provenance
    prior_version_id: str | None

    @property
    def fingerprint(self) -> str:
        return fingerprint(asdict(self))


def decode_context(data: dict) -> CaptureContext:
    values = dict(data)
    values["received_at"] = datetime.fromisoformat(values["received_at"])
    return CaptureContext(**values)


def decode_candle(data: dict) -> ParsedSpotCandle:
    values = dict(data)
    for name in ("open_at", "close_at", "source_event_at"):
        values[name] = datetime.fromisoformat(values[name]) if values[name] is not None else None
    return ParsedSpotCandle(**values)


def decode_observation(data: dict) -> SpotObservation:
    values = dict(data)
    for name in ("durable_storage_at", "validated_at", "available_at"):
        values[name] = datetime.fromisoformat(values[name]) if values[name] is not None else None
    values["provenance"] = Provenance(values["provenance"])
    return SpotObservation(**values)
