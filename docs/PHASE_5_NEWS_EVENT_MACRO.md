# Phase 5 — News, Event & Macro Intelligence

Phase 5 is a research-only evidence layer. It does not open, manage, or close
trades and is not connected to the Entry Brain, Exit Brain, Risk Engine, or
derivatives ML pipeline.

## Integrated public sources

- Binance public CMS JSON for the official New Cryptocurrency Listing catalog.
- SEC public press-release RSS for ETF, regulatory, and legal evidence.
- Federal Reserve public press RSS for central-bank announcements.
- BLS public RSS for published labor/inflation releases when present.
- US Treasury public current-year daily yield-curve XML for Treasury yields.
- FRED public graph CSV for SP500, NASDAQCOM, VIXCLS, and the explicitly named
  broad trade-weighted dollar proxy DTWEXBGS.

No API keys, paid services, authenticated Binance endpoints, or trading
endpoints are required. Additional official project, exchange, regulator, or
structured-provider feeds can use the generic RSS adapter.

The Binance source is the official CMS listing catalog rather than an RSS
claim. Treasury requests are bounded to the current year with explicit public
HTTP timeouts and bounded retries. BLS HTTP 403 responses remain unavailable;
ALFRED does not bypass access controls, CAPTCHA, or robots restrictions.

Ingestion is explicit and manual through `ingest_once`; importing the package,
opening Streamlit, or starting the Phase 4D collector does not fetch sources.

## Point-in-time contract

`EventRecord` and `MacroRecord` preserve publication, receipt, effective, and
availability clocks separately. A record enters a snapshot only when
`received_at <= as_of`; unavailable, stale, partial, and source-limited states
remain explicit and are never replaced with zero. Raw payloads, provenance URLs,
schema versions, and SHA-256 fingerprints are stored in the separate
`data/news_macro.sqlite3` append-only evidence store.

The event-study helper uses the last price at or before the event timestamp as
the baseline and only later prices for the reaction window. Missing data returns
`UNAVAILABLE`.

## Known limitations

- RSS/JSON feeds are not complete historical archives and may revise, omit, or
  truncate older entries.
- BLS/Fed feeds provide published releases, not a guaranteed complete future
  calendar; no timestamp is invented when a schedule is unavailable.
- BLS may reject automated requests with HTTP 403; the adapter does not bypass
  access controls or CAPTCHA.
- FRED graph downloads can be unavailable or slow in some network environments;
  the bounded request is recorded unavailable rather than substituted.
- `DTWEXBGS` is a broad trade-weighted dollar proxy and must not be described
  as the ICE DXY index.
- Sentiment, direction, priced-in likelihood, and historical analogs are not
  inferred without evidence-backed extraction; no LLM or paid provider is used.
- Phase 6 social, on-chain, narrative, and meme/token-security work is not
  included.
