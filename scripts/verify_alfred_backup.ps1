[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$BackupPath)
Set-StrictMode -Version Latest; $ErrorActionPreference = 'Stop'
$Root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')); $Python=Join-Path $Root '.venv\Scripts\python.exe'; if (-not (Test-Path $Python)) {$Python=(Get-Command python -ErrorAction Stop).Source}
Push-Location $Root; try { & $Python -m alfred_trader.research_backup verify --backup ([System.IO.Path]::GetFullPath($BackupPath)); exit $LASTEXITCODE } finally { Pop-Location }
