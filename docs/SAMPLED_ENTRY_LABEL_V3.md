# Locally sampled Entry v3 — frozen contracts only (Step 5L)

`alfred_trader/ml/sampled_entry_labels.py` implements immutable contracts and pure
evaluation of supplied observations. No WebSocket transport, bookTicker parser,
collector, archive, dataset builder, fitting or authorization is implemented.

## Frozen identities and interpretation

- Label: `entry-triple-barrier-locally-sampled-v3`
- Policy: `entry-v3-pilot-policy-v1`
- Semantics: `binance-spot-bookticker-local-observation-semantics-v1`
- Official documentation commit: `263ac1aa96556af0b4da824c82a1d8cd9a0edda9`
- Source: Binance SPOT JSON `btcusdt@bookTicker`, BTCUSDT only.

`SampledEntryPolicy` binds every frozen numeric threshold and rule. Supplying a
different policy fingerprint fails closed; a changed policy needs a separately
governed new version/evaluator. V1 remains nominal-close simulation; strict
observed/granular v2 remains unchanged. V3 does not relax or replace either.

Both LONG and SHORT use `(bid + ask) / 2` as an observed quoted reference, not a
fill. Positive finite prices/quantities and bid <= ask are required. Midpoint
arithmetic uses sufficient Decimal precision; barrier comparisons use exact
rationals. Source age is **NOT_MEASURABLE_NOT_ASSERTED**: this policy supplies no
provider event timestamp and claims neither matching-engine freshness, complete
market-path coverage, executable midpoint prices nor guaranteed fills.

## Contracts and trust boundary

`SampledQuoteObservation` binds raw hash, raw-before-parse and durability proof
references, staged local timestamps, session, serialized local sequence, update
ID, quote values, clock health/uncertainty, semantics and provenance. Raw durability
must precede parsing, which precedes canonical durability and availability.
Receipt/availability timestamps are clock readings; uncertainty is in integer
microseconds. Their bounds are timestamp +/- uncertainty. Proof references must
establish the actual stage ordering, even when clock readings are equal.

`SampledLifecycleProof` binds the entire supplied observation inventory in local
sequence order, lifecycle interval, schedule/order/durability/clock/exposure proofs,
issues, forbidden dependencies and complete flag. Its `available_at` is an already
conservative verified upper bound for the proof itself, and must cover the supplied
observations' availability upper bounds and lifecycle end. Lifecycle clock health
is a supplied assertion covering the full interval, not just sampled points.

The pure evaluator checks bindings, thresholds and contradictions; it cannot
authenticate raw artifacts, clock measurements or exposure clearances. A future
reviewed adapter must verify the referenced evidence. Setting flags or supplying
arbitrary hashes does not make production evidence eligible.

`SampledEntryRequest` binds D+, direction, decision identity, feature-manifest hash,
split cutoff and policy. D+ already incorporates decision uncertainty; it is not
expanded again. `SampledEntryLabel` retains anchor/selected observations, lifecycle
fingerprint, request, outcome/target and rejection reasons. There is no feature
generation or training-row generation.

## Anchor and slots

Choose the first eligible NEW observation in serialized local sequence order:

- Receipt lower bound strictly greater than D+.
- Availability upper bound at/before D+ + 30 seconds.
- Healthy clock, measured uncertainty <= 50,000 microseconds.
- Worst-case local receipt age `availability_upper - receipt_lower <= 1 second`.
- Explicit valid provenance, source, stage-order and durability proofs.

Anchor time A is that observation's availability upper bound. No eligible anchor
means UNAVAILABLE; no deadline extension or substitute prior quote is permitted.
Slot 0 supplies anchor midpoint only and is never barrier-tested.

For j=1..360, slot s_j = A + j*30 seconds; window `(s_j - 5 seconds, s_j]`.
Both full receipt and availability uncertainty intervals must fit inside the
window. Select the first eligible NEW observation in serialized order. Left
boundary is strict; right boundary is inclusive. No nearest-price hindsight,
carry-forward or late acceptance. All 360 slots are required, even after an
early hit. Final slot ends at H = A + 180 minutes; its actual observation can
precede H within the tolerance window. This does not claim a price exactly at H.

Input array order is irrelevant: unique local sequences plus ordering proof bind
serialization. Reversed receipt/availability timestamps, reused local sequences
or reused observation IDs fail closed. Equal timestamp readings can be ordered
by a valid serialized local sequence; no provider execution ordering is asserted.

Deduplication key is `(provider, SPOT, symbol, u)`. Identical quote content never
refreshes first receipt, including an originally ineligible observation. Delivery
hashes/clocks remain independently bound. Same identity with changed quote values
is a conflict. Update-ID gaps are not assumed to be missing quote events; u is
not a contiguous sequence certificate.

## Outcomes and failures

TP 1.5%, SL 1.0%, mirrored for direction. Selected midpoint samples alone determine
the first barrier hit; slot order is chronological because admitted windows are
disjoint. A valid single midpoint cannot touch both separated barriers. Unresolved
serialization is UNAVAILABLE rather than inventing order. Between-slot excursions
are outside the target, not interpolated or inferred.

Reasons remain TP (1), SL (0), TIMEOUT (0), UNAVAILABLE (no binary label). TIMEOUT
means **no sampled hit**, not no market hit. Label end is H; usable label availability
is lifecycle proof availability. Both must meet the split cutoff (equality allowed).

Missing/late slots, stale observations, invalid/crossed quotes, unsupported source,
missing proofs, bad clocks, conflicts, outage/drop/parser/storage failures and
provider-semantics changes fail closed. Observations with such failures during
D+..H cannot be hidden by selecting a later healthy sample. Any recorded forbidden
dependency or incomplete exposure clearance fails closed, including feature
history before D+. No backfill repair or silent lifecycle recovery is implemented.

## Before any real pilot

Implement and review actual raw-before-parse quote capture, bounded queues,
external archives, clock protection, full sampling-attempt/failure history,
manifests/seals, exposure-cleared periods and a read-only proof adapter. Feature
lineage must use evidence available by D+ and must exclude future LABEL_ONLY
anchor/path evidence. This module checks label-use declarations but cannot police
an unrelated feature builder. Collection, datasets, training and authorization
remain separately blocked. Strict all-slot admission may produce few usable labels.
