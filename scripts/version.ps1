# version.ps1 -- single source of truth for APP_VERSION / BUILD_ID (ASCII-only on purpose:
# Windows PowerShell 5.1 reads BOM-less .ps1 as ANSI, so this shared helper must not rely on
# any non-ASCII byte. Comments in Chinese belong in the callers, not here.)
#
# Source of truth: backend\jiuri\version.py  (regex ^APP_VERSION\s*=\s*"..." / ^BUILD_ID\s*=\s*"...")
# Python twin: scripts\app_version.py (same regexes, same values).
#
# Usage (dot-source, never call with &):
#     . (Join-Path $PSScriptRoot 'version.ps1')
#     $AppVersion = Get-AppVersion      # -> current APP_VERSION
#     $BuildId    = Get-BuildId         # -> BUILD_ID, or '' when the version file has none
#
# Standalone:
#     powershell -NoProfile -ExecutionPolicy Bypass -Command ". .\scripts\version.ps1; Get-AppVersion"

$script:VersionLayoutRoot = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
$script:VersionRepoRoot = Split-Path $script:VersionLayoutRoot -Parent
if (-not (Test-Path (Join-Path $script:VersionRepoRoot 'backend\jiuri\version.py'))) {
    # dot-sourced from `-Command` outside the repo: fall back to the current directory
    $script:VersionRepoRoot = (Get-Location).Path
}

function Get-AppVersion {
    [CmdletBinding()]
    param([string]$Root = $script:VersionRepoRoot)

    $file = Join-Path $Root 'backend\jiuri\version.py'
    if (-not (Test-Path $file)) { throw "version file not found: $file" }
    $m = Select-String -Path $file -Pattern '^APP_VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1
    if (-not $m) { throw "APP_VERSION not found in version file: $file" }
    return $m.Matches[0].Groups[1].Value
}

function Get-BuildId {
    [CmdletBinding()]
    param([string]$Root = $script:VersionRepoRoot)

    $file = Join-Path $Root 'backend\jiuri\version.py'
    if (-not (Test-Path $file)) { return '' }
    $m = Select-String -Path $file -Pattern '^BUILD_ID\s*=\s*"([^"]+)"' | Select-Object -First 1
    if (-not $m) { return '' }
    return $m.Matches[0].Groups[1].Value
}
