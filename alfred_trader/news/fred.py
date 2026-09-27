"""Credential-free FRED graph CSV series adapter."""

from __future__ import annotations

import csv
import io
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from .adapters import AdapterResult, SourceUnavailableError
from .contracts import AvailabilityStatus, MacroCategory, MacroRecord, SourceHealth, SourceReliability


class FredSeriesAdapter:
    """Fetch a bounded public FRED CSV window without an API key."""

    SERIES = {
        MacroCategory.SP500: "SP500",
        MacroCategory.NASDAQ: "NASDAQCOM",
        MacroCategory.VIX: "VIXCLS",
        MacroCategory.USD_DOLLAR_PROXY: "DTWEXBGS",
    }

    def __init__(self, category: MacroCategory, *, timeout_seconds: float = 30.0,
                 lookback_days: int = 90) -> None:
        if category not in self.SERIES:
            raise ValueError("FRED adapter requires a supported market macro category.")
        self.category = category
        self.series_id = self.SERIES[category]
        self.source = f"FRED {self.series_id}"
        self.reliability = SourceReliability.OFFICIAL
        self.timeout_seconds = timeout_seconds
        self.lookback_days = lookback_days

    def fetch(self, *, received_at: datetime | None = None) -> AdapterResult:
        received = received_at or datetime.now(timezone.utc)
        start = (received - timedelta(days=self.lookback_days)).date().isoformat()
        end = received.date().isoformat()
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={self.series_id}&cosd={start}&coed={end}"
        request = urllib.request.Request(url, headers={"User-Agent": "ALFRED-Trader-Phase5/1.0"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                rows = list(csv.DictReader(io.StringIO(response.read().decode("utf-8"))))
        except (urllib.error.URLError, TimeoutError, OSError, UnicodeError) as exc:
            raise SourceUnavailableError(f"{self.source} unavailable: {exc}") from exc
        records: list[MacroRecord] = []
        unit = "index_close"
        if self.category is MacroCategory.USD_DOLLAR_PROXY:
            unit = "broad_trade_weighted_usd_proxy"
        for row in rows:
            try:
                date_value = row.get("DATE") or row["observation_date"]
                effective = datetime.fromisoformat(date_value).replace(tzinfo=timezone.utc)
                value = float(row[self.series_id])
            except (KeyError, TypeError, ValueError):
                continue
            records.append(MacroRecord(
                record_id=f"fred:{self.series_id}:{date_value}", category=self.category,
                source=self.source, provenance_url=url, source_reliability=self.reliability,
                scheduled_at=None, published_at=None, received_at=received,
                effective_at=effective, value=value, unit=unit, raw_payload=dict(row),
            ))
        return AdapterResult(self.source, macro=tuple(records), health=SourceHealth(
            self.source, self.reliability,
            AvailabilityStatus.HEALTHY if records else AvailabilityStatus.DEGRADED,
            received, records_seen=len(records),
            coverage_start=(records[0].effective_at if records else None),
            coverage_end=(records[-1].effective_at if records else None),
        ))
