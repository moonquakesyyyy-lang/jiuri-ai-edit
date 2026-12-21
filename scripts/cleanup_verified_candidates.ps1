[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $true)][string]$CandidateRoot,
    [Parameter(Mandatory = $true)][string]$VerificationEvidence,
    [string[]]$SearchRoots = @('C:\', 'D:\', 'D:\新'),
    [string[]]$PreserveRoots = @('D:\新\jopt-pkg-18', 'C:\j28-build'),
    [string]$ReportPath
)

$ErrorActionPreference = 'Stop'
function Full-Path([string]$Path) { [IO.Path]::GetFullPath($Path).TrimEnd('\') }
function Read-Json([string]$Path) { Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json }
function Hash([string]$Path) { (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
function Within([string]$Path, [string]$Root) {
    $Path -eq $Root -or $Path.StartsWith($Root + '\', [StringComparison]::OrdinalIgnoreCase)
}
function Assert-DirectPath([string]$Path) {
    for ($part = $Path; $part; $part = Split-Path -Parent $part) {
        if ((Get-Item -LiteralPath $part -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "E_REPARSE_PATH: $part"
        }
    }
}
function Read-Owner([string]$Path) {
    Assert-DirectPath $Path
    $owner = Read-Json (Join-Path $Path '.build-owner.json')
    $manifest = Read-Json (Join-Path $Path 'build-manifest.json')
    if ($owner.script -ne 'build_candidate_isolated' -or (Full-Path $owner.runRoot) -ne $Path -or
        $manifest.isolated -ne $true -or (Full-Path $manifest.runRoot) -ne $Path -or -not $manifest.builtAt) {
        throw "E_BUILD_OWNER: $Path"
    }
    @{ owner = $owner; manifest = $manifest; builtAt = [DateTimeOffset]::Parse($manifest.builtAt) }
}

$currentRoot = Full-Path $CandidateRoot
$evidencePath = Full-Path $VerificationEvidence
$current = Read-Owner $currentRoot
$unpacked = Join-Path $currentRoot 'output\win-unpacked'
$receipt = Read-Json $evidencePath
$manifestHash = Hash (Join-Path $currentRoot 'build-manifest.json')
if ($receipt.schema -ne 'jiuri.verified-candidate@1' -or $receipt.gate -ne 'PASS' -or
    (Full-Path $receipt.candidateRoot) -ne $currentRoot -or (Full-Path $receipt.target) -ne $unpacked -or
    $receipt.buildManifestSha256 -ne $manifestHash) { throw 'E_VERIFICATION_BINDING' }
if ((Hash (Join-Path $currentRoot 'output\build-manifest.json')) -ne $manifestHash) { throw 'E_MANIFEST_COPIES' }

$requiredFiles = @('九日AI剪辑.exe', 'jiuri-shell.exe', 'resources\app.asar',
    'resources\backend\jiuri-backend.exe', 'resources\backend\legacy\app\src\bch_ai.py',
    'resources\backend\legacy\app\src\web_server.py', 'resources\backend\legacy\vendor\hypit\catalog.json')
foreach ($relative in $requiredFiles) {
    $file = Join-Path $unpacked $relative
    Assert-DirectPath $file
    if (-not $receipt.candidateFiles.PSObject.Properties[$relative] -or
        (Hash $file) -ne $receipt.candidateFiles.$relative) { throw "E_CANDIDATE_DRIFT: $relative" }
}
$reports = @{}
foreach ($name in @('journey', 'artifacts', 'release', 'gui')) {
    $entry = $receipt.reports.$name
    if (-not $entry.path -or -not $entry.sha256 -or (Hash $entry.path) -ne $entry.sha256) {
        throw "E_REPORT_DRIFT: $name"
    }
    $reports[$name] = Read-Json $entry.path
}
if ($reports.journey.ok -ne $true -or $reports.artifacts.ok -ne $true -or
    @($reports.journey.errors).Count -gt 0 -or @($reports.journey.turns).Count -lt 1 -or
    @($reports.artifacts.frozenProductDrift).Count -gt 0 -or @($reports.artifacts.videos).Count -lt 1 -or
    @($reports.artifacts.videos | Where-Object decode_exit -NE 0).Count -gt 0) { throw 'E_JOURNEY_FAILED' }
if ($reports.release.fail -ne 0 -or $reports.release.pass -le 0 -or
    (Full-Path $reports.release.target) -ne (Join-Path $unpacked 'resources\backend\jiuri-backend.exe') -or
    @($reports.release.checks | Where-Object status -NE 'PASS').Count -gt 0 -or
    @($reports.release.checks).Count -ne $reports.release.pass) { throw 'E_RELEASE_FAILED' }
if ($reports.gui.failed -ne 0 -or $reports.gui.passed -le 0 -or $reports.gui.mode -ne 'normal' -or
    (Full-Path $reports.gui.appExe) -ne (Join-Path $unpacked '九日AI剪辑.exe') -or
    @($reports.gui.checks | Where-Object ok -NE $true).Count -gt 0 -or
    @($reports.gui.checks).Count -ne $reports.gui.passed) { throw 'E_GUI_FAILED' }

$searchParents = @($SearchRoots | ForEach-Object { Full-Path $_ })
$preserve = @($PreserveRoots | ForEach-Object { Full-Path $_ })
$pattern = '^(?:j\d+-build|jopt-pkg-\d+)$'
$referencePattern = '^(?:j\d+[-\w]*|jopt\d+[-\w]*|jopt-pkg-\d+)$'
$roots = [Collections.Generic.List[string]]::new()
foreach ($parent in $searchParents) {
    Assert-DirectPath ($parent + '\')
    foreach ($child in Get-ChildItem -LiteralPath ($parent + '\') -Directory -Force) {
        if ($child.Name -match $referencePattern) { $roots.Add((Full-Path $child.FullName)) }
    }
}
$linkLocations = @('', 'backend-stage', 'backend-stage\jiuri-backend', 'backend-stage\jiuri-backend\legacy',
    'backend', 'backend\legacy', 'resources', 'resources\backend', 'resources\backend\legacy',
    'output', 'output\win-unpacked', 'output\win-unpacked\resources',
    'output\win-unpacked\resources\backend', 'output\win-unpacked\resources\backend\legacy',
    'win-unpacked', 'win-unpacked\resources', 'win-unpacked\resources\backend',
    'win-unpacked\resources\backend\legacy')
$references = @(
    foreach ($root in $roots) {
        foreach ($relative in $linkLocations) {
            $path = if ($relative) { Join-Path $root $relative } else { $root }
            $link = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
            if ($link -and ($link.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                foreach ($target in @($link.Target)) {
                    if (-not [IO.Path]::IsPathRooted($target)) { $target = Join-Path (Split-Path -Parent $path) $target }
                    [pscustomobject]@{ source = $root; link = $path; target = Full-Path $target }
                }
            }
        }
    }
)
if (-not $ReportPath) { $ReportPath = Join-Path (Split-Path -Parent $evidencePath) ('cleanup-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '.json') }
$ReportPath = Full-Path $ReportPath
foreach ($root in $roots) { if (Within $ReportPath $root) { throw 'E_REPORT_INSIDE_CANDIDATE' } }
if (Test-Path -LiteralPath $ReportPath) { throw "E_REPORT_EXISTS: $ReportPath" }
$results = [Collections.Generic.List[object]]::new()
$failure = $null
$deleting = $null
try {
    foreach ($candidate in $roots) {
        if ($candidate -eq $currentRoot -or (Split-Path -Leaf $candidate) -notmatch $pattern) { continue }
        if ((Full-Path (Split-Path -Parent $candidate)) -notin $searchParents) { throw 'E_DELETE_PARENT' }
        $action = ''
        if ($candidate -in $preserve) { $action = 'preserved-baseline' }
        try { $older = Read-Owner $candidate } catch { $action = 'preserved-unowned-or-linked' }
        if (-not $action -and $older.builtAt -ge $current.builtAt) { $action = 'preserved-newer' }
        $incoming = @($references | Where-Object { $_.source -ne $candidate -and (Within $_.target $candidate) })
        if (-not $action -and $incoming.Count) { $action = 'preserved-reference' }
        $running = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
            ($_.ExecutablePath -and (Within $_.ExecutablePath $candidate)) -or
            ($_.CommandLine -and $_.CommandLine.IndexOf($candidate + '\', [StringComparison]::OrdinalIgnoreCase) -ge 0)
        })
        if (-not $action -and $running.Count) { $action = 'preserved-running' }
        $freed = 0
        if (-not $action) {
            Assert-DirectPath $candidate
            if ($PSCmdlet.ShouldProcess($candidate, 'Delete older verified build candidate')) {
                $archive = Join-Path (Split-Path -Parent $ReportPath) ('candidate-archive\' + (Split-Path -Leaf $candidate))
                New-Item -ItemType Directory -Path $archive -Force | Out-Null
                foreach ($name in @('.build-owner.json', 'build-manifest.json', 'build.log', 'electron-builder.isolated.yml')) {
                    $source = Join-Path $candidate $name
                    if (Test-Path -LiteralPath $source -PathType Leaf) { Copy-Item -LiteralPath $source -Destination $archive -Force }
                }
                $drive = (Get-Item -LiteralPath $candidate).PSDrive.Name
                $before = (Get-PSDrive $drive).Free
                $deleting = $candidate
                Remove-Item -LiteralPath $candidate -Recurse -Force -ErrorAction Stop
                if (Test-Path -LiteralPath $candidate) { throw "E_DELETE_INCOMPLETE: $candidate" }
                $freed = [Math]::Max([long]0, [long]((Get-PSDrive $drive).Free - $before))
                $action = 'deleted'
                $deleting = $null
            } else { $action = 'would-delete' }
        }
        $results.Add([pscustomobject]@{ path = $candidate; action = $action; freedBytes = $freed;
            references = $incoming; processIds = @($running | ForEach-Object ProcessId) })
    }
} catch {
    $failure = $_
    if ($deleting) {
        $results.Add([pscustomobject]@{ path = $deleting;
            action = $(if (Test-Path -LiteralPath $deleting) { 'delete-incomplete' } else { 'deleted' });
            freedBytes = [Math]::Max([long]0, [long]((Get-PSDrive $drive).Free - $before)) })
    }
}
$result = [ordered]@{ verifiedCandidate = $currentRoot; verificationEvidence = $evidencePath;
    buildManifestSha256 = $manifestHash; completed = ($null -eq $failure); results = @($results.ToArray()) }
if ($failure) { $result.error = $failure.Exception.Message }
if (-not $WhatIfPreference) { $result | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $ReportPath -Encoding UTF8 }
$result | ConvertTo-Json -Depth 8
if ($failure) { throw $failure }
