[CmdletBinding()]
param(
    [string]$Candidate = 'C:\j34-build\output\win-unpacked',
    [string]$RunId = ('history-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root

$EvidenceRoot = Join-Path $Root 'docs\evidence\agent-audio-20261111'
$Lab = Join-Path $EvidenceRoot $RunId
$ProviderLab = Join-Path $EvidenceRoot ($RunId + '-provider')
$Candidate = [System.IO.Path]::GetFullPath($Candidate)
$Exe = Join-Path $Candidate '九日AI剪辑.exe'

if (-not (Test-Path -LiteralPath $Exe)) { throw "E_CANDIDATE_MISSING: $Exe" }
$ownerRoot = Split-Path -Parent (Split-Path -Parent $Candidate)
$OwnerPath = Join-Path $ownerRoot '.build-owner.json'
$ManifestPath = Join-Path $ownerRoot 'build-manifest.json'
if (-not (Test-Path -LiteralPath $OwnerPath) -or -not (Test-Path -LiteralPath $ManifestPath)) {
    throw "E_CANDIDATE_UNOWNED: $ownerRoot"
}
$owner = Get-Content -LiteralPath $OwnerPath -Raw -Encoding UTF8 | ConvertFrom-Json
$manifest = Get-Content -LiteralPath $ManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($owner.script -ne 'build_candidate_isolated' -or
    [System.IO.Path]::GetFullPath($owner.runRoot) -ne $ownerRoot -or
    -not $manifest.isolated) {
    throw "E_CANDIDATE_IDENTITY: $ownerRoot"
}
if (Test-Path -LiteralPath $Lab) { throw "E_EVIDENCE_EXISTS: $Lab" }
if (Test-Path -LiteralPath $ProviderLab) { throw "E_PROVIDER_EVIDENCE_EXISTS: $ProviderLab" }

$Python = $env:JIURI_PYTHON
if (-not $Python) { $Python = (Get-Command python -ErrorAction Stop).Source }
$Node = (Get-Command node -ErrorAction Stop).Source
$ProviderScript = Join-Path $Root 'scripts\verify_package_model_server.py'
$JourneyScript = Join-Path $Root 'scripts\verify_agent_journey.cjs'
$ArtifactScript = Join-Path $Root 'scripts\verify_agent_journey_artifacts.py'
$JourneyLog = Join-Path $EvidenceRoot ($RunId + '-journey.log')
$ArtifactLog = Join-Path $EvidenceRoot ($RunId + '-artifacts.log')
$ProviderOut = Join-Path $EvidenceRoot ($RunId + '-provider.stdout.log')
$ProviderErr = Join-Path $EvidenceRoot ($RunId + '-provider.stderr.log')
$Server = Join-Path $ProviderLab 'server.json'
$Stop = Join-Path $ProviderLab 'stop'
$serverProcess = $null

try {
    $env:JIURI_VERIFY_LAB = $ProviderLab
    $env:JIURI_VERIFY_AGENT_JOURNEY = '1'
    $env:JIURI_VERIFY_HISTORY_WINDOW = '1'
    $serverProcess = Start-Process -FilePath $Python `
        -ArgumentList @($ProviderScript) `
        -WorkingDirectory $Root -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $ProviderOut -RedirectStandardError $ProviderErr

    $deadline = (Get-Date).AddSeconds(45)
    while ((Get-Date) -lt $deadline -and -not (Test-Path -LiteralPath $Server)) {
        if ($serverProcess.HasExited) {
            throw "E_PROVIDER_EXIT: code=$($serverProcess.ExitCode)"
        }
        Start-Sleep -Milliseconds 200
    }
    if (-not (Test-Path -LiteralPath $Server)) { throw 'E_PROVIDER_TIMEOUT: local model service did not start' }

    $env:JIURI_VERIFY_LAB = $Lab
    $env:JIURI_APP_EXE = $Exe
    $env:JIURI_VERIFY_PROVIDER = $Server
    $env:JIURI_VERIFY_CHAT_MODEL = 'package-local-chat'
    $env:JIURI_VERIFY_SOURCE_FREEZE = Join-Path $EvidenceRoot 'source-freeze-v34-prejourney.json'
    $env:JIURI_SHELL_HEADLESS = '1'

    & $Node $JourneyScript 2>&1 | Tee-Object -LiteralPath $JourneyLog
    $journeyExit = $LASTEXITCODE
    if ($journeyExit -ne 0) { throw "E_JOURNEY_FAILED: node exit $journeyExit" }

    & $Python $ArtifactScript 2>&1 | Tee-Object -LiteralPath $ArtifactLog
    $artifactExit = $LASTEXITCODE
    if ($artifactExit -ne 0) { throw "E_ARTIFACTS_FAILED: python exit $artifactExit" }
} finally {
    if ($serverProcess -and -not $serverProcess.HasExited -and (Test-Path -LiteralPath $ProviderLab)) {
        New-Item -ItemType File -Path $Stop -Force | Out-Null
        try { Wait-Process -Id $serverProcess.Id -Timeout 15 -ErrorAction Stop } catch {
            Stop-Process -Id $serverProcess.Id -Force -ErrorAction SilentlyContinue
        }
    }
}

$report = Get-Content -LiteralPath (Join-Path $Lab 'artifacts-verified.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($report.ok -ne $true -or $report.historyWindow.messages -ne 520 -or $report.historyWindow.events -ne 520) {
    throw 'E_HISTORY_REPORT_INVALID: required long-session checks are absent'
}
$candidateManifest = Join-Path $ownerRoot 'build-manifest.json'
$resultPath = Join-Path $EvidenceRoot ($RunId + '-verification.json')
[pscustomobject]@{
    ok = $true
    paidCalls = 0
    target = $Candidate
    buildManifestSha256 = (Get-FileHash -LiteralPath $candidateManifest -Algorithm SHA256).Hash.ToLowerInvariant()
    historyWindow = $report.historyWindow
    videosDecoded = @($report.videos).Count
    journeyReport = Join-Path $Lab 'agent-journey.json'
    artifactsReport = Join-Path $Lab 'artifacts-verified.json'
} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $resultPath -Encoding UTF8
"PASS candidate=$Candidate decodedVideos=$($report.videos.Count) historyMessages=$($report.historyWindow.messages) historyEvents=$($report.historyWindow.events)"
"EVIDENCE $resultPath"
& (Join-Path $PSScriptRoot 'complete_candidate.ps1') -CandidateRoot $ownerRoot -JourneyVerification $resultPath
