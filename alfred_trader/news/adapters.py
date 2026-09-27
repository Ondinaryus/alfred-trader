"""Free/public source adapters. Network failures are explicit, never fake data."""

from __future__ import annotations

import csv
import io
import json
import urllib.error
import urllib.request
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Mapping
from xml.etree import ElementTree

from .contracts import (
    AvailabilityStatus, EventCategory, EventRecord, Importance, MacroCategory,
    MacroRecord, SourceHealth, SourceReliability,
)


class SourceUnavailableError(RuntimeError):
    """A source could not be reached or parsed; no record is synthesized."""


@dataclass(frozen=True)
class AdapterResult:
    source: str
    events: tuple[EventRecord, ...] = ()
    macro: tuple[MacroRecord, ...] = ()
    health: SourceHealth | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _parse_time(value: str | None, fallback: datetime) -> datetime:
    if not value:
        return fallback
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return fallback
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class RssFeedAdapter:
    """Parse an official RSS/Atom feed into immutable research events."""

    def __init__(self, *, source: str, url: str, category: EventCategory,
                 reliability: SourceReliability = SourceReliability.OFFICIAL,
                 timeout_seconds: float = 10.0) -> None:
        self.source, self.url, self.category = source, url, category
        self.reliability, self.timeout_seconds = reliability, timeout_seconds

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or _now()
        request = urllib.request.Request(self.url, headers={"User-Agent": "ALFRED-Trader-Phase5/1.0"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                payload = response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            health = SourceHealth(self.source, self.reliability, AvailabilityStatus.UNAVAILABLE,
                                  received, error=str(exc))
            raise SourceUnavailableError(f"{self.source} unavailable: {exc}") from exc
        try:
            root = ElementTree.fromstring(payload)
        except ElementTree.ParseError as exc:
            raise SourceUnavailableError(f"{self.source} returned invalid RSS/Atom XML.") from exc
        items = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
        records: list[EventRecord] = []
        for index, item in enumerate(items):
            def text(name: str) -> str:
                child = item.find(name)
                if child is None:
                    child = item.find(f"{{http://www.w3.org/2005/Atom}}{name}")
                return "" if child is None or child.text is None else child.text.strip()
            title = text("title")
            link = text("link")
            if not link:
                link_node = item.find("{http://www.w3.org/2005/Atom}link")
                link = "" if link_node is None else str(link_node.attrib.get("href", ""))
            published = _parse_time(text("pubDate") or text("published") or text("updated"), received)
            summary = text("description") or text("summary")
            if not title or not link:
                continue
            raw = {"title": title, "link": link, "published": published.isoformat(), "summary": summary}
            records.append(EventRecord(
                event_id=f"{self.source}:{index}:{link}", title=title, summary=summary,
                category=self.category, source=self.source, provenance_url=link,
                source_reliability=self.reliability, published_at=published,
                received_at=received, raw_payload=raw,
            ))
        health = SourceHealth(self.source, self.reliability,
                              AvailabilityStatus.HEALTHY if records else AvailabilityStatus.DEGRADED,
                              received, records_seen=len(records),
                              last_published_at=max((r.published_at for r in records), default=None))
        return AdapterResult(self.source, tuple(records), health=health)


class StooqMarketAdapter:
    """Public daily CSV adapter for DXY, S&P 500, Nasdaq and VIX proxies."""

    SYMBOLS = {"DXY": "dx.f", "SP500": "^spx", "NASDAQ": "^ndq", "VIX": "^vix"}

    def __init__(self, category: MacroCategory, *, timeout_seconds: float = 10.0) -> None:
        self.category, self.timeout_seconds = category, timeout_seconds
        # Keep each market series independently observable.  Sharing one
        # health key would let the last attempted series hide failures from
        # the other three series.
        self.source = f"Stooq {category.value}"
        self.reliability = SourceReliability.STRUCTURED_PROVIDER

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or _now()
        symbol = self.SYMBOLS[self.category.value]
        url = f"https://stooq.com/q/d/l/?s={symbol}&i=d"
        try:
            with urllib.request.urlopen(url, timeout=self.timeout_seconds) as response:
                rows = list(csv.DictReader(io.StringIO(response.read().decode("utf-8"))))
        except (urllib.error.URLError, TimeoutError, OSError, UnicodeError) as exc:
            raise SourceUnavailableError(f"Stooq {self.category.value} unavailable: {exc}") from exc
        records: list[MacroRecord] = []
        for row in rows[-5:]:
            try:
                effective = datetime.fromisoformat(row["Date"]).replace(tzinfo=timezone.utc)
                value = float(row["Close"])
            except (KeyError, TypeError, ValueError):
                continue
            records.append(MacroRecord(
                record_id=f"stooq:{self.category.value}:{row['Date']}",
                category=self.category, source="Stooq", provenance_url=url,
                source_reliability=SourceReliability.STRUCTURED_PROVIDER,
                scheduled_at=None, published_at=None, received_at=received,
                effective_at=effective, value=value, unit="index_close",
                raw_payload=dict(row),
            ))
        return AdapterResult(self.source, macro=tuple(records), health=SourceHealth(
            self.source, SourceReliability.STRUCTURED_PROVIDER,
            AvailabilityStatus.AVAILABLE if records else AvailabilityStatus.PARTIAL,
            received, records_seen=len(records), coverage_start=(records[0].effective_at if records else None),
            coverage_end=(records[-1].effective_at if records else None),
        ))


class TreasuryYieldAdapter:
    """Official Treasury XML daily par-yield curve adapter."""

    def __init__(self, *, year: int | None = None, timeout_seconds: float = 10.0) -> None:
        self.year, self.timeout_seconds = year, timeout_seconds
        self.month = None
        self.source = "US Treasury"
        self.reliability = SourceReliability.OFFICIAL

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or _now()
        year = (self.year or received.year)
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
               f"pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={year}")
        payload = None
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(
                    urllib.request.Request(url, headers={"User-Agent": "ALFRED-Trader-Phase5/1.0"}),
                    timeout=self.timeout_seconds,
                ) as response:
                    payload = response.read()
                break
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
        try:
            if payload is None:
                assert last_error is not None
                raise last_error
            root = ElementTree.fromstring(payload)
        except (urllib.error.URLError, TimeoutError, OSError, ElementTree.ParseError) as exc:
            raise SourceUnavailableError(f"US Treasury yields unavailable: {exc}") from exc
        records: list[MacroRecord] = []
        for node in root.iter():
            if not node.tag.lower().endswith("entry"):
                continue
            values = {child.tag.rsplit("}", 1)[-1]: (child.text or "") for child in node.iter()}
            date_text = values.get("NEW_DATE") or values.get("d:NEW_DATE")
            if not date_text:
                continue
            try:
                effective = datetime.fromisoformat(date_text).replace(tzinfo=timezone.utc)
                value = float(values.get("BC_10YEAR", ""))
            except ValueError:
                continue
            if self.month is not None and effective.month != self.month:
                continue
            records.append(MacroRecord(
                record_id=f"treasury:10y:{date_text}", category=MacroCategory.TREASURY_YIELD,
                source="US Treasury", provenance_url=url, source_reliability=SourceReliability.OFFICIAL,
                scheduled_at=None, published_at=None, received_at=received, effective_at=effective,
                value=value, unit="percent_10y", raw_payload=values,
            ))
        return AdapterResult("US Treasury", macro=tuple(records), health=SourceHealth(
            "US Treasury", SourceReliability.OFFICIAL,
            AvailabilityStatus.HEALTHY if records else AvailabilityStatus.DEGRADED,
            received, records_seen=len(records), coverage_start=(records[0].effective_at if records else None),
            coverage_end=(records[-1].effective_at if records else None),
        ))


from .binance import BinanceAnnouncementsAdapter
from .fred import FredSeriesAdapter


DEFAULT_ADAPTERS = (
    BinanceAnnouncementsAdapter(),
    RssFeedAdapter(source="SEC Press Releases", url="https://www.sec.gov/news/pressreleases.rss",
                   category=EventCategory.ETF_REGULATORY_LEGAL),
    RssFeedAdapter(source="Federal Reserve", url="https://www.federalreserve.gov/feeds/press_all.xml",
                   category=EventCategory.MACRO),
    RssFeedAdapter(source="BLS CPI", url="https://www.bls.gov/feed/cpi.rss", category=EventCategory.MACRO),
    RssFeedAdapter(source="BLS Employment Situation", url="https://www.bls.gov/feed/empsit.rss", category=EventCategory.MACRO),
    TreasuryYieldAdapter(timeout_seconds=30.0),
    FredSeriesAdapter(MacroCategory.SP500), FredSeriesAdapter(MacroCategory.NASDAQ),
    FredSeriesAdapter(MacroCategory.VIX), FredSeriesAdapter(MacroCategory.USD_DOLLAR_PROXY),
)
