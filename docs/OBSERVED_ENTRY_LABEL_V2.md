# Observed Entry label v2 — contracts only (Step 5G)

`alfred_trader/ml/observed_entry_labels.py` supplies immutable contracts and a pure
deterministic evaluator. It does not collect, load evidence from a store, create
datasets/features, fit models, authorize execution or register candidates.

## Isolation

- `entry-triple-barrier-v1`: **VALID_ONLY_FOR_NOMINAL_CLOSE_SIMULATION**.
  Existing code, golden tests, artifacts and fingerprints remain unchanged.
- `entry-triple-barrier-observed-v2`: observed-live, latency-aware reference-price
  target. Separate module, version, request/result fingerprints and evidence.
  No current fitter or dataset builder is wired to v2.

## Decision and anchor

`ObservedEntryRequest` binds decision time D, `DecisionClock` health, uncertainty
and proof fingerprint, direction LONG/SHORT, source/symbol, expected anchor
fingerprint and split cutoff. `ObservedAnchor` binds the exact observed price,
source/evidence identity, raw artifact fingerprint, event/receipt/durable/verified
availability times, provenance and clock proof.

A is the anchor's verified availability time, not an assumed fill time or candle
close. It must be at or after D's upper uncertainty bound. The anchor event's lower
time bound must also be at or after that decision bound; a stale pre-D observation
delivered later does not qualify. Receipt/durability/availability ordering is
checked. Anchor availability includes the receipt uncertainty margin. Missing,
retrospective, mismatched, unhealthy or unavailable anchors fail closed.

`A == D` is allowed with zero residual uncertainty and valid event/receipt proofs;
otherwise the explicit margins require a later anchor. If D already denotes a
conservative upper bound, zero **residual** uncertainty needs independent proof,
not an invented zero. Times from different clocks must be normalized and bounded
by the supplying adapter before admission; nominal UTC formatting alone is not
clock synchronization.

The anchor is explicitly `OBSERVED_REFERENCE_NOT_GUARANTEED_FILL`. This contract
does not assert executability, quote depth, liquidity or a guaranteed fill. It
never treats a future bar open as known at D. A C0-close-valued price qualifies
only if independently observed post-D under the same anchor rules.

## Path and coverage

`PathEvidence` supports point trades/quotes and immutable low/high intervals.
It binds source/symbol, occurrence interval, receipt/durability/availability,
raw evidence hash, clock health/uncertainty and `LABEL_ONLY` use. Point evidence
has exactly one time/price. Interval extrema alone cannot supply internal order.
An optional point sequence index requires an explicit common ordering-proof hash;
it is not an invented provider guarantee.

`PathCoverage` binds the exact ordered selected evidence fingerprints, source,
symbol, A-to-horizon range, immutable manifest fingerprint, coverage-rule version,
complete flag, gaps/conflicts, availability and provenance. Evidence hashes are
sorted deterministically by start/end/evidence ID, independently of input order.
The evaluator requires complete coverage through the horizon **even after an
early hit**. Coverage availability cannot precede its members' availability.

Coverage is an explicit externally supplied proof assertion. Hashes identify
content; they do not establish stream completeness or authenticate assertions.
The evaluator cannot check raw files, provider sequence semantics, external seals
or the absence of unreported gaps. A separately reviewed granular-evidence adapter
must verify those proofs before production use. A row count or `complete=True`
from an untrusted producer is not a research-ready proof.

## Fixed target and boundaries

- TP: 1.5%; SL: 1.0%, mirrored for LONG and SHORT.
- Horizon: **180 minutes from A**, not exchange-aligned C1–C12.
- Evaluation interval: **(A, A + 180 minutes]**.
- Points at/before A are ignored; points at the horizon are included; points
  beyond it are ignored. Required path membership excludes ignored points.
- An interval spanning A or the horizon is unsliceable: UNAVAILABLE. An inclusive
  interval starting exactly at A is also rejected; it could include pre-entry
  movement. Providers must supply a genuine post-A suffix, not relabel old extrema.
- Clock uncertainty crossing either boundary fails closed. Overlapping uncertainty
  ranges are grouped conservatively; unknown clocks never establish eligibility.
- Future complete exchange candles may be supplied only with independently proven
  full-path coverage. Final-candle-only data cannot cover a partial first interval.

Chronologically separated observations use actual order. Equal-time point evidence
uses sequence order only with a shared proof and unique indices. Overlapping
intervals or unordered simultaneous events are grouped; if both barriers are
proven but order is ambiguous, **SL wins**. No sub-candle path is fabricated.
Decimal prices and exact rational barriers avoid caller precision-dependent results.

`ObservedEntryLabel` retains the request and coverage/path bindings. Reasons are
TP (binary 1), SL (0), TIMEOUT (0), UNAVAILABLE (no target). SL and TIMEOUT are never
semantically erased. `label_end` is always the horizon for an anchored request,
including early hits; `label_available_at` for usable labels is the maximum required
path/coverage availability. Both end and availability must be at/before split
cutoff; equality is allowed. Unavailable results expose rejection reasons and no
usable label availability. No partial target is returned from a gapped path.

## Train/serve and remaining prerequisites

Inference uses only independently proven feature evidence available at D. Anchor
acquisition at A and post-A outcomes are label/execution-side evidence, never
features for that decision. The module generates no features and cannot police
an unrelated feature builder; a future dataset adapter must enforce lineage and
train/serve replay equivalence. v1 training cannot silently be relabelled as v2.

Real v2 evidence still requires a governed granular trade/quote/observation source,
durable raw capture, synchronized clock bounds, trustworthy coverage and ordering
proofs, conflict/gap checks, exposure-cleared periods and frozen split/lineage
validation. Reference-price targets do not model fees, spread, slippage or guaranteed
execution. Training/authorization/runtime gates remain separately blocked.

Tests use synthetic in-memory evidence only, cover timing/order/coverage/cutoffs,
clock uncertainty, mirrored directions and fingerprints, and run alongside unchanged
v1 dataset/golden behavior. No production evidence is generated.
