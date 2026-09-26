# Phase 4D — Always-On Collector Operations

Phase 4D supervises the existing Phase 4C public derivatives collector for
months-long operation. It improves process reliability and observability; it
does not change market-data meaning, retrain a model, start Phase 5, or grant
trading authority.

```text
HOST
  ↓
SERVICE RUNNER
  ↓
BOUNDED-RESTART SUPERVISOR
  ↓
PHASE 4C DERIVATIVES COLLECTOR
  ↓
HEARTBEAT / WATCHDOG / ARCHIVE / HEALTH / ALERTS
```

## Safety boundary

- Collection still uses unauthenticated Binance USD-M public REST and
  market-data WebSocket endpoints only.
- There is no account, order, position, margin-action, withdrawal, API-key, or
  real-money endpoint.
- The runner does not train or promote Entry/Exit models and cannot change the
  Protected Constitution.
- Streamlit reads durable status. Opening it never starts or stops collection.
- `E-P4B-0001` remains `PLANNED`, `DATA_ACCUMULATING`, and
  `training_permitted=false`.

## Commands

Run these from the repository root after installing `requirements.txt`:

```powershell
# Supervised foreground service
python -m alfred_trader.derivatives.service_runner run

# Process and archive summary
python -m alfred_trader.derivatives.service_runner status

# BTC/ETH/SOL source-specific health
python -m alfred_trader.derivatives.service_runner health

# Environment, storage and public-network checks
python -m alfred_trader.derivatives.service_runner self-test

# Identity-bound cooperative stop request
python -m alfred_trader.derivatives.service_runner stop
```

`status`, `health`, and `self-test` also accept `--json`. Repository-relative
Windows wrappers are available:

```powershell
.\scripts\start_alfred_collector.ps1
.\scripts\status_alfred_collector.ps1
.\scripts\health_alfred_collector.ps1
.\scripts\stop_alfred_collector.ps1
```

The wrappers resolve the repository from `$PSScriptRoot`, prefer its
`.venv\Scripts\python.exe`, and otherwise use `python` from `PATH`. They do not
contain a user-specific path, create a scheduled task, or kill a process.

## Service state and safe stopping

The operational database persists `STOPPED`, `STARTING`, `RUNNING`, `DEGRADED`,
`RESTARTING`, `FAILED`, and `STOPPING`, together with service and collector
instance IDs, PID, start/state-change times, restart/crash counts, last exit and
failure, heartbeat, and telemetry.

The PID is diagnostic evidence, not authority to terminate a process. A stop
request is accepted only for the persisted `service_instance_id`, PID, and
start-time identity. The runner consumes that request cooperatively and lets the
collector stop ingress, flush the current bounded batch, checkpoint, close
sockets/databases, write final state, and release its Phase 4C lease. It never
uses a bare PID to kill an unrelated Python process.

The original single-owner collector lease remains authoritative. Starting a
second runner cannot create a second active writer when a fresh service
heartbeat or matching collector lease exists.

## Restart policy

Recoverable collector failures use bounded exponential backoff. Defaults are:

| Setting | Default |
|---|---:|
| Restarts per window | 5 |
| Restart window | 30 minutes |
| Initial delay | 2 seconds |
| Maximum delay | 60 seconds |
| Stable runtime reset | 900 seconds |

The delay doubles until the maximum. A stable run clears the recent restart
window. Exceeding the threshold persists `FAILED` and creates a critical
`COLLECTOR_FAILED` alert instead of entering an infinite crash loop.

Configuration is read from:

```text
ALFRED_MAX_RESTARTS_PER_WINDOW
ALFRED_RESTART_WINDOW_MINUTES
ALFRED_INITIAL_RESTART_DELAY_SECONDS
ALFRED_MAXIMUM_RESTART_DELAY_SECONDS
ALFRED_STABLE_RUNTIME_RESET_SECONDS
```

## Offline gaps and honest recovery

At startup, a sufficiently old prior heartbeat is classified as
`HOST_OFFLINE`. The collector creates source-specific gaps over the unobserved
interval and applies the Phase 4C recovery contract:

| Source | Recovery behavior |
|---|---|
| Open interest, taker flow, global positioning | Recover only within public retention and persist any clipped remainder |
| Funding, completed mark/index bars | Recover from public historical endpoints without exposing future realized funding to decisions |
| Aggregate trades | Recover only where public aggregate-trade retention and exact IDs prove coverage |
| Liquidation `forceOrder` | Historically unrecoverable; preserve the gap |
| Order-book diffs | Historically unrecoverable; rebuild only a new current book from snapshot plus contiguous diffs |

A reconnect proves connectivity, not recovery of missed events. No OHLC,
order-book, CVD, liquidation, or WebSocket history is fabricated.

### Laptop sleep and power-off warning

A sleeping or powered-off laptop cannot receive live order-book, liquidation,
or aggregate-trade messages. Windows Task Scheduler cannot run through sleep.
On resume, ALFRED records the missing interval, recovers only what Binance
public retention honestly permits, and leaves the remainder unresolved or
unrecoverable. Continuous high-frequency evidence requires an awake, connected
host; a continuously running VM is an operational option, not part of this
repository.

## Disk, buffering and logs

The default warning threshold is 10 GB free and the critical minimum is 2 GB:

```text
ALFRED_WARNING_FREE_DISK_GB
ALFRED_MINIMUM_FREE_DISK_GB
```

A warning raises `DISK_LOW`. Critical free space requests a controlled stop
rather than risking corrupt writes. ALFRED never auto-deletes raw research
data. Status reports archive bytes and, once enough daily samples exist,
observed bytes/day plus projected GB for 30 and 90 days.

High-volume ingestion remains bounded by Phase 4C queue and batch limits. A
drop increments telemetry and creates explicit `DATA_LOSS`/gap evidence; memory
is not allowed to grow without bound. Operational logs default to
`logs/alfred-derivatives-service.jsonl`, rotate at 10 MiB, and retain 14 backup
files. Market ticks are not logged individually.

## Alerts

Typed alerts have `INFO`, `WARNING`, `ERROR` compatibility, and `CRITICAL`
severity. Required operational families include collector lifecycle, stale or
disconnected sources, invalid/resync-failed books, unresolved gaps, archive or
fingerprint failures, disk pressure, data loss, and degraded readiness.

Every emitted local alert is sanitized and remains visible in the operational
database and UI. Durable `alert_key` state records first/last seen, last sent,
occurrence count, cooldown, severity, and open/recovered status. Repeats inside
the cooldown are counted but not resent. Escalation, recovery, and a newly
reopened incident bypass ordinary suppression.

An optional generic webhook is enabled only when the operator supplies:

```text
ALFRED_ALERT_WEBHOOK_URL
```

No URL is committed. If absent, collection continues locally. Webhook payloads
contain sanitized timestamp, severity, event, component, symbol, message and
health context. Delivery failure is isolated from collection and never logs
the webhook URL or credential-like content.

## Self-test

`self-test` checks Python 3.11+, archive write access, operations SQLite
integrity/schema, collector lease state, persisted fingerprint failures, disk
capacity, Binance's fixed public REST ping, and a public market-data WebSocket
handshake. It starts no collector, submits no trade, and uses no authenticated
Binance access. A network failure is reported rather than replaced with demo
data.

## Daily evidence and dual readiness gates

Daily operational summaries persist service uptime, restarts/crashes, events
received/written/dropped, bytes written/archive size, REST failures, WebSocket
reconnects, order-book resyncs, warning/critical alerts, and unresolved gaps.
They complement—not replace—Phase 4C per-source coverage summaries.

`collector-reliability-v1` asks whether the collection process can be trusted.
Its frozen dimensions are service uptime, storage and fingerprint integrity,
critical gaps/alerts, and expected stream health. Phase 4C
`derivatives-readiness-v2-source-cadence` separately asks whether enough usable
point-in-time data exists. Any future derivatives-ML experiment must pass both:

```text
collector-reliability-v1: PASS
AND
derivatives-readiness-v2-source-cadence: PASS
```

A passing pair is evidence only. It does not itself start training, open an
untouched test, create a candidate, or grant promotion. Evolution may append an
idempotent factual infrastructure observation (restart count, offline gap,
resync rate, or storage projection) but cannot take model, risk, leverage, or
trading action.

## Manual Windows Task Scheduler setup

Phase 4D does **not** install or change a scheduled task. To configure one
manually:

1. Open **Task Scheduler** and choose **Create Task**.
2. Use a descriptive name such as `ALFRED Derivatives Collector` and select a
   normal account with write access to this repository's `data` and `logs`.
3. Add an **At log on** trigger. **At startup** is also possible only if the
   chosen account, repository drive, Python environment, and network are
   available then. A short startup delay is prudent.
4. Add an action:
   - Program: `powershell.exe`
   - Arguments: `-NoProfile -ExecutionPolicy Bypass -File "<repository>\scripts\start_alfred_collector.ps1"`
   - Start in: the repository root
5. In **Settings**, choose **Do not start a new instance**. The ALFRED service
   identity and collector lease provide a second fail-closed duplicate guard.
6. Task Scheduler's optional restart-after-failure can restart the wrapper,
   while ALFRED's own bounded restart policy prevents collector crash loops.
   Keep the OS retry count bounded too.
7. Save the task manually, run it once, then verify:

```powershell
.\scripts\status_alfred_collector.ps1
.\scripts\health_alfred_collector.ps1
```

8. Stop through `.\scripts\stop_alfred_collector.ps1` and confirm `STOPPED`.

Never place exchange credentials or a webhook URL in Task Scheduler arguments.
Use the process environment or an operator-managed secret facility for the
optional webhook.

## Known limitations

- Reliability cannot exceed the host, network, disk, Binance public-source
  availability, or source retention.
- The supervisor is a local foreground Python process. Task Scheduler or a
  separate host process manager must launch it after reboot; this repository
  does not install an OS service.
- A hard power loss can lose the current uncommitted bounded batch; the interval
  becomes explicit gap evidence after restart.
- WebSocket order-book/liquidation history cannot be reconstructed.
- Archive growth projection needs multiple daily observations and is not a
  guaranteed capacity forecast.
- The generic webhook provides best-effort notification, not durable remote
  delivery or paging acknowledgement.
- Phase 5, derivatives ML training, Phase 3 retraining, automatic Evolution
  promotion, shadow deployment, and real-money trading remain disabled.

Phase 4C's immutable archive, canonical index, daily seals, fingerprints,
schema versions, gaps, and readiness evidence are preserved. Phase 4D adds
operational evidence; it does not rewrite prior raw partitions or the `v0.4c`
release.
