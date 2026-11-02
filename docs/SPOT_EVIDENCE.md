# Prospective spot evidence v1 (Step 5E)

Infrastructure only: no production collector, network implementation, downloads,
Entry datasets/features/labels, training permission, model fitting or promotion.
Legacy `data/alfred_historical.sqlite3` remains research-only. Phase 9/10 and
futures archives are unchanged.

## Boundaries and contracts

`alfred_trader/spot/` accepts already captured **bytes**, never an endpoint to
connect to. `CapturedMessageTransport` defines an injection interface only.
The offline parser supports Binance spot 15m kline envelopes with explicit
boolean provider closed flag `k.x`. No dependency changes are required. Supported
source identity is `binance_public_spot`, exchange BINANCE, SPOT market, WebSocket
transport and the explicit `stream.binance.com/ws/<symbol>@kline_15m` path; other
markets/endpoints fail closed. This is parser configuration, not confirmation of
current endpoint service availability.

`CaptureContext`, `RawSpotMessage`, `ParsedSpotCandle` and `SpotObservation` are
immutable contracts. They bind source/endpoint/session/local sequence, collector/
parser versions, candle/event clocks, receipt, durable raw storage, validation,
verified availability, exact raw bytes/hash and canonical decimal OHLCV/hash.
Provider trade/update fields are preserved when supplied; they are **not** a
guaranteed message sequence. Missing event time stays absent. Local sequences
are collector identifiers, not fabricated provider guarantees.

## Explicit external store

`SpotEvidenceStore(absolute_external_path)` rejects relative, repository and
symlink/reparse-traversing paths and refuses existing unrelated databases. There
is no default path. Tables: `raw_messages`, `candle_versions`, `observation_links`,
`gaps`, `revisions`, `collector_checkpoints`, `archive_manifests`, `seals`.
`raw_storage_receipts` additionally records post-commit durability acknowledgments,
including for malformed messages, without updating the original raw record.
SQLite synchronous FULL transactions and UPDATE/DELETE rejection triggers protect
ordinary append-only use. An administrator can bypass triggers: hashes are
tamper detection, not an OS identity/access-control boundary.

Raw bytes are committed **before decoding or parsing**, including malformed or
wrong-source messages. A post-commit clock reading records durable **raw** storage.
Parsed records/observation links commit separately. A crash between transactions
leaves raw-only evidence; replay can append the missing observation, with a later
conservative availability time. There is no cross-transaction atomicity claim.

Identical capture replay is idempotent. New local observations of identical candle
content reference the same version and preserve its first verified live availability.
Sequence reuse with different raw bytes preserves both and appends a conflict.
Changing parsed content appends a version/revision; conflicting final versions
make as-of evidence ineligible once that conflict is observed. A source-issued
FINAL is an observed declaration, not a guarantee against all later revisions.

## Clocks, finality and provenance

Source event time is preserved separately from receipt/storage/validation.
Healthy measured clock metadata and nonnegative uncertainty are required for
verified availability, calculated as validation time plus uncertainty, after
the durable raw commit. Clock reversal rejects parsed admission while preserving
raw evidence. Unknown/unhealthy clocks or final receipt whose lower bound precedes
candle close cannot establish availability. Provider finality is required separately;
wall-clock passage alone never creates FINAL.

`OBSERVED_LIVE` means the capture producer explicitly attests live observation.
`RETROSPECTIVE_UNATTESTED` covers backfill/retrospective evidence and never becomes
eligible historical live evidence merely through candle/event timestamps. Producers
must label acquisition truthfully: this offline interface cannot authenticate the
producer or independently distinguish a forged live claim. No historical importer
or automatic provenance upgrade exists.

## Gaps and restart

Successive observed-live final bars detect interior 15m grid holes. `audit_grid`
records missing finals in an explicitly requested completed-bar interval, including
tails. It must only be called for elapsed coverage, not future scheduled bars.
`record_gap` records disconnect evidence; `restart` requires a durable previous
checkpoint and appends an outage marker. Checkpoints are immutable, observation-
bound, idempotent and cannot move backward. No process or recovery feed starts.

Backfill never deletes/resolves an outage; gap intersections remain ineligible.
Gap/revision observation times prevent later discoveries from silently changing
historical as-of answers. Availability queries select observed versions only,
check finality/clocks/provenance/gaps/conflicts, and do not generate research rows.

## Manifests, seals and read-only adapter

`seal()` creates a deterministic inventory of all current raw/parsed/observation/
gap/revision/checkpoint IDs and hashes, symbol/range and coverage counts. Versions
and clocks are bound through included records. Identical membership returns the
same seal; additions produce a new manifest/seal, preserving previous inventories.
Seals do not claim full coverage or repair invalid records. `verify()` checks record
hashes, raw/parsed linkage, clocks, provenance and old sealed membership.

`evolution/spot_provenance.py` uses read-only SQLite snapshots. It exposes as-of
evidence classification, availability and rejection reasons only. It cannot load
or upgrade the legacy cache and cannot generate features, labels or datasets.
It does **not** perform forbidden-window clearance: a future dataset adapter must
bind the full exposure register, including frozen Window 2, before eligibility
for training can be considered.

## Remaining limitations

No live collection is started or supplied. Clock health, local sequence integrity,
producer truthfulness and protected filesystem ownership require governed deployment.
No retention/compaction, transport authentication, automatic gap resolution, revision
adjudication or Entry proof adapter exists. Known missing/ambiguous evidence fails
closed. The candle-close versus final-receipt mismatch for `entry-triple-barrier-v1`
remains unresolved; capturing evidence does not authorize changing that label.

Tests use synthetic bytes/temp stores, block socket creation, check replay/conflicts,
raw-before-parser persistence, clocks, finality, crashes, gaps, seals, tampering and
read-only as-of behavior. The repository database hash guard remains enabled.
