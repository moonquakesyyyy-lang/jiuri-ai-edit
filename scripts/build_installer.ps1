# Build only the installer from an ALREADY built, self-contained onedir. Offline.
# Does not invoke build.ps1, staging, npm, pip or a local legacy installation.
param(
    [string]$Version = '',
    [string]$AppDir = '',
    [string]$PayloadDir = '',
    [Parameter(Mandatory=$true)][string]$PythonExe,
    [Parameter(Mandatory=$true)][string]$IsccExe
)
$ErrorActionPreference = 'Stop'
# 版本单源：只从 backend\jiuri\version.py 读；显式 -Version 必须与源码一致
. (Join-Path $PSScriptRoot 'version.ps1')
$sourceVersion = Get-AppVersion
if (-not $Version) { $Version = $sourceVersion }
elseif ($Version -ne $sourceVersion) { throw "构建版本 $Version 与源码版本 $sourceVersion 不一致" }
$root = Split-Path $PSScriptRoot -Parent
if (-not $AppDir) { $AppDir = Join-Path $root 'dist\九日AI剪辑' }
if (-not $PayloadDir) { $PayloadDir = Join-Path $root 'dist\installer-payload' }
$AppDir = (Resolve-Path -LiteralPath $AppDir).Path
$PythonExe = (Resolve-Path -LiteralPath $PythonExe).Path
$IsccExe = (Resolve-Path -LiteralPath $IsccExe).Path
# Explicit build tools only; the target machine uses the bundled Hypit node.exe.
& $PythonExe (Join-Path $PSScriptRoot 'build_installer_payload.py') --source $AppDir --output $PayloadDir
if ($LASTEXITCODE -ne 0) { throw 'Complete installer payload preparation failed' }
$PayloadDir = (Resolve-Path -LiteralPath $PayloadDir).Path
& $IsccExe (Join-Path $root 'packaging\installer.iss') "/DAppVersion=$Version" "/DPayloadDir=$PayloadDir"
if ($LASTEXITCODE -ne 0) { throw 'Inno compilation failed' }
Write-Host 'Installer compiled; this does NOT prove full installation/runtime acceptance.'
