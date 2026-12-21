# -*- coding: utf-8 -*-
<#
.SYNOPSIS
  把安装包发布到 GitHub Releases，供程序自动更新（desktop/electron/updater.cjs）。

.DESCRIPTION
  更新源是 backend/jiuri/version.py 的 UPDATE_REPO；支持私有仓库，使用 gh 已保存凭据。
  本脚本：
    1. 从 version.py 读 APP_VERSION / BUILD_ID / UPDATE_REPO，并确认安装包内的版本一致；
    2. 拷成 ASCII 文件名 JiuriAIEdit_Setup_<版本>.exe（GitHub 资产名和安装器都怕中文）；
    3. 生成 latest.json（schema jiuri-update/1：version/buildId/asset/sha256/size/notes）和 SHA256SUMS.txt；
    4. 拒绝发布不比线上 latest 新的版本（客户端只认更大的版本号）；
    5. gh release create v<版本> 并标成 latest；
    6. 经 gh 下载线上 latest.json 回读校验（兼容私有仓库）。

.EXAMPLE
  pwsh -File scripts\publish_github_release.ps1 -Installer <setup.exe> -Notes "修了 xxx"
  pwsh -File scripts\publish_github_release.ps1 -Installer <setup.exe> -DryRun
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory)] [string]$Installer,
  [string]$Notes = '',
  [string]$Repo = '',
  [string]$Gh = '',
  [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$Root = Split-Path -Parent $PSScriptRoot

$versionPy = Get-Content (Join-Path $Root 'backend\jiuri\version.py') -Raw -Encoding utf8
function PyConst($name) {
  $m = [regex]::Match($versionPy, "(?m)^$name\s*=\s*`"([^`"]*)`"")
  if (-not $m.Success) { throw "version.py 缺少 $name" }
  $m.Groups[1].Value
}
$version = PyConst 'APP_VERSION'
$buildId = PyConst 'BUILD_ID'
if (-not $Repo) { $Repo = PyConst 'UPDATE_REPO' }
if ($Repo -notmatch '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$') { throw "UPDATE_REPO 不合法: '$Repo'" }
if ($version -notmatch '^\d+\.\d+\.\d+$') { throw "APP_VERSION 不合法: $version" }

$Installer = (Resolve-Path -LiteralPath $Installer).Path
$item = Get-Item -LiteralPath $Installer
if ($item.Length -lt 1MB) { throw "安装包太小，不像真的: $Installer" }
$fileVer = $item.VersionInfo.ProductVersion
if ($fileVer -and -not $fileVer.StartsWith($version)) {
  throw "安装包版本 $fileVer 与 version.py $version 不一致（是不是拿了旧包？）"
}

if (-not $Gh) {
  $cmd = Get-Command gh -ErrorAction SilentlyContinue
  $Gh = if ($cmd) { $cmd.Source } elseif ($env:JIURI_GH) { $env:JIURI_GH } else { throw '找不到 gh CLI：加进 PATH，或用 -Gh / 环境变量 JIURI_GH 指定 gh.exe' }
}

# 线上 latest 的版本：新版本必须更大
$tag = "v$version"
$online = $null
$existing = & $Gh api "repos/$Repo/releases" --jq 'map(select(.draft == false and .prerelease == false))[0].tag_name' 2>$null
if ($LASTEXITCODE -ne 0) { throw '无法读取发布仓库，先检查 gh 登录与仓库权限；不把鉴权失败当首次发布' }
if ($existing -and $existing -ne 'null') {
  $onlineDir = Join-Path $env:TEMP ("jiuri-online-" + [guid]::NewGuid().ToString('N'))
  New-Item -ItemType Directory -Path $onlineDir | Out-Null
  & $Gh release download $existing --repo $Repo --pattern latest.json --dir $onlineDir
  if ($LASTEXITCODE -ne 0) { throw '线上版本存在但更新清单读取失败' }
  $online = Get-Content -LiteralPath (Join-Path $onlineDir 'latest.json') -Raw -Encoding utf8 | ConvertFrom-Json
}
if ($online -and $online.version) {
  $a = [version]$version; $b = [version]$online.version
  if ($a -le $b) { throw "版本 $version 不比线上 latest $($online.version) 新；先改 backend/jiuri/version.py 的 APP_VERSION" }
}

$asset = "JiuriAIEdit_Setup_$version.exe"
$stage = Join-Path ([IO.Path]::GetTempPath()) "jiuri-release-$version"
if (Test-Path $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
New-Item -ItemType Directory $stage | Out-Null
$assetPath = Join-Path $stage $asset
Copy-Item -LiteralPath $Installer -Destination $assetPath
$sha = (Get-FileHash -LiteralPath $assetPath -Algorithm SHA256).Hash.ToLowerInvariant()
$commit = (& git -C $Root rev-parse --short HEAD).Trim()
if (-not $Notes) { $Notes = "九日AI剪辑 $version（$buildId，$commit）" }

$manifest = [ordered]@{
  schema = 'jiuri-update/1'
  version = $version
  buildId = $buildId
  commit = $commit
  asset = $asset
  sha256 = $sha
  size = $item.Length
  notes = $Notes
  publishedAt = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
}
$manifestPath = Join-Path $stage 'latest.json'
$manifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $manifestPath -Encoding utf8NoBOM
"$sha  $asset" | Set-Content -LiteralPath (Join-Path $stage 'SHA256SUMS.txt') -Encoding utf8NoBOM

Write-Host "repo=$Repo tag=$tag asset=$asset size=$([math]::Round($item.Length/1MB,1))MB sha256=$sha"
Get-Content -LiteralPath $manifestPath
if ($DryRun) { Write-Host "DryRun：未上传。产物在 $stage"; exit 0 }

& $Gh release view $tag --repo $Repo *> $null
if ($LASTEXITCODE -eq 0) { throw "release $tag 已存在；同一版本不重复发布，请升版本号" }

$notesFile = Join-Path $stage 'notes.md'
Set-Content -LiteralPath $notesFile -Value "$Notes`n`n- 构建：$buildId（$commit）`n- SHA256：``$sha``" -Encoding utf8NoBOM
& $Gh release create $tag $assetPath $manifestPath (Join-Path $stage 'SHA256SUMS.txt') `
  --repo $Repo --title "九日AI剪辑 $version" --notes-file $notesFile --latest
if ($LASTEXITCODE -ne 0) { throw "gh release create 失败（exit $LASTEXITCODE）" }

# 私有仓库经 gh 的凭据管理回读，不把令牌写到命令或日志。
$verifyDir = Join-Path $stage 'verify'
New-Item -ItemType Directory -Path $verifyDir | Out-Null
& $Gh release download $tag --repo $Repo --pattern latest.json --dir $verifyDir
if ($LASTEXITCODE -ne 0) { throw '发布后的更新清单下载验证失败' }
$check = Get-Content -LiteralPath (Join-Path $verifyDir 'latest.json') -Raw -Encoding utf8 | ConvertFrom-Json
if ($check.version -ne $version -or $check.sha256 -ne $sha) {
  throw "回读 latest.json 不一致：线上 version=$($check.version) sha256=$($check.sha256)"
}
Write-Host "PUBLISHED $tag → https://github.com/$Repo/releases/tag/$tag"
Remove-Item -LiteralPath $stage -Recurse -Force
exit 0
