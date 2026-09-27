# Windows Research Operations

These helpers keep the existing Phase 4 derivatives collector and Phase 10
public-data shadow/evidence runner together. They do not enable trading and do
not modify thresholds, models, risk rules, or the frozen evidence window.

From the repository root:

```powershell
.\scripts\start_alfred_research.ps1
.\scripts\status_alfred_research.ps1
.\scripts\health_alfred_research.ps1
.\scripts\stop_alfred_research.ps1
```

The start helper only starts the collector when its durable health says it is
not already `RUNNING/RUNNING`, and only starts the shadow service when its PID
and command-line identity are not already valid. Stop validates the shadow PID
before stopping it; the collector has a separate graceful stop helper.

## Keep Windows awake

For a plugged-in collection machine, open **Settings → System → Power & battery
→ Screen and sleep** and set plugged-in sleep to **Never**, or use an approved
organization power plan. Keep the machine on reliable power and network. Do not
disable security controls.

## Optional startup with Task Scheduler

Do not run Task Scheduler setup from this repository automatically. Manually
create a task that runs `powershell.exe` with:

```text
-NoProfile -ExecutionPolicy Bypass -File C:\path\to\alfred-trader\scripts\start_alfred_research.ps1
```

Choose **At log on** or an approved startup trigger, use the repository path as
the working directory where supported, and select **Run only when user is
logged on** unless your organization explicitly approves another policy.

## Verify after startup

Run `status_alfred_research.ps1` for both heartbeats, collector counters,
DecisionTrace/outcome totals, and the frozen-window count. Run
`health_alfred_research.ps1`; it exits non-zero unless both services and their
validated identities are healthy.
