# Phase 7 — New Token Discovery and Scam/Rug Risk Brain

Phase 7 is a separate research-only evidence layer. It does not connect to
Entry, Exit, Risk, paper execution, wallets, signing, or model promotion.

## Public sources

- **GeckoTerminal** public new-pools API for Ethereum and Solana pool age,
  liquidity, volume, transaction counts, prices, market-cap/FDV fields when
  supplied, and chain/token/pool metadata.
- **Dexscreener token profiles** public endpoint as a discovery/activity proxy.
  A profile or social/activity signal is not proof of legitimacy or safety.

Records preserve source URLs, raw payloads, observed/created/received times,
schema versions, fingerprints, and append-only SQLite evidence in
`data/phase7_token_risk.sqlite3`. Pool and risk observations deduplicate by
source, chain, address, and UTC observation date. Snapshots only expose records
with `received_at <= as_of`.

## Risk boundaries

The transparent risk record can identify shallow reported liquidity and unusual
volume-to-liquidity ratios, but it never labels a token safe. Holder
concentration, LP lock/burn, admin/mint/freeze authorities, honeypot/sell
restrictions, and deployer identity/risk remain `UNKNOWN` when no reliable
public evidence is present. `UNKNOWN` is never converted to low risk.

## Current capability matrix

| Capability | Current state | Evidence boundary |
| --- | --- | --- |
| New pools and token candidates | `AVAILABLE` | GeckoTerminal public new-pools observations |
| Token age, liquidity, volume, buys/sells | `AVAILABLE` when supplied | Provider payload fields; missing values remain unavailable |
| Market cap and FDV | `AVAILABLE` when supplied | Provider-reported fields; not independently asserted |
| Activity/profile discovery | `AVAILABLE` as a proxy | Dexscreener profiles do not prove legitimacy or safety |
| Ethereum and Solana pool discovery | `AVAILABLE` | Public GeckoTerminal network endpoints |
| Holder concentration | `UNKNOWN` | No reliable integrated public evidence |
| LP ownership, lock, or burn | `UNKNOWN` | No reliable integrated public evidence |
| Mint, freeze, or admin authorities | `UNKNOWN` | No reliable integrated public evidence |
| Honeypot or transfer restrictions | `UNAVAILABLE` | No transaction simulation or signing is performed |
| Deployer identity or risk | `UNKNOWN` | Ownership/identity is never inferred |
| Token safety verdict | `NOT PROVIDED` | No token is labeled safe; UNKNOWN is not low risk |

No transaction simulation, wallet connection, signing, order execution, social
sentiment inference, ownership inference, or automatic trading decision is
performed. Failed or unavailable sources remain explicit source-health states;
missing fields are not converted to zero.
