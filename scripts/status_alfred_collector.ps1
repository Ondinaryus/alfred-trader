[CmdletBinding()]
param(
    [switch]$Json,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$RunnerArguments = @()
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RepositoryRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$Python = Join-Path $RepositoryRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    $PythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $PythonCommand) {
        throw 'Python was not found in the repository .venv or on PATH.'
    }
    $Python = $PythonCommand.Source
}

$Arguments = @('-m', 'alfred_trader.derivatives.service_runner', 'status')
if ($Json) {
    $Arguments += '--json'
}
$Arguments += $RunnerArguments

$ExitCode = 1
Push-Location -LiteralPath $RepositoryRoot
try {
    & $Python @Arguments
    $ExitCode = $LASTEXITCODE
}
finally {
    Pop-Location
}
exit $ExitCode
