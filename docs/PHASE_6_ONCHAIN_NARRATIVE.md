# Phase 6 — On-chain & Social/Narrative Intelligence

Phase 6 is a research-only, separate evidence layer. It does not connect to
Entry, Exit, Risk, derivatives ML, trading, or promotion.

## Integrated public sources

- Blockchain.com Charts: Bitcoin transaction-count and unique-address activity
  proxies.
- mempool.space: Bitcoin recommended fee observation.
- DefiLlama: public Ethereum/Bitcoin chain TVL observations.
- Hacker News Algolia public search: transparent crypto/Bitcoin/Ethereum
  activity proxy for narrative mentions and engagement.

The adapters preserve observed/published timestamps, receive time, provenance,
raw payloads, fingerprints, chain/entity mapping, and explicit source health.
The separate `data/phase6_intelligence.sqlite3` store is append-only and
deduplicated by fingerprint.

## Boundaries and limitations

- No wallet ownership is inferred; transfer/whale and exchange-flow datasets
  requiring authenticated or paid providers are not fabricated and remain
  unavailable until a lawful public source is added.
- Hacker News is an activity/diversity proxy, not representative social
  sentiment. Sentiment, bot likelihood, and narrative causality are not
  inferred without evidence.
- DefiLlama chain TVL is an observation, not a complete liquidity or bridge
  flow ledger. Source revisions remain source facts.
- Missing, stale, source-limited, and unavailable records are never converted
  to zero. Snapshots require `received_at <= as_of`.
- Phase 7 meme/new-token/security work is not included.
