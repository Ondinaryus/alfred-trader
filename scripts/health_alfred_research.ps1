[CmdletBinding()]
param()
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$oldLocation = Get-Location; Set-Location $Root
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { $Python = (Get-Command python -ErrorAction Stop).Source }
$Data = Join-Path $Root 'data'; $PidFile = Join-Path $Data 'alfred_phase10_shadow.pid'
$collector = & $Python -m alfred_trader.derivatives.service_runner health --json 2>$null | ConvertFrom-Json
$shadowHealthy = $false; $shadowPid = $null
if (Test-Path $PidFile) { $shadowPid = [int](Get-Content $PidFile -Raw).Trim(); $p=Get-CimInstance Win32_Process -Filter "ProcessId = $shadowPid" -ErrorAction SilentlyContinue; $shadowHealthy=($null -ne $p -and ([string]$p.CommandLine).Contains('alfred_trader.phase10.service')) }
$e = & $Python -c "from alfred_trader.phase10 import EvidenceStore; from alfred_trader.phase9 import ShadowStore; s=EvidenceStore('data/phase10_shadow_evidence.sqlite3'); h=s.health(); print((h.state if h else 'UNKNOWN')+'|'+str(s.outcome_count())+'|'+str(len(s.windows()))+'|'+str(ShadowStore('data/phase9_shadow.sqlite3').trace_count()))"
$parts=$e.Trim().Split('|')
$ok=($collector.service.health_ok -eq $true -and $collector.service.service_state -eq 'RUNNING' -and $collector.service.collector_status -eq 'RUNNING' -and $shadowHealthy -and $parts[0] -eq 'RUNNING')
[pscustomobject]@{ Healthy=$ok; CollectorHealthy=$collector.service.health_ok; CollectorStatus=$collector.service.collector_status; ServiceState=$collector.service.service_state; ShadowProcessHealthy=$shadowHealthy; ShadowHealth=$parts[0]; DecisionTraces=[int]$parts[3]; Outcomes=[int]$parts[1]; FrozenWindows=[int]$parts[2]; ShadowPid=$shadowPid; CollectorRestarts=$collector.service.restart_count; CollectorCrashes=$collector.service.crash_count } | Format-List
if (-not $ok) { exit 1 }
Set-Location $oldLocation
