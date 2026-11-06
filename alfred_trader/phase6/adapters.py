"""Public on-chain and narrative adapters with explicit failure semantics."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .contracts import (
    NarrativeRecord, OnChainRecord, Phase6Availability, Phase6Health,
    Phase6Reliability,
)


class Phase6SourceUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class AdapterResult:
    source: str
    on_chain: tuple[OnChainRecord, ...] = ()
    narratives: tuple[NarrativeRecord, ...] = ()
    health: Phase6Health | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _json(url: str, *, timeout: float = 20.0) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "ALFRED-Trader-Phase6/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise Phase6SourceUnavailable(f"{url} unavailable: {exc}") from exc


class BlockchainChartsAdapter:
    """Public Blockchain.com chart observations for BTC activity proxies."""

    source = "Blockchain.com Charts"
    reliability = Phase6Reliability.PUBLIC_ACTIVITY_PROXY

    def __init__(self, *, timeout: float = 20.0) -> None:
        self.timeout = timeout

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or _now()
        records: list[OnChainRecord] = []
        for metric, unit in (("n-transactions", "transactions_per_day"), ("n-unique-addresses", "unique_addresses_per_day")):
            url = f"https://api.blockchain.info/charts/{metric}?timespan=30days&format=json"
            payload = _json(url, timeout=self.timeout)
            values = payload.get("values") if isinstance(payload, dict) else None
            if not isinstance(values, list):
                raise Phase6SourceUnavailable(f"{self.source} returned unexpected {metric} schema.")
            for item in values:
                try:
                    observed = datetime.fromtimestamp(float(item["x"]), tz=timezone.utc)
                    value = float(item["y"])
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
                records.append(OnChainRecord(
                    record_id=f"blockchain:{metric}:{int(item['x'])}", source=self.source,
                    provenance_url=url, reliability=self.reliability, chain="BITCOIN",
                    entity="BTC", metric=metric, observed_at=observed, received_at=received,
                    value=value, unit=unit, raw_payload=dict(item),
                ))
        return AdapterResult(self.source, on_chain=tuple(records), health=Phase6Health(
            self.source, self.reliability,
            Phase6Availability.HEALTHY if records else Phase6Availability.DEGRADED, received,
            records_seen=len(records), coverage_start=min((x.observed_at for x in records), default=None),
            coverage_end=max((x.observed_at for x in records), default=None),
        ))


class MempoolFeesAdapter:
    source = "mempool.space"
    reliability = Phase6Reliability.STRUCTURED_PROVIDER

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or _now()
        url = "https://mempool.space/api/v1/fees/recommended"
        payload = _json(url)
        if not isinstance(payload, dict) or "fastestFee" not in payload:
            raise Phase6SourceUnavailable(f"{self.source} returned unexpected fee schema.")
        record = OnChainRecord(
            record_id=f"mempool:fees:{received.isoformat()}", source=self.source,
            provenance_url=url, reliability=self.reliability, chain="BITCOIN",
            entity="BTC", metric="recommended_fastest_fee", observed_at=received,
            received_at=received, value=float(payload["fastestFee"]), unit="sat_vbyte",
            raw_payload=payload,
        )
        return AdapterResult(self.source, on_chain=(record,), health=Phase6Health(
            self.source, self.reliability, Phase6Availability.HEALTHY, received, records_seen=1,
            coverage_start=received, coverage_end=received,
        ))


class DefiLlamaAdapter:
    source = "DefiLlama"
    reliability = Phase6Reliability.STRUCTURED_PROVIDER

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or _now()
        url = "https://api.llama.fi/v2/chains"
        payload = _json(url)
        if not isinstance(payload, list):
            raise Phase6SourceUnavailable(f"{self.source} returned unexpected chains schema.")
        records: list[OnChainRecord] = []
        for item in payload:
            if not isinstance(item, dict) or item.get("name") not in {"Ethereum", "Bitcoin"}:
                continue
            chain = str(item["name"]).upper()
            value = item.get("tvl")
            if not isinstance(value, (int, float)):
                continue
            records.append(OnChainRecord(
                record_id=f"defillama:tvl:{chain}:{received.date().isoformat()}", source=self.source,
                provenance_url=url, reliability=self.reliability, chain=chain,
                entity=chain, metric="chain_tvl", observed_at=received, received_at=received,
                value=float(value), unit="usd", raw_payload=item,
            ))
        return AdapterResult(self.source, on_chain=tuple(records), health=Phase6Health(
            self.source, self.reliability,
            Phase6Availability.HEALTHY if records else Phase6Availability.DEGRADED,
            received, records_seen=len(records), coverage_start=received if records else None,
            coverage_end=received if records else None,
        ))


class HackerNewsNarrativeAdapter:
    """Hacker News search as a transparent public activity proxy, not sentiment."""

    source = "Hacker News Algolia"
    reliability = Phase6Reliability.PUBLIC_ACTIVITY_PROXY

    def __init__(self, topics: tuple[str, ...] = ("bitcoin", "ethereum", "crypto")) -> None:
        self.topics = topics

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or _now()
        records: list[NarrativeRecord] = []
        for topic in self.topics:
            query = urllib.parse.quote(topic)
            url = f"https://hn.algolia.com/api/v1/search_by_date?query={query}&tags=story&hitsPerPage=20"
            payload = _json(url)
            hits = payload.get("hits") if isinstance(payload, dict) else None
            if not isinstance(hits, list):
                raise Phase6SourceUnavailable(f"{self.source} returned unexpected search schema.")
            for hit in hits:
                if not isinstance(hit, dict) or not hit.get("objectID"):
                    continue
                published = hit.get("created_at")
                try:
                    published_at = datetime.fromisoformat(str(published).replace("Z", "+00:00")) if published else None
                except ValueError:
                    published_at = None
                record_id = f"hn:{hit['objectID']}"
                records.append(NarrativeRecord(
                    record_id=record_id, source=self.source,
                    provenance_url=str(hit.get("url") or f"https://news.ycombinator.com/item?id={hit['objectID']}"),
                    reliability=self.reliability, topic=topic, title=str(hit.get("title") or ""),
                    entities=(), published_at=published_at, observed_at=published_at or received,
                    received_at=received, engagement=float(hit.get("points") or 0),
                    raw_payload=hit,
                ))
        unique = {item.fingerprint: item for item in records}
        return AdapterResult(self.source, narratives=tuple(unique.values()), health=Phase6Health(
            self.source, self.reliability,
            Phase6Availability.HEALTHY if unique else Phase6Availability.DEGRADED,
            received, records_seen=len(unique), coverage_start=min((x.observed_at for x in unique.values()), default=None),
            coverage_end=max((x.observed_at for x in unique.values()), default=None),
        ))


class UnavailableCapabilityAdapter:
    """Explicitly records a capability with no lawful reliable public source."""

    reliability = Phase6Reliability.UNKNOWN

    def __init__(self, source: str, reason: str) -> None:
        self.source, self.reason = source, reason

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or _now()
        return AdapterResult(self.source, health=Phase6Health(
            self.source, self.reliability, Phase6Availability.UNAVAILABLE,
            received, error=self.reason,
        ))


DEFAULT_ADAPTERS = (
    BlockchainChartsAdapter(), MempoolFeesAdapter(), DefiLlamaAdapter(),
    HackerNewsNarrativeAdapter(),
    UnavailableCapabilityAdapter(
        "Exchange flows / whale transfers",
        "No reliable credential-free public source integrated; ownership is not inferred.",
    ),
    UnavailableCapabilityAdapter(
        "Stablecoin flows / bridges",
        "No reliable credential-free public source integrated for point-in-time flow attribution.",
    ),
)
