[CmdletBinding()]
param([string]$Destination = '', [int]$Retain = 0)
Set-StrictMode -Version Latest; $ErrorActionPreference = 'Stop'
$Root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$Python = Join-Path $Root '.venv\Scripts\python.exe'; if (-not (Test-Path $Python)) { $Python=(Get-Command python -ErrorAction Stop).Source }
if ([string]::IsNullOrWhiteSpace($Destination)) { $Destination = Join-Path $Root 'backups' }
Push-Location $Root; try { & $Python -m alfred_trader.research_backup backup --root $Root --destination ([System.IO.Path]::GetFullPath($Destination)) --retain $Retain; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE } } finally { Pop-Location }
