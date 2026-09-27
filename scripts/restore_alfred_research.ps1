[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$BackupPath, [Parameter(Mandatory=$true)][string]$Destination, [switch]$ConfirmRestore)
Set-StrictMode -Version Latest; $ErrorActionPreference = 'Stop'
$Root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')); $Python=Join-Path $Root '.venv\Scripts\python.exe'; if (-not (Test-Path $Python)) {$Python=(Get-Command python -ErrorAction Stop).Source}
if (-not $ConfirmRestore) { throw 'Restore refused. Re-run with -ConfirmRestore and an isolated empty destination.' }
Push-Location $Root; try { & $Python -m alfred_trader.research_backup restore --backup ([System.IO.Path]::GetFullPath($BackupPath)) --destination ([System.IO.Path]::GetFullPath($Destination)) --root $Root --confirm; exit $LASTEXITCODE } finally { Pop-Location }
