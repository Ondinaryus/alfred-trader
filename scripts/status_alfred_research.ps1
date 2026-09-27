[CmdletBinding()]
param()
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$oldLocation = Get-Location; Set-Location $Root
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { $Python = (Get-Command python -ErrorAction Stop).Source }
$Data = Join-Path $Root 'data'; $PidFile = Join-Path $Data 'alfred_phase10_shadow.pid'
Write-Host '=== ALFRED RESEARCH OPERATIONS ==='
& (Join-Path $PSScriptRoot 'status_alfred_collector.ps1')
Write-Host 'SHADOW RUNNER'
$shadowProcesses = @(Get-CimInstance Win32_Process | Where-Object { ([string]$_.CommandLine).Contains('alfred_trader.phase10.service') -and ([string]$_.CommandLine).Contains($Root) })
Write-Host "Validated matching processes: $($shadowProcesses.Count)"
if (Test-Path $PidFile) {
    $ProcessId = [int](Get-Content $PidFile -Raw).Trim(); $p = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
    if ($null -ne $p -and ([string]$p.CommandLine).Contains('alfred_trader.phase10.service')) { Write-Host "Process: RUNNING (PID $ProcessId)" } else { Write-Host 'Process: NOT RUNNING or identity mismatch' }
} else { Write-Host 'Process: NOT RUNNING (no validated PID)' }
& $Python -c "from alfred_trader.phase10 import EvidenceStore; s=EvidenceStore('data/phase10_shadow_evidence.sqlite3'); h=s.health(); print('Health:', h.state if h else 'UNKNOWN'); print('Heartbeat:', h.last_heartbeat.isoformat() if h else 'UNKNOWN'); print('DecisionTrace total:', __import__('alfred_trader.phase9',fromlist=['ShadowStore']).ShadowStore('data/phase9_shadow.sqlite3').trace_count()); print('Outcome total:', s.outcome_count()); print('Frozen windows:', len(s.windows()))"
Set-Location $oldLocation
