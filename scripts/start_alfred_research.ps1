[CmdletBinding()]
param([int]$IntervalSeconds = 60)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { $Python = (Get-Command python -ErrorAction Stop).Source }
$Data = Join-Path $Root 'data'; New-Item -ItemType Directory -Force $Data | Out-Null
$ShadowPid = Join-Path $Data 'alfred_phase10_shadow.pid'
$StopFile = Join-Path $Data 'alfred_phase10_shadow.stop'
$Log = Join-Path $Data 'alfred_phase10_shadow.log'

function Get-ProcessCommand([int]$Pid) {
    $p = Get-CimInstance Win32_Process -Filter "ProcessId = $Pid" -ErrorAction SilentlyContinue
    if ($null -eq $p) { return $null }; return [string]$p.CommandLine
}
function Test-ShadowHealthy {
    if (-not (Test-Path $ShadowPid)) { return $false }
    $ProcessId = [int](Get-Content $ShadowPid -Raw).Trim(); $cmd = Get-ProcessCommand $ProcessId
    return ($null -ne $cmd -and $cmd.Contains('alfred_trader.phase10.service'))
}
function Get-ShadowProcesses {
    Get-CimInstance Win32_Process | Where-Object {
        ([string]$_.CommandLine).Contains('alfred_trader.phase10.service') -and
        ([string]$_.CommandLine).Contains($Root)
    }
}

# The collector has its own durable health/lease checks. Do not start a second
# collector when the existing service is healthy.
$collectorHealthy = $false
try {
    $health = & $Python -m alfred_trader.derivatives.service_runner health --json 2>$null | ConvertFrom-Json
    $collectorHealthy = ($health.service.health_ok -eq $true -and $health.service.service_state -eq 'RUNNING' -and $health.service.collector_status -eq 'RUNNING')
} catch { $collectorHealthy = $false }
if (-not $collectorHealthy) {
    $collector = Start-Process -FilePath $Python -WorkingDirectory $Root -ArgumentList @('-m','alfred_trader.derivatives.service_runner','run') -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $Data 'alfred_collector.log') -RedirectStandardError (Join-Path $Data 'alfred_collector.error.log')
    Start-Sleep -Seconds 3
}

if (@(Get-ShadowProcesses).Count -eq 0 -and -not (Test-ShadowHealthy)) {
    if (Test-Path $StopFile) { Remove-Item $StopFile -Force }
    $proc = Start-Process -FilePath $Python -WorkingDirectory $Root -ArgumentList @('-m','alfred_trader.phase10.service','--interval-seconds',$IntervalSeconds,'--stop-file',$StopFile) -PassThru -WindowStyle Hidden -RedirectStandardOutput $Log -RedirectStandardError (Join-Path $Data 'alfred_phase10_shadow.error.log')
    Set-Content -LiteralPath $ShadowPid -Value $proc.Id -NoNewline
    Start-Sleep -Seconds 2
} elseif (-not (Test-Path $ShadowPid)) {
    $existing = @(Get-ShadowProcesses | Select-Object -First 1)
    if ($existing.Count -eq 1) { Set-Content -LiteralPath $ShadowPid -Value $existing[0].ProcessId -NoNewline }
}
& (Join-Path $PSScriptRoot 'status_alfred_research.ps1')
