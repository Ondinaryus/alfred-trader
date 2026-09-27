"""Official Binance CMS listing announcements adapter."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime, timezone

from .adapters import AdapterResult, SourceUnavailableError
from .contracts import (
    AvailabilityStatus, EventCategory, EventRecord, Importance,
    SourceHealth, SourceReliability,
)


class BinanceAnnouncementsAdapter:
    """Use Binance's public CMS JSON endpoint, not the invalid RSS URL."""

    source = "Binance Announcements"
    reliability = SourceReliability.OFFICIAL
    url = (
        "https://www.binance.com/bapi/composite/v1/public/cms/article/"
        "list/query?type=1&catalogId=48&pageNo=1&pageSize=20"
    )

    def __init__(self, *, timeout_seconds: float = 20.0) -> None:
        self.timeout_seconds = timeout_seconds

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or datetime.now(timezone.utc)
        request = urllib.request.Request(self.url, headers={"User-Agent": "ALFRED-Trader-Phase5/1.0"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise SourceUnavailableError(f"{self.source} unavailable: {exc}") from exc
        try:
            if payload.get("code") != "000000":
                raise ValueError(f"Binance CMS returned code {payload.get('code')!r}.")
            catalogs = payload["data"]["catalogs"]
            articles = catalogs[0]["articles"]
        except (AttributeError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise SourceUnavailableError(f"{self.source} returned an unexpected CMS schema: {exc}") from exc
        records: list[EventRecord] = []
        for article in articles:
            try:
                release = datetime.fromtimestamp(int(article["releaseDate"]) / 1000, tz=timezone.utc)
                code = str(article["code"])
                title = str(article["title"]).strip()
                article_id = str(article["id"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if not title or not code:
                continue
            url = (
                "https://www.binance.com/bapi/composite/v1/public/cms/article/"
                f"detail/query?articleCode={code}"
            )
            raw = dict(article)
            records.append(EventRecord(
                event_id=f"binance-cms:{article_id}", title=title, summary=title,
                category=EventCategory.LISTING, source=self.source,
                provenance_url=url, source_reliability=self.reliability,
                published_at=release, received_at=received,
                importance=Importance.HIGH, raw_payload=raw,
            ))
        health = SourceHealth(
            self.source, self.reliability,
            AvailabilityStatus.HEALTHY if records else AvailabilityStatus.DEGRADED,
            received, records_seen=len(records),
            last_published_at=max((item.published_at for item in records), default=None),
        )
        return AdapterResult(self.source, events=tuple(records), health=health)
