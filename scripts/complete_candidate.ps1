[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$CandidateRoot,
    [Parameter(Mandatory = $true)][string]$JourneyVerification,
    [string]$ManifestBindingEvidence,
    [string]$ReleaseReport,
    [string]$GuiReport,
    [switch]$PreviewCleanup
)

$ErrorActionPreference = 'Stop'
$CandidateRoot = [IO.Path]::GetFullPath($CandidateRoot).TrimEnd('\')
$unpacked = Join-Path $CandidateRoot 'output\win-unpacked'
$evidenceRoot = Split-Path -Parent ([IO.Path]::GetFullPath($JourneyVerification))
$runId = 'candidate-' + (Split-Path -Leaf $CandidateRoot) + '-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
$manifestPath = Join-Path $CandidateRoot 'build-manifest.json'
$manifestHash = (Get-FileHash -LiteralPath $manifestPath).Hash.ToLowerInvariant()
$verification = Get-Content -LiteralPath $JourneyVerification -Raw | ConvertFrom-Json
if ($verification.ok -ne $true -or [IO.Path]::GetFullPath($verification.target).TrimEnd('\') -ne $unpacked) {
    throw 'E_JOURNEY_BINDING'
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
$candidateFiles = [ordered]@{}
foreach ($entry in $manifest.files.PSObject.Properties) { $candidateFiles[$entry.Name] = $entry.Value.ToLowerInvariant() }
foreach ($relative in @('app\src\bch_ai.py', 'app\src\web_server.py', 'vendor\hypit\catalog.json')) {
    $name = 'resources\backend\legacy\' + $relative
    $candidateFiles[$name] = (Get-FileHash -LiteralPath (Join-Path $unpacked $name)).Hash.ToLowerInvariant()
}
if ($verification.buildManifestSha256 -ne $manifestHash) {
    if (-not $ManifestBindingEvidence) { throw 'E_JOURNEY_MANIFEST_CHANGED' }
    $binding = Get-Content -LiteralPath $ManifestBindingEvidence -Raw | ConvertFrom-Json
    $before = Get-Content -LiteralPath $binding.originalBuildManifest -Raw | ConvertFrom-Json
    if ($binding.schema -ne 'jiuri.manifest-binding@1' -or $binding.ok -ne $true -or
        $binding.originalBuildManifestSha256 -ne $verification.buildManifestSha256 -or
        (Get-FileHash -LiteralPath $binding.originalBuildManifest).Hash.ToLowerInvariant() -ne $verification.buildManifestSha256 -or
        $binding.buildManifestSha256 -ne $manifestHash) { throw 'E_MANIFEST_BINDING' }
    foreach ($entry in $candidateFiles.GetEnumerator()) {
        if ($binding.candidateFiles.($entry.Key) -ne $entry.Value) { throw 'E_BOUND_FILE_CHANGED' }
    }
    $before.legacyStaged = $manifest.legacyStaged
    if (($before | ConvertTo-Json -Depth 6 -Compress) -ne ($manifest | ConvertTo-Json -Depth 6 -Compress)) {
        throw 'E_MANIFEST_UNEXPECTED_CHANGE'
    }
}
if (-not $ReleaseReport) {
    $ReleaseReport = Join-Path $evidenceRoot ($runId + '-release.json')
    & python (Join-Path $PSScriptRoot 'verify_release_alignment.py') --target $unpacked `
        --work-dir (Join-Path $evidenceRoot ($runId + '-release-work')) --json $ReleaseReport
    if ($LASTEXITCODE -ne 0) { throw 'E_RELEASE_FAILED' }
}
if (-not $GuiReport) {
    $env:JIURI_RUN_ID = $runId
    $env:JIURI_EVIDENCE_DIR = Join-Path $evidenceRoot ($runId + '-gui')
    $env:JIURI_APP_EXE = Join-Path $unpacked '九日AI剪辑.exe'
    $env:JIURI_SHELL_HEADLESS = '1'
    $env:JIURI_EXPECT_LEGACY = '1'
    Remove-Item Env:JIURI_COMPAT_MODE, Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
    & node (Join-Path $PSScriptRoot 'electron_gui_acceptance.cjs')
    if ($LASTEXITCODE -ne 0) { throw 'E_GUI_FAILED' }
    $GuiReport = Join-Path $env:JIURI_EVIDENCE_DIR 'p4-gui-normal.json'
}
$reports = [ordered]@{}
foreach ($item in @(
    @{ name = 'journey'; path = $verification.journeyReport },
    @{ name = 'artifacts'; path = $verification.artifactsReport },
    @{ name = 'release'; path = $ReleaseReport }, @{ name = 'gui'; path = $GuiReport }
)) {
    $reports[$item.name] = @{ path = [IO.Path]::GetFullPath($item.path);
        sha256 = (Get-FileHash -LiteralPath $item.path).Hash.ToLowerInvariant() }
}
$receiptPath = Join-Path $evidenceRoot ($runId + '-verified.json')
[ordered]@{ schema = 'jiuri.verified-candidate@1'; gate = 'PASS'; candidateRoot = $CandidateRoot;
    target = $unpacked; buildManifestSha256 = $manifestHash; candidateFiles = $candidateFiles;
    journeyVerification = [IO.Path]::GetFullPath($JourneyVerification); reports = $reports
} | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $receiptPath -Encoding UTF8
& (Join-Path $PSScriptRoot 'cleanup_verified_candidates.ps1') -CandidateRoot $CandidateRoot `
    -VerificationEvidence $receiptPath -WhatIf:$PreviewCleanup
"VERIFIED $receiptPath"
