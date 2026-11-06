"""Credential-free public Phase 7 discovery adapters."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .contracts import (
    Availability, EvidenceState, PoolRecord, Reliability, RiskLevel,
    SourceHealth, TokenCandidate, TokenRiskRecord,
)


class Phase7SourceUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class AdapterResult:
    source: str
    candidates: tuple[TokenCandidate, ...] = ()
    pools: tuple[PoolRecord, ...] = ()
    risks: tuple[TokenRiskRecord, ...] = ()
    health: SourceHealth | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _json(url: str, *, timeout: float = 25.0) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "ALFRED-Trader-Phase7/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError,
            UnicodeError, json.JSONDecodeError) as exc:
        raise Phase7SourceUnavailable(f"{url} unavailable: {exc}") from exc


def _float(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    try:
        return None if value is None else int(value)
    except (TypeError, ValueError):
        return None


def _time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _risk_for_pool(pool: PoolRecord, *, received: datetime) -> TokenRiskRecord:
    reasons: list[str] = []
    liquidity_state = EvidenceState.UNKNOWN
    if pool.liquidity_usd is not None:
        liquidity_state = EvidenceState.CONFIRMED if pool.liquidity_usd > 0 else EvidenceState.CONFIRMED
        if pool.liquidity_usd < 25_000:
            reasons.append("reported pool liquidity is shallow")
    else:
        reasons.append("pool liquidity is unavailable")
    if pool.liquidity_usd and pool.volume_24h_usd and pool.volume_24h_usd > pool.liquidity_usd * 10:
        reasons.append("24h volume is very large relative to reported liquidity")
    known = sum(state is not EvidenceState.UNKNOWN for state in (liquidity_state,))
    level = RiskLevel.ELEVATED if reasons else RiskLevel.UNKNOWN
    score = min(1.0, 0.5 + (0.2 * len(reasons))) if reasons else None
    return TokenRiskRecord(
        risk_id=f"risk:{pool.chain}:{pool.base_token_address}:{pool.observed_at.date().isoformat()}",
        source=pool.source, provenance_url=pool.provenance_url, reliability=pool.reliability,
        chain=pool.chain, token_address=pool.base_token_address, observed_at=pool.observed_at,
        received_at=received, risk_level=level, risk_score=score,
        liquidity_depth=liquidity_state,
        holder_concentration=EvidenceState.UNKNOWN, lp_lock_or_burn=EvidenceState.UNKNOWN,
        admin_permissions=EvidenceState.UNKNOWN, honeypot_indicators=EvidenceState.UNKNOWN,
        deployer_risk=EvidenceState.UNKNOWN,
        reasons=tuple(reasons + ["holder, LP, admin, honeypot, and deployer evidence unavailable from this source"]),
        evidence={"known_components": known, "pool_fingerprint": pool.fingerprint},
        raw_payload=pool.raw_payload,
    )


class GeckoTerminalNewPoolsAdapter:
    """New-pool and pool-market observations from GeckoTerminal's public API."""

    source = "GeckoTerminal"
    reliability = Reliability.STRUCTURED_PROVIDER

    def __init__(self, networks: tuple[str, ...] = ("eth", "solana"), *, timeout: float = 25.0) -> None:
        self.networks, self.timeout = networks, timeout

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or _now()
        pools: list[PoolRecord] = []
        candidates: list[TokenCandidate] = []
        for network in self.networks:
            url = f"https://api.geckoterminal.com/api/v2/networks/{network}/new_pools?page=1"
            payload = _json(url, timeout=self.timeout)
            items = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                raise Phase7SourceUnavailable(f"{self.source} returned unexpected {network} schema.")
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get("attributes"), dict):
                    continue
                attr = item["attributes"]
                relationships = item.get("relationships") or {}
                pool_address = str(item.get("id", "")).split("_", 1)[-1]
                base = ((relationships.get("base_token") or {}).get("data") or {}).get("id", "")
                quote = ((relationships.get("quote_token") or {}).get("data") or {}).get("id", "")
                base_address = str(base).split("_", 1)[-1]
                quote_address = str(quote).split("_", 1)[-1] or None
                created = _time(attr.get("pool_created_at"))
                # Pool creation is not the observation time of the *current*
                # liquidity/volume returned by this request. Keep creation
                # separately, and date-key the new market observation by the
                # actual receipt/observation clock (v1 records stay immutable).
                observed = received
                txns = attr.get("transactions") or {}
                volume = attr.get("volume_usd") or {}
                buys = _int(txns.get("buys"))
                sells = _int(txns.get("sells"))
                pool = PoolRecord(
                    pool_id=f"{network}:{pool_address}", source=self.source,
                    provenance_url=f"https://www.geckoterminal.com/{network}/pools/{pool_address}",
                    reliability=self.reliability, chain=network.upper(), pool_address=pool_address,
                    dex=str(attr.get("dex_name") or "unknown"), base_token_address=base_address,
                    quote_token_address=quote_address, created_at=created, observed_at=observed,
                    received_at=received, liquidity_usd=_float(attr.get("reserve_in_usd")),
                    volume_24h_usd=_float(volume.get("h24")), buy_count=buys, sell_count=sells,
                    price_usd=_float(attr.get("base_token_price_usd")),
                    market_cap_usd=_float(attr.get("market_cap_usd")), fdv_usd=_float(attr.get("fdv_usd")),
                    raw_payload=item,
                )
                pools.append(pool)
                age = (received - created).total_seconds() if created else None
                candidates.append(TokenCandidate(
                    candidate_id=f"{network}:{base_address}", source=self.source,
                    provenance_url=pool.provenance_url, reliability=self.reliability,
                    chain=network.upper(), token_address=base_address, symbol=None, name=None,
                    discovered_at=observed, received_at=received, token_age_seconds=age,
                    market_cap_usd=pool.market_cap_usd, fdv_usd=pool.fdv_usd,
                    metadata={"pool_address": pool_address, "dex": pool.dex}, raw_payload=item,
                ))
        risks = tuple(_risk_for_pool(pool, received=received) for pool in pools)
        times = [pool.observed_at for pool in pools]
        return AdapterResult(
            self.source, tuple(candidates), tuple(pools), risks,
            SourceHealth(self.source, self.reliability,
                         Availability.HEALTHY if pools else Availability.DEGRADED, received,
                         records_seen=len(pools), coverage_start=min(times) if times else None,
                         coverage_end=max(times) if times else None),
        )


class DexscreenerProfilesAdapter:
    """Latest token profiles: an attention/discovery proxy, not legitimacy proof."""

    source = "Dexscreener token profiles"
    reliability = Reliability.PUBLIC_ACTIVITY_PROXY

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or _now()
        url = "https://api.dexscreener.com/token-profiles/latest/v1"
        payload = _json(url)
        if not isinstance(payload, list):
            raise Phase7SourceUnavailable(f"{self.source} returned unexpected schema.")
        candidates: list[TokenCandidate] = []
        for item in payload:
            if not isinstance(item, dict) or not item.get("tokenAddress") or not item.get("chainId"):
                continue
            chain = str(item["chainId"]).upper()
            address = str(item["tokenAddress"])
            candidates.append(TokenCandidate(
                candidate_id=f"{chain}:{address}", source=self.source,
                provenance_url=str(item.get("url") or url), reliability=self.reliability,
                chain=chain, token_address=address, symbol=None, name=None,
                discovered_at=received, received_at=received,
                metadata={"description": item.get("description"), "icon": item.get("icon")},
                raw_payload=item,
            ))
        return AdapterResult(self.source, tuple(candidates), health=SourceHealth(
            self.source, self.reliability,
            Availability.HEALTHY if candidates else Availability.DEGRADED, received,
            records_seen=len(candidates), coverage_start=received if candidates else None,
            coverage_end=received if candidates else None,
        ))


class UnavailableCapabilityAdapter:
    reliability = Reliability.UNKNOWN

    def __init__(self, source: str, reason: str) -> None:
        self.source, self.reason = source, reason

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or _now()
        return AdapterResult(self.source, health=SourceHealth(
            self.source, self.reliability, Availability.UNAVAILABLE, received, error=self.reason,
        ))


DEFAULT_ADAPTERS = (
    GeckoTerminalNewPoolsAdapter(), DexscreenerProfilesAdapter(),
    UnavailableCapabilityAdapter(
        "Holder concentration / LP lock / admin authorities",
        "No reliable credential-free cross-chain security evidence integrated; components remain UNKNOWN.",
    ),
    UnavailableCapabilityAdapter(
        "Honeypot / transfer restriction simulation",
        "No transaction simulation or wallet signing is performed in research-only Phase 7.",
    ),
)
