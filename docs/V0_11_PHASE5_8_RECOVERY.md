# v0.11 local Phase 5–8 intelligence recovery (opt-in)

This is a **local, public-only research implementation**, not a deployment or a
change to any frozen Phase 10 window. Do not run the new service on the VPS or
attach it to an existing evidence window without a separately approved rollout,
backup, validation plan and explicit evidence-window governance. No Phase 9
threshold, Risk Engine rule, model, live-trading setting or historical evidence
is changed.

## Root cause and ownership

The production counts/dates below are from the *user-provided audit*; this task
did not access the VPS. No scheduler for Phases 5–7 was wired to the existing
derivatives collector or shadow service. Their `ingest_once` functions and
credential-free adapters are explicitly manual. Importing their packages or
opening Streamlit does not poll the feeds. Existing per-phase stores deduplicate
immutable records by fingerprint and separately keep latest source-health rows.

| Phase | Reported production state | Cause / recovery boundary |
| --- | --- | --- |
| 5 | 65 events, 431 macro rows; last receipt Sep 27 | One-shot public RSS/CMS/FRED/Treasury adapters; no always-on caller. Feeds can legitimately be sparse, and 403 is unavailability, not empty evidence. |
| 6 | 61 narratives, 64 on-chain rows; last receipt Sep 27 | One-shot public Blockchain.com, mempool.space, DefiLlama and Hacker News adapters; no scheduler. Exchange/whale and stablecoin flows are explicit unavailable capabilities. |
| 7 | Production store empty; separate validation store contains 67 candidates, 40 pools, 37 risks from Sep 27 | `Phase7Store` defaults to `data/phase7_token_risk.sqlite3`; no repository code writes `phase7_runtime_validation.sqlite3` by default. Its precise external provenance cannot be proven here; its name and absence of production writers identify it as validation-only evidence. Phase 8 previously fell back to this store **implicitly** when production was empty. This fallback is removed. The new runner writes **only** to the configured production store; explicit validation paths still work for isolated research. Do not merge stores. |
| 8 | 10 unified snapshots, no transitions; latest Sep 27 | Snapshot persistence occurred in the Streamlit page, not a service. Phase 9 builds Phase 8 in memory. Its market/derivatives refresh helpers run separately, and the existing collector does not trigger Phase 5–8. Callers passed no previous regime, so there was no transition history in those snapshots. This service passes the preceding same-symbol regime and appends new snapshots only on meaningful evidence/freshness/regime changes. |

Phase 8 consumes closed 15-minute spot candles, derivatives feature rows,
recent Phase 5 events/macro, Phase 6 on-chain/narrative, and Phase 7 token
discovery/risk. It does **not** refresh the candle or derivatives collector;
those remain separately owned. The public feed recovery cannot manufacture
basis, positioning, liquidation, funding, representative sentiment, bot/spam
certainty, exchange/whale flows, deployer risk or token safety. Upstream freshness
does not prove Phase 9 will trade; WAIT/ABSTAIN are unchanged.

## Service and clocks

`python -m alfred_trader.intelligence_service` is a **foreground** process. It
sequentially polls each existing adapter independently, persists via the existing
Phase 5/6/7 stores, updates a separate operational-health SQLite DB, and builds
same-symbol Phase 8 snapshots at scheduled intervals. No systemd unit is
created or installed. SIGTERM/SIGINT finish the bounded in-flight public
request, set the stop event and shut down; there is no background worker or
synthetic data. Each adapter has a bounded HTTP timeout; Treasury also has its
existing three-attempt retry. Failures in one source do not block other feeds.
Valid empty Blockchain.com/GeckoTerminal results retain DEGRADED source health
rather than raising or claiming healthy evidence.
No order, account key or trading endpoint is used.

Policy is in `IntelligenceConfig`, `DEFAULT_POLICIES`, `SOURCE_POLICIES` and
`DEFAULT_FRESHNESS_LIMITS` (all overridable through the Python config API):

| Source / domain | Default poll | Maximum usable age |
| --- | ---: | ---: |
| Phase 5 public announcements / RSS | 1h | 24h |
| FRED and Treasury daily series | 24h | 72h |
| Phase 6 public activity proxy / DefiLlama / Hacker News | 1h | 24h |
| Blockchain.com daily charts | 6h | 48h |
| mempool.space fee observation | 15m | 1h |
| Phase 7 GeckoTerminal / Dexscreener | 1h | 24h |
| Explicit unavailable capabilities | 24h | N/A (never healthy) |
| Phase 8 per-symbol snapshot | 15m | 2h for Phase 8 operational heartbeat |
| Phase 8 component: market/derivatives | — | 2h each |
| Phase 8 component: news, on-chain, narrative, token | — | 24h each |
| Phase 8 component: macro | — | 48h |

The CLI's optional `--poll-seconds N` (minimum 60) overrides *all* source
intervals for controlled local evaluation only; the defaults protect daily
feeds. A source's maximum age refers to the earlier of its **observation** and
original **receipt**, not its most recent HTTP poll. A successful empty response
is not a failure and contributes no observed zero or fabricated freshness.
`HEALTHY` requires a sufficiently recent usable observation and a successful
nonempty source response. `DEGRADED` means recent evidence but incomplete/empty
refresh or a current failure; `STALE` means the usable observation aged out;
`UNAVAILABLE` means no eligible observation or an explicit unavailable source.
The Phase 8 operational state is degraded if any component remains stale or
unavailable, even when some public inputs are fresh. Every source tracks last
attempt, last success, last usable observation, consecutive failures, last
bounded error, next poll, and actual stored row count in
`data/intelligence_service.sqlite3`. A source failure backs off exponentially,
starting at twice its polling interval, capped by its configured maximum.
Journal logs show starts/completions, outcomes, backoff, transitions and clean
shutdown without dumping raw provider payloads.

The foreground CLI holds a cross-platform, per-data-directory OS file lock to
prevent duplicate pollers. A second instance fails closed rather than silently
doubling calls; the lock is released by the OS on process exit.

Phase 5 events and macro use their original raw-payload fingerprint; revised
payloads append, unchanged refetches deduplicate. Phase 6 **live fee/TVL
observations only** receive a versioned, source/chain/entity/metric/poll-bucket
and raw-payload fingerprint:
the same result in the same bucket deduplicates on restart, while an actual later
public observation is not erased solely because its value stayed unchanged.
The older Phase 6 evidence remains untouched. Phase 7 GeckoTerminal records
pool *creation* separately from the time the current liquidity/volume was
observed. The service uses a versioned pool/raw-market/poll-bucket identity:
unchanged observations in a bucket deduplicate, but a material intraday
liquidity change appends a new observation. Risk records preserve their matching
pool fingerprint. Phase 8 selects the latest observation per pool/token before
counting, so a repeated observation is not counted as another discovered pool.
Older daily-identity Phase 7 evidence remains untouched; security conclusions
remain UNKNOWN. Never backdate receipts to created/published times.

All as-of queries require UTC-aware clocks and filter on original `received_at`.
Historical future-received rows are excluded. Phase 8 additionally filters
future effective dates and aged observations before using component values;
news with no recent events has an unknown count, not a proved zero. Stale fields
are marked STALE and cannot drive the Regime Brain. A known published macro
schedule can flag a future event window, but its future actual value is never
used; a fresh equity quote alone is not evidence of an empty event calendar.
The Regime Brain itself is unchanged. Deterministic replay is
available through `build_unified_snapshot(as_of=...)`; an online source's later
revision is append-only and cannot appear before its first receipt. Existing
market candle storage has close timestamps, not separate ingest timestamps;
backfilled vendor revisions to that legacy store are a known historical-replay
limitation and are **not** repaired or reinterpreted by this service.

The pre-existing Phase 8 v1 fingerprint omits evidence values and is left
unchanged for compatibility. New service-owned Phase 8 rows use a versioned
identity based on symbol, as-of time, and a stable digest of the actual source
evidence and its availability. The digest ignores elapsed-age counters so
polling alone does not create snapshots, but records a transition when evidence
arrives, expires or changes regime. Existing Phase 8 rows are never edited;
regime transitions stay in the existing append-only transition table. Recent
upstream receipt windows use the existing received-time indexes, with at most
one older stale marker per table. Phase 8 uses an indexed same-symbol snapshot
lookup rather than loading all past snapshots each poll; its operational
hysteresis anchor persists across restarts. Complete transition history is in
the append-only transitions table, not repeatedly copied into each new snapshot.

## Local commands (no deployment)

On an **isolated local data directory**, with public network access only when
explicitly starting the foreground runner:

```bash
python -m alfred_trader.intelligence_service --data-dir path/to/isolated-data
```

Stop with Ctrl+C / SIGTERM. Avoid pointing this at a running/frozen research
instance. To audit without creating a DB, network requests or changing an
existing evidence window:

```bash
python -m alfred_trader.intelligence_health --data-dir data
```

The JSON includes database presence, table counts, newest timestamps,
phase-level state, source rows and last Phase 8 snapshot timestamp. It reads
SQLite in `mode=ro` with `query_only=ON`; missing stores stay missing. Reported
freshness is recalculated at the audit clock, so an old persisted HEALTHY flag
cannot mask a stale source. A missing service checkpoint is *not* inferred from
historical row counts alone. Source health is operational metadata, not approval
to promote a model or alter a frozen Phase 10 decision.

## Isolated public-source smoke (2026-10-05)

An explicit, bounded local smoke ran three cycles (66 seconds) against public
unauthenticated adapters in a separate temporary directory, never in `data/`.
Binance CMS, SEC/Fed feeds, Treasury, FRED, Blockchain.com, mempool.space,
DefiLlama, Hacker News, GeckoTerminal (Ethereum) and Dexscreener were attempted.
BLS returned HTTP 403 and was correctly recorded as unavailable; deliberately
unintegrated exchange flows, security and honeypot capabilities remained
UNAVAILABLE. Some successfully fetched Phase 5/6 publications were still STALE
by observation time. The isolated stores held 65 news events, 437 macro rows,
64 on-chain observations, 20 narrative rows, 45 candidates, 20 pools and 20
risk records. Phase 8 produced two snapshots, skipped an unchanged cycle, and
kept missing market/derivatives and social/security fields explicitly unknown.
All five temporary SQLite databases passed `PRAGMA quick_check`; the eight
pre-existing local research files had identical SHA-256 before and after.

This is an adapter/point-in-time plumbing check, not production validation or
evidence of a trading edge. Public sources may be stale or unavailable on a
different host or day; do not infer that every source can be made HEALTHY.

## Still required elsewhere

- Verify host-specific network availability/rate limits and controlled restart
  behaviour on a separately authorized nonproduction host before any rollout.
- Coordinate evidence-window boundaries and Phase 9 input-store paths before
  adopting this new upstream join. Never re-evaluate or rewrite Window 1/2.
- Maintain the separate market and derivatives collectors; missing basis,
  liquidation, top-account/position ratios and current candles are outside this
  supervisor. Missing public/representative social and security sources remain
  UNKNOWN until an independently reviewed integration exists.
- Phase 9/10 outcomes, exit logic, thresholds and frozen evidence lifecycle
  remain unchanged; this task cannot validate trading edge.
