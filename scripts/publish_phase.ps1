[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^v[0-9]+\.[0-9]+[a-z]?(?:[-.][0-9A-Za-z][0-9A-Za-z.-]*)?$')]
    [string] $Version,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^Phase [0-9]+[A-Za-z]?(?:\.[0-9]+)? - [^\r\n]{3,100}$')]
    [string] $Phase,

    [switch] $Resume
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

function Stop-Publication {
    param([Parameter(Mandatory = $true)][string] $Message)
    throw "PUBLICATION BLOCKED: $Message"
}

function Invoke-NativeChecked {
    param(
        [Parameter(Mandatory = $true)][string] $Executable,
        [Parameter()][string[]] $Arguments = @(),
        [Parameter(Mandatory = $true)][string] $Description
    )
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        Stop-Publication "$Description failed with exit code $LASTEXITCODE."
    }
}

function Test-GitRefExists {
    param([Parameter(Mandatory = $true)][string] $Ref)
    & git show-ref --verify --quiet $Ref
    return $LASTEXITCODE -eq 0
}

function Get-PrivateGitHubRepositoryWithCredentialManager {
    param(
        [Parameter(Mandatory = $true)][string] $Slug,
        [Parameter(Mandatory = $true)][string] $CredentialPath
    )

    # Call GCM directly so URL-scoped or chained credential helpers cannot
    # supply a different secret. Honor Git's useHttpPath setting and preserve
    # the exact remote path when repository-scoped credentials are enabled.
    $CredentialUrl = "https://github.com/$CredentialPath"
    $UseHttpPathText = & git config `
        --type=bool `
        --get-urlmatch credential.useHttpPath `
        $CredentialUrl 2>$null
    $UseHttpPathStatus = $LASTEXITCODE
    if ($UseHttpPathStatus -notin @(0, 1)) {
        Stop-Publication 'Git credential path configuration could not be resolved.'
    }
    $UseHttpPath = (
        $UseHttpPathStatus -eq 0 -and
        ([string]$UseHttpPathText).Trim() -eq 'true'
    )

    # Both switches prevent authentication UI. The secret remains in process
    # memory and is never logged or placed on a child-process command line.
    $PreviousGcmInteractive = [Environment]::GetEnvironmentVariable(
        'GCM_INTERACTIVE',
        [EnvironmentVariableTarget]::Process
    )
    $PreviousGitTerminalPrompt = [Environment]::GetEnvironmentVariable(
        'GIT_TERMINAL_PROMPT',
        [EnvironmentVariableTarget]::Process
    )
    try {
        [Environment]::SetEnvironmentVariable(
            'GCM_INTERACTIVE',
            'Never',
            [EnvironmentVariableTarget]::Process
        )
        [Environment]::SetEnvironmentVariable(
            'GIT_TERMINAL_PROMPT',
            '0',
            [EnvironmentVariableTarget]::Process
        )
        $CredentialInput = [System.Collections.Generic.List[string]]::new()
        $CredentialInput.Add('protocol=https')
        $CredentialInput.Add('host=github.com')
        if ($UseHttpPath) {
            $CredentialInput.Add("path=$CredentialPath")
        }
        $CredentialInput.Add('')
        $CredentialLines = $CredentialInput.ToArray() |
            & git credential-manager get --no-ui 2>$null
        $CredentialStatus = $LASTEXITCODE
    }
    finally {
        [Environment]::SetEnvironmentVariable(
            'GCM_INTERACTIVE',
            $PreviousGcmInteractive,
            [EnvironmentVariableTarget]::Process
        )
        [Environment]::SetEnvironmentVariable(
            'GIT_TERMINAL_PROMPT',
            $PreviousGitTerminalPrompt,
            [EnvironmentVariableTarget]::Process
        )
    }

    $Credential = @{}
    foreach ($Line in $CredentialLines) {
        if ($Line -match '=') {
            $Pair = $Line.Split('=', 2)
            $Credential[$Pair[0]] = $Pair[1]
        }
    }
    $Client = $null
    $Request = $null
    $Response = $null
    $ResponseBody = $null
    $Metadata = $null
    $FailureMessage = $null
    $ErrorCountBeforeSecretWork = $Error.Count
    try {
        if ($CredentialStatus -ne 0) {
            $FailureMessage = 'Git Credential Manager authentication is unavailable.'
        }
        elseif (-not $Credential.ContainsKey('password')) {
            $FailureMessage = 'Git Credential Manager returned no GitHub credential.'
        }

        if ($null -eq $FailureMessage) {
            # PowerShell REST cmdlets can reveal Authorization headers under
            # -Debug and retain them in error history. Use HttpClient
            # directly, handle non-success responses without throwing, and
            # remove the header before any objects are disposed.
            try {
                Add-Type -AssemblyName System.Net.Http -ErrorAction Stop
                $Client = [System.Net.Http.HttpClient]::new()
                $Request = [System.Net.Http.HttpRequestMessage]::new(
                    [System.Net.Http.HttpMethod]::Get,
                    "https://api.github.com/repos/$Slug"
                )
                $Request.Headers.Authorization =
                    [System.Net.Http.Headers.AuthenticationHeaderValue]::new(
                        'Bearer',
                        [string]$Credential['password']
                    )
                [void]$Request.Headers.Accept.ParseAdd('application/vnd.github+json')
                [void]$Request.Headers.Add('X-GitHub-Api-Version', '2022-11-28')
                [void]$Request.Headers.UserAgent.ParseAdd('ALFRED-Trader-Controlled-Publisher')
                $Response = $Client.SendAsync($Request).GetAwaiter().GetResult()
                if (-not $Response.IsSuccessStatusCode) {
                    $FailureMessage = 'GitHub repository metadata could not be verified through Git Credential Manager.'
                }
                else {
                    $ResponseBody = $Response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
                    $Metadata = $ResponseBody | ConvertFrom-Json
                }
            }
            catch {
                $FailureMessage = 'GitHub repository metadata could not be verified through Git Credential Manager.'
            }
        }
    }
    finally {
        if ($null -ne $Request) {
            [void]$Request.Headers.Remove('Authorization')
            $Request.Dispose()
        }
        if ($null -ne $Response) {
            $Response.Dispose()
        }
        if ($null -ne $Client) {
            $Client.Dispose()
        }
        $Credential.Clear()
        $CredentialLines = $null
        $ResponseBody = $null
        $Response = $null
        while ($Error.Count -gt $ErrorCountBeforeSecretWork) {
            $Error.RemoveAt(0)
        }
    }

    if ($null -ne $FailureMessage) {
        Stop-Publication $FailureMessage
    }
    return [pscustomobject]@{
        nameWithOwner = [string]$Metadata.full_name
        url = [string]$Metadata.html_url
        visibility = ([string]$Metadata.visibility).ToUpperInvariant()
    }
}

$ScriptDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$ExpectedRoot = [System.IO.Path]::GetFullPath((Join-Path $ScriptDirectory '..'))
if ($Phase -match '[\x00-\x1F\x7F]') {
    Stop-Publication 'Phase contains a control character.'
}
& git check-ref-format "refs/tags/$Version" *> $null
if ($LASTEXITCODE -ne 0) {
    Stop-Publication "Version is not a valid Git tag name: $Version"
}

& git rev-parse --show-toplevel *> $null
if ($LASTEXITCODE -ne 0) {
    Stop-Publication 'Run this command inside the initialized ALFRED Trader Git repository.'
}
$RepositoryRoot = (& git rev-parse --show-toplevel).Trim()
if ($LASTEXITCODE -ne 0) {
    Stop-Publication 'Unable to resolve the Git repository root.'
}
if ([System.IO.Path]::GetFullPath($RepositoryRoot) -ne $ExpectedRoot) {
    Stop-Publication 'The script is not located in the Git repository it would publish.'
}
Set-Location -LiteralPath $RepositoryRoot

$Branch = (& git branch --show-current).Trim()
if ($LASTEXITCODE -ne 0 -or $Branch -ne 'main') {
    Stop-Publication "Publication is allowed only from main; current branch is '$Branch'."
}
foreach ($StateFile in @('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD')) {
    & git rev-parse --verify --quiet $StateFile *> $null
    if ($LASTEXITCODE -eq 0) {
        Stop-Publication "Git operation $StateFile is in progress."
    }
}

$OriginUrl = (& git remote get-url origin).Trim()
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($OriginUrl)) {
    Stop-Publication 'The origin remote is missing.'
}
if ($OriginUrl -notmatch '^(?:https://github\.com/|git@github\.com:)[^/]+/alfred-trader(?:\.git)?$') {
    Stop-Publication 'origin must be the GitHub repository named alfred-trader.'
}
$RemoteSlug = $OriginUrl -replace '^https://github\.com/', ''
$RemoteSlug = $RemoteSlug -replace '^git@github\.com:', ''
$RemoteCredentialPath = $RemoteSlug
$RemoteSlug = $RemoteSlug -replace '\.git$', ''

$Repository = $null
$GhCommand = Get-Command gh -ErrorAction SilentlyContinue
if ($null -ne $GhCommand) {
    & gh auth status --hostname github.com *> $null
    if ($LASTEXITCODE -eq 0) {
        $RepositoryJson = & gh repo view $RemoteSlug --json 'nameWithOwner,url,visibility' 2>$null
        if ($LASTEXITCODE -eq 0) {
            try {
                $Repository = $RepositoryJson | ConvertFrom-Json
            }
            catch {
                $Repository = $null
            }
        }
    }
}
if ($null -eq $Repository) {
    $Repository = Get-PrivateGitHubRepositoryWithCredentialManager `
        -Slug $RemoteSlug `
        -CredentialPath $RemoteCredentialPath
}
if ($Repository.visibility -ne 'PRIVATE') {
    Stop-Publication 'The GitHub repository is not PRIVATE.'
}
if (($Repository.nameWithOwner -split '/')[-1] -ne 'alfred-trader') {
    Stop-Publication 'GitHub repository metadata does not identify alfred-trader.'
}

Invoke-NativeChecked -Executable 'git' -Arguments @('fetch', '--prune', 'origin', 'main') -Description 'Fetch of origin/main'
$HeadCommit = (& git rev-parse 'HEAD').Trim()
$RemoteMainCommit = (& git rev-parse 'refs/remotes/origin/main').Trim()
if ($LASTEXITCODE -ne 0) {
    Stop-Publication 'Unable to resolve local or verified origin/main commit.'
}
$Resuming = $false
$ReleaseCommit = $null
if ($HeadCommit -ne $RemoteMainCommit -and $Resume) {
    $Resuming = $true
}
elseif ($HeadCommit -ne $RemoteMainCommit) {
    Stop-Publication 'Local main must start exactly at the verified origin/main commit.'
}
elseif ($Resume) {
    Stop-Publication 'Resume requested but local main has no pending publication commit.'
}

if (Test-GitRefExists -Ref "refs/tags/$Version") {
    Stop-Publication "Local tag $Version already exists. Version tags are immutable."
}
& git ls-remote --exit-code --tags origin "refs/tags/$Version" *> $null
$RemoteTagStatus = $LASTEXITCODE
if ($RemoteTagStatus -eq 0) {
    Stop-Publication "Remote tag $Version already exists. Version tags are immutable."
}
if ($RemoteTagStatus -ne 2) {
    Stop-Publication 'Remote tag uniqueness could not be verified.'
}

$Python = Join-Path $RepositoryRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    $PythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $PythonCommand) {
        Stop-Publication 'Python was not found in .venv or PATH.'
    }
    $Python = $PythonCommand.Source
}

$PolicyScript = Join-Path $ScriptDirectory 'publication_policy.py'
if (-not (Test-Path -LiteralPath $PolicyScript -PathType Leaf)) {
    Stop-Publication 'The publication policy helper is missing.'
}
$CandidateFile = [System.IO.Path]::GetTempFileName()
try {
    # This scans every already tracked file plus every changed candidate.  The
    # helper emits paths only when it detects potential credential material.
    if ($Resuming) {
        Invoke-NativeChecked -Executable $Python -Arguments @(
            $PolicyScript, 'validate-resume', '--root', $RepositoryRoot,
            '--remote', $RemoteMainCommit, '--phase', $Phase, '--version', $Version
        ) -Description 'Resume commit ancestry and identity validation'
        $ExpectedReleaseMessage = "chore: publish ALFRED Trader $Phase ($Version)"
        $ReleaseCommit = (& git log --format=%H --fixed-strings --grep=$ExpectedReleaseMessage HEAD | Select-Object -First 1).Trim()
        if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($ReleaseCommit)) {
            Stop-Publication 'Unable to resolve the verified Phase release commit for resume.'
        }
        Invoke-NativeChecked -Executable $Python -Arguments @(
            $PolicyScript, 'prepare-commit', '--root', $RepositoryRoot,
            '--commit', $ReleaseCommit, '--output', $CandidateFile
        ) -Description 'Allowlist, denylist, secret, and integrity resume preflight'
    }
    else {
        Invoke-NativeChecked -Executable $Python -Arguments @($PolicyScript, 'prepare', '--root', $RepositoryRoot, '--output', $CandidateFile) -Description 'Allowlist, denylist, secret, and integrity preflight'
    }

    $IgnoredProbes = @(
        '.env',
        '.env.local',
        '.venv/Lib/site-packages/local.py',
        'venv/Lib/local.py',
        'env/Lib/local.py',
        '__pycache__/module.pyc',
        '.pytest_cache/state',
        'data/runtime.sqlite3',
        'data/derivatives_intelligence/raw/sample.parquet',
        'artifacts/unclassified/model.joblib',
        'logs/collector.log',
        'cache/item.bin',
        'tmp/item.bin',
        'temp/item.bin',
        'scratch/runtime.db',
        'secrets/value.txt',
        'credentials/value.json'
    )
    foreach ($Probe in $IgnoredProbes) {
        & git check-ignore --no-index --quiet -- $Probe
        if ($LASTEXITCODE -ne 0) {
            Stop-Publication "Protected local path is not covered by .gitignore: $Probe"
        }
    }
    & git check-ignore --no-index --quiet -- '.env.example'
    if ($LASTEXITCODE -eq 0) {
        Stop-Publication '.env.example must remain eligible for version control.'
    }

    Write-Host 'Running complete pytest suite...'
    Invoke-NativeChecked -Executable $Python -Arguments @('-m', 'pytest', '-q') -Description 'Complete pytest suite'
    Write-Host 'Running compilation check...'
    Invoke-NativeChecked -Executable $Python -Arguments @('-m', 'compileall', '-q', 'alfred_trader', 'app.py', 'scripts/publication_policy.py') -Description 'Python compilation check'
    Write-Host 'Running import check...'
    # Keep this expression free of nested quote characters. Windows PowerShell
    # can strip embedded quotes when forwarding a native -c argument, turning
    # an otherwise valid import smoke check into invalid Python.
    Invoke-NativeChecked -Executable $Python -Arguments @('-c', 'import app; import alfred_trader; import alfred_trader.derivatives; import alfred_trader.evolution') -Description 'Application import check'
    Write-Host 'Running Streamlit workspace smoke checks...'
    Invoke-NativeChecked -Executable $Python -Arguments @('-m', 'pytest', '-q', 'tests/test_evolution_ui.py') -Description 'Streamlit smoke checks'

    # Re-run the complete policy after tests to close the validation/staging
    # race.  The approved path set must remain byte-for-byte identical.
    $CandidateFileAfterTests = [System.IO.Path]::GetTempFileName()
    try {
        if ($Resuming) {
            Invoke-NativeChecked -Executable $Python -Arguments @(
                $PolicyScript, 'prepare-commit', '--root', $RepositoryRoot,
                '--commit', $ReleaseCommit, '--output', $CandidateFileAfterTests
            ) -Description 'Post-test publication resume preflight'
        }
        else {
            Invoke-NativeChecked -Executable $Python -Arguments @($PolicyScript, 'prepare', '--root', $RepositoryRoot, '--output', $CandidateFileAfterTests) -Description 'Post-test publication preflight'
        }
        $Before = Get-Content -Raw -LiteralPath $CandidateFile
        $After = Get-Content -Raw -LiteralPath $CandidateFileAfterTests
        if ($Before -cne $After) {
            Stop-Publication 'The approved change set changed while verification was running.'
        }
    }
    finally {
        Remove-Item -LiteralPath $CandidateFileAfterTests -Force -ErrorAction SilentlyContinue
    }

    $Manifest = Get-Content -Raw -LiteralPath $CandidateFile | ConvertFrom-Json
    if (-not $Resuming) {
        $Candidates = @($Manifest.files | ForEach-Object { [string]$_.path })
        foreach ($Path in $Candidates) {
            # Intentionally stage one policy-approved path at a time.  Do not
            # replace this with a blanket add command.
            Invoke-NativeChecked -Executable 'git' -Arguments @('add', '--', [string]$Path) -Description "Staging $Path"
        }
        Invoke-NativeChecked -Executable $Python -Arguments @($PolicyScript, 'verify-staged', '--root', $RepositoryRoot, '--expected', $CandidateFile) -Description 'Exact staged snapshot verification'

        Write-Host 'Approved staged files:'
        Invoke-NativeChecked -Executable 'git' -Arguments @('diff', '--cached', '--name-status', '--') -Description 'Staged file listing'
        Invoke-NativeChecked -Executable 'git' -Arguments @('diff', '--cached', '--check', '--') -Description 'Staged whitespace/error check'

        $CommitMessage = "chore: publish ALFRED Trader $Phase ($Version)"
        Invoke-NativeChecked -Executable 'git' -Arguments @('commit', '-m', $CommitMessage) -Description 'Release commit'
    }
    else {
        Write-Host 'Resuming verified local publication commit; no duplicate commit will be created.'
    }
    $CommitHash = if ($Resuming) { $ReleaseCommit } else { (& git rev-parse HEAD).Trim() }
    if ($LASTEXITCODE -ne 0) {
        Stop-Publication 'Unable to resolve the release commit hash.'
    }
    Invoke-NativeChecked -Executable $Python -Arguments @(
        $PolicyScript, 'verify-commit', '--root', $RepositoryRoot,
        '--expected', $CandidateFile, '--commit', $(if ($Resuming) { $ReleaseCommit } else { 'HEAD' })
    ) -Description 'Exact committed snapshot verification'
    $PostCommitStatus = & git status --porcelain=v1 --untracked-files=normal
    if ($LASTEXITCODE -ne 0 -or $PostCommitStatus) {
        Stop-Publication 'A commit hook or concurrent process left the worktree dirty.'
    }

    $TagMessage = "ALFRED Trader $Phase"
    $TagTarget = if ($Resuming) { $ReleaseCommit } else { 'HEAD' }
    Invoke-NativeChecked -Executable 'git' -Arguments @('tag', '-a', $Version, '-m', $TagMessage, $TagTarget) -Description 'Annotated release tag'
    $TagObjectHash = (& git rev-parse $Version).Trim()
    $TagCommitHash = (& git rev-list -n 1 $Version).Trim()
    if ($LASTEXITCODE -ne 0) {
        Stop-Publication 'Unable to resolve the annotated tag hashes.'
    }

    # GitHub supports atomic pushes.  Publishing main and its release tag as a
    # unit prevents a half-published phase if either ref is rejected.
    Invoke-NativeChecked -Executable 'git' -Arguments @('push', '--atomic', 'origin', 'main', "refs/tags/$Version") -Description 'Atomic push of main and release tag'

    Write-Host 'Frozen evidence and Protected Constitution hashes:'
    Invoke-NativeChecked -Executable $Python -Arguments @($PolicyScript, 'integrity', '--root', $RepositoryRoot) -Description 'Final frozen integrity check'
    Write-Host "GitHub repository: $($Repository.url) (PRIVATE)"
    Write-Host "Branch: main"
    Write-Host "Commit: $CommitHash"
    Write-Host "Tag: $Version"
    Write-Host "Tag object: $TagObjectHash"
    Write-Host "Tagged commit: $TagCommitHash"
}
finally {
    Remove-Item -LiteralPath $CandidateFile -Force -ErrorAction SilentlyContinue
}
