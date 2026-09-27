[CmdletBinding()]
param()
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$Data = Join-Path $Root 'data'; $PidFile = Join-Path $Data 'alfred_phase10_shadow.pid'; $StopFile = Join-Path $Data 'alfred_phase10_shadow.stop'
$ProcessId = 0
$validated = @(Get-CimInstance Win32_Process | Where-Object { ([string]$_.CommandLine).Contains('alfred_trader.phase10.service') -and ([string]$_.CommandLine).Contains($Root) })
if (Test-Path $PidFile) {
    $ProcessId=[int](Get-Content $PidFile -Raw).Trim(); $p=Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
    if ($null -ne $p -and ([string]$p.CommandLine).Contains('alfred_trader.phase10.service') -and ([string]$p.CommandLine).Contains($Root)) {
        New-Item -ItemType File -Path $StopFile -Force | Out-Null
        $deadline = (Get-Date).AddSeconds(20)
        do { Start-Sleep -Milliseconds 250; $still = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue } while ($null -ne $still -and (Get-Date) -lt $deadline)
        if ($null -ne $still) { Stop-Process -Id $ProcessId -ErrorAction Stop; Write-Host "Graceful stop timed out; stopped validated PID $ProcessId." }
        else { Write-Host "Stopped validated shadow runner PID $ProcessId gracefully." }
    } else { Write-Host 'Shadow runner PID was missing or identity validation failed; nothing stopped.' }
    Remove-Item $PidFile -Force
} else { Write-Host 'No validated shadow runner PID found; nothing stopped.' }
foreach ($extra in $validated | Where-Object { $_.ProcessId -ne $ProcessId }) {
    Stop-Process -Id $extra.ProcessId -ErrorAction SilentlyContinue
    Write-Host "Stopped additional validated shadow runner PID $($extra.ProcessId)."
}
Write-Host 'Collector was not stopped. Use stop_alfred_collector.ps1 separately after validating its status.'
