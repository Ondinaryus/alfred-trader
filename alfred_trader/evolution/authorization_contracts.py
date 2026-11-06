"""Canonical public approval envelopes. No issuance or signing capability."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum
import hashlib
import json

from .outcome_contracts import utc


class AuthorizationStatus(str, Enum):
    PENDING = "PENDING"
    VALID = "VALID"
    CONSUMED = "CONSUMED"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"


class AllowedTrainingOperation(str, Enum):
    SANDBOX_TRAIN_VALIDATION = "SANDBOX_TRAIN_VALIDATION"


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False,
                      default=lambda item: item.isoformat() if isinstance(item, datetime) else item.value)


def fingerprint(value: object) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def require(*values: str) -> None:
    if any(not isinstance(value, str) or not value.strip() or value.strip().upper() in
           {"UNKNOWN", "UNAVAILABLE"} or any(char in value for char in "*?[]") for value in values):
        raise ValueError("Explicit known non-wildcard authorization fields required.")


@dataclass(frozen=True)
class AuthorizationRequest:
    request_id: str
    manifest_id: str
    manifest_fingerprint: str
    readiness_id: str
    readiness_fingerprint: str
    bindings_json: str
    allowed_operation: AllowedTrainingOperation
    output_path: str
    requested_at: datetime
    version: str = "training-authorization-request-v1"

    def __post_init__(self) -> None:
        require(self.request_id, self.manifest_id, self.manifest_fingerprint, self.readiness_id,
                self.readiness_fingerprint, self.output_path)
        if self.version != "training-authorization-request-v1" or canonical(json.loads(self.bindings_json)) != self.bindings_json:
            raise ValueError("Known request version and canonical bindings required.")
        object.__setattr__(self, "requested_at", utc(self.requested_at))
        object.__setattr__(self, "allowed_operation", AllowedTrainingOperation(self.allowed_operation))

    @property
    def fingerprint(self) -> str:
        return fingerprint(asdict(self))


@dataclass(frozen=True)
class SignedAuthorizationGrant:
    grant_id: str
    request: AuthorizationRequest
    approver_key_id: str
    issued_at: datetime
    expires_at: datetime
    payload_fingerprint: str
    signature: str  # Detached Ed25519 signature, exactly 64 bytes encoded as hex.
    version: str = "training-authorization-grant-v1"

    def __post_init__(self) -> None:
        require(self.grant_id, self.approver_key_id, self.payload_fingerprint, self.signature)
        if len(self.signature) != 128 or any(char not in "0123456789abcdef" for char in self.signature):
            raise ValueError("Canonical 64-byte detached signature required.")
        object.__setattr__(self, "issued_at", utc(self.issued_at))
        object.__setattr__(self, "expires_at", utc(self.expires_at))
        if self.version != "training-authorization-grant-v1" or not self.request.requested_at <= self.issued_at < self.expires_at:
            raise ValueError("Invalid grant version/time bounds.")

    @property
    def payload(self) -> dict:
        values = asdict(self)
        del values["signature"], values["payload_fingerprint"]
        return values

    @property
    def fingerprint(self) -> str:
        return fingerprint(asdict(self))


@dataclass(frozen=True)
class AuthorizationRevocation:
    revocation_id: str
    grant_id: str
    grant_fingerprint: str
    approver_key_id: str
    issued_at: datetime
    reason: str
    payload_fingerprint: str
    signature: str
    version: str = "training-authorization-revocation-v1"

    def __post_init__(self) -> None:
        require(self.revocation_id, self.grant_id, self.grant_fingerprint, self.approver_key_id,
                self.reason, self.payload_fingerprint, self.signature)
        if len(self.signature) != 128 or any(char not in "0123456789abcdef" for char in self.signature):
            raise ValueError("Canonical 64-byte detached signature required.")
        object.__setattr__(self, "issued_at", utc(self.issued_at))
        if self.version != "training-authorization-revocation-v1":
            raise ValueError("Unsupported revocation version.")

    @property
    def payload(self) -> dict:
        values = asdict(self)
        del values["signature"], values["payload_fingerprint"]
        return values

    @property
    def fingerprint(self) -> str:
        return fingerprint(asdict(self))


@dataclass(frozen=True)
class AuthorizationConsumption:
    event_id: str
    grant_id: str
    grant_fingerprint: str
    request_fingerprint: str
    preflight_fingerprint: str
    consumer_id: str
    consumed_at: datetime

    def __post_init__(self) -> None:
        require(self.event_id, self.grant_id, self.grant_fingerprint, self.request_fingerprint,
                self.preflight_fingerprint, self.consumer_id)
        object.__setattr__(self, "consumed_at", utc(self.consumed_at))

    @property
    def fingerprint(self) -> str:
        return fingerprint(asdict(self))


def decode_request(data: dict) -> AuthorizationRequest:
    data = dict(data)
    data["requested_at"] = datetime.fromisoformat(data["requested_at"])
    return AuthorizationRequest(**data)


def decode_grant(data: dict) -> SignedAuthorizationGrant:
    data = dict(data)
    data["request"] = decode_request(data["request"])
    for key in ("issued_at", "expires_at"):
        data[key] = datetime.fromisoformat(data[key])
    return SignedAuthorizationGrant(**data)


def decode_revocation(data: dict) -> AuthorizationRevocation:
    data = dict(data)
    data["issued_at"] = datetime.fromisoformat(data["issued_at"])
    return AuthorizationRevocation(**data)
