# -*- coding: utf-8 -*-
<#
.SYNOPSIS
  第二轮修复（R2）基线冻结：新 RunId、独占证据根、源码/工具/候选身份指纹。

.DESCRIPTION
  只读采集，不改任何产品源码、不改旧证据、不 reset / 不 commit。
  证据根已存在时直接退出（退出码 3），绝不 Force 覆盖旧运行记录。

  产物（EvidenceRoot\RunId\baseline\）：
    git-head.txt / git-status.txt / git-status-count.txt / git-diff-stat.txt
    git-diff.patch / source-hashes.json / toolchain.json / host.json
    candidate-identity.json / installer-identity.json

.EXAMPLE
  powershell -NoProfile -File scripts/capture_repair2_baseline.ps1 -RunId repair2-20261029-172500
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$RunId,
    [string]$EvidenceRoot = ''
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root

if (-not $EvidenceRoot) { $EvidenceRoot = Join-Path $Root 'docs\evidence\repair-round2' }
$Evidence = Join-Path $EvidenceRoot $RunId

if (Test-Path -LiteralPath $Evidence) {
    Write-Host "REFUSE 证据根已存在，拒绝覆盖：$Evidence" -ForegroundColor Red
    exit 3
}

$Baseline = Join-Path $Evidence 'baseline'
$dirs = @(
    $Baseline,
    (Join-Path $Evidence 'corrections'),
    (Join-Path $Evidence 'repro'),
    (Join-Path $Evidence 'gate-tests'),
    (Join-Path $Evidence 'backend'),
    (Join-Path $Evidence 'frontend'),
    (Join-Path $Evidence 'product-hypit'),
    (Join-Path $Evidence 'lifecycle'),
    (Join-Path $Evidence 'visual'),
    (Join-Path $Evidence 'packaging'),
    (Join-Path $Evidence 'installed')
)
foreach ($d in $dirs) { New-Item -ItemType Directory -Force -Path $d | Out-Null }

function Write-Text([string]$Path, [string]$Text) {
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Text, $enc)
}

function Rel([string]$Full) {
    return $Full.Substring($Root.Length).TrimStart('\') -replace '\\', '/'
}

Set-Content -LiteralPath (Join-Path $Evidence 'RUNID.txt') -Value $RunId -Encoding UTF8

# ---------------------------------------------------------------- Git 身份
$head = (& git rev-parse HEAD).Trim()
Write-Text (Join-Path $Baseline 'git-head.txt') ($head + "`n")

$status = & git status --porcelain=v1 -uall
Write-Text (Join-Path $Baseline 'git-status.txt') (($status -join "`n") + "`n")
$statusCount = if ($null -eq $status) { 0 } else { @($status).Count }

# 折叠口径（未跟踪目录只算一条）：与 r18 历史 202/214 同一口径，便于跨轮对照。
$statusPlain = & git status --porcelain=v1
Write-Text (Join-Path $Baseline 'git-status-plain.txt') (($statusPlain -join "`n") + "`n")
$statusPlainCount = if ($null -eq $statusPlain) { 0 } else { @($statusPlain).Count }

# 按 XY 分类计数：数量只作摘要，保护依据是路径清单 + diff + 哈希。
$byKind = [ordered]@{}
foreach ($line in @($status)) {
    if (-not $line -or $line.Length -lt 2) { continue }
    $xy = $line.Substring(0, 2)
    if ($byKind.Contains($xy)) { $byKind[$xy]++ } else { $byKind[$xy] = 1 }
}
$statusSummary = [ordered]@{
    head                = $head
    plainCount          = $statusPlainCount
    uallCount           = $statusCount
    byXY                = $byKind
    note                = 'uall 展开未跟踪目录内每个文件；plain 把未跟踪目录折叠为一条。两者都含本轮证据输出目录，不做排除。数量仅作摘要。'
    plainFile           = 'git-status-plain.txt'
    uallFile            = 'git-status.txt'
}
Write-Text (Join-Path $Baseline 'git-status-summary.json') (ConvertTo-Json -InputObject $statusSummary -Depth 4)
Write-Text (Join-Path $Baseline 'git-status-count.txt') ("plain=$statusPlainCount uall=$statusCount`n")

# 已跟踪文件的改动摘要 + 完整 diff（未跟踪文件不在 diff 里，靠 source-hashes.json）
$diffStat = & git diff --stat
Write-Text (Join-Path $Baseline 'git-diff-stat.txt') (($diffStat -join "`n") + "`n")
$diff = & git diff
Write-Text (Join-Path $Baseline 'git-diff.patch') (($diff -join "`n") + "`n")

# ---------------------------------------------------------------- 源码指纹
# 只列本轮施工实际会碰到的文件（不扫全仓库）
$ScopeFiles = @(
    'backend/jiuri/agent_session_service.py',
    'backend/jiuri/agent_session_api.py',
    'backend/jiuri/db.py',
    'backend/jiuri/redaction.py',
    'backend/jiuri/legacy_hypit.py',
    'backend/jiuri/legacy_api.py',
    'backend/jiuri/version.py',
    'backend/jiuri/paths.py',
    'frontend/src/App.vue',
    'frontend/src/components/common/Sidebar.vue',
    'frontend/src/views/HypitView.vue',
    'frontend/src/stores/agent-session-store.ts',
    'scripts/verify_electron_candidate.ps1',
    'scripts/verify_installer.ps1',
    'scripts/electron_gui_acceptance.cjs',
    'scripts/verify_gui_view_matrix.cjs',
    'scripts/build_electron_candidate.ps1',
    'scripts/build_electron_installer.ps1',
    'scripts/verify_hypit_local_build.py',
    'packaging/installer-electron.iss'
)

$entries = @()
foreach ($rel in $ScopeFiles) {
    $full = Join-Path $Root ($rel -replace '/', '\')
    if (-not (Test-Path -LiteralPath $full)) {
        $entries += [ordered]@{ path = $rel; exists = $false; sha256 = $null; bytes = $null }
        continue
    }
    $item = Get-Item -LiteralPath $full
    $entries += [ordered]@{
        path   = $rel
        exists = $true
        sha256 = (Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash.ToLowerInvariant()
        bytes  = $item.Length
    }
}
Write-Text (Join-Path $Baseline 'source-hashes.json') (ConvertTo-Json -InputObject $entries -Depth 4)

# 未跟踪判定：便于判断旧实现能否从 Git HEAD 取回
# git ls-files 对未跟踪路径会走 stderr，ErrorActionPreference=Stop 下会被当成终止错误，
# 所以这一段显式降级为 Continue，只看退出码。
$tracked = @()
$savedEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
foreach ($rel in $ScopeFiles) {
    $null = & git ls-files --error-unmatch $rel 2>&1
    $code = $LASTEXITCODE
    $tracked += [ordered]@{ path = $rel; tracked = [bool]($code -eq 0) }
}
$ErrorActionPreference = $savedEap
Write-Text (Join-Path $Baseline 'source-tracked.json') (ConvertTo-Json -InputObject $tracked -Depth 4)

# ---------------------------------------------------------------- 工具链
$iscc = @(
    (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
    (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1

$pyExe = $env:JIURI_PYTHON
if (-not $pyExe) { $pyExe = 'python' }

$toolchain = [ordered]@{
    capturedAt   = (Get-Date).ToString('o')
    pwsh         = $PSVersionTable.PSVersion.ToString()
    powershellEd = $PSVersionTable.PSEdition
    python       = (& $pyExe -V 2>&1 | Out-String).Trim()
    node         = (& node -v 2>&1 | Out-String).Trim()
    npm          = (& npm --version 2>&1 | Out-String).Trim()
    iscc         = $iscc
    os           = (Get-CimInstance Win32_OperatingSystem).Caption
    osVersion    = (Get-CimInstance Win32_OperatingSystem).Version
}
Write-Text (Join-Path $Baseline 'toolchain.json') (ConvertTo-Json -InputObject $toolchain -Depth 4)

# ---------------------------------------------------------------- 宿主身份
$session = 'unknown'
try {
    $session = (Get-Process -Id $PID).SessionId
} catch { }
$host_ = [ordered]@{
    user            = "$env:USERDOMAIN\$env:USERNAME"
    computer        = $env:COMPUTERNAME
    sessionId       = $session
    userProfile     = $env:USERPROFILE
    localAppData    = $env:LOCALAPPDATA
    temp            = $env:TEMP
    isElevated      = ([Security.Principal.WindowsPrincipal]`
        [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    note            = '宿主日常安装与真实用户数据保持原样；本文件只记录身份，不做隔离结论'
}
Write-Text (Join-Path $Baseline 'host.json') (ConvertTo-Json -InputObject $host_ -Depth 4)

# ---------------------------------------------------------------- 候选身份
$candidate = Join-Path $Root 'dist\electron-candidate'
$cand = [ordered]@{ candidateRoot = $candidate; exists = (Test-Path -LiteralPath $candidate) }
if ($cand.exists) {
    $manifest = Join-Path $candidate 'build-manifest.json'
    if (Test-Path -LiteralPath $manifest) {
        $cand.manifestSha256 = (Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash.ToLowerInvariant()
        $data = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
        $cand.appVersion = $data.appVersion
        $cand.buildId = $data.buildId
        $cand.builtAt = $data.builtAt
    }
    $exe = Join-Path $candidate 'win-unpacked\九日AI剪辑.exe'
    if (Test-Path -LiteralPath $exe) {
        $cand.launcherSha256 = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
        $cand.launcherProductVersion = (Get-Item -LiteralPath $exe).VersionInfo.ProductVersion
        $cand.launcherBytes = (Get-Item -LiteralPath $exe).Length
    }
    $shell = Join-Path $candidate 'win-unpacked\jiuri-shell.exe'
    if (Test-Path -LiteralPath $shell) {
        $cand.shellSha256 = (Get-FileHash -LiteralPath $shell -Algorithm SHA256).Hash.ToLowerInvariant()
        $cand.shellBytes = (Get-Item -LiteralPath $shell).Length
    }
    $asar = Join-Path $candidate 'win-unpacked\resources\app.asar'
    if (Test-Path -LiteralPath $asar) {
        $cand.asarSha256 = (Get-FileHash -LiteralPath $asar -Algorithm SHA256).Hash.ToLowerInvariant()
        $cand.asarBytes = (Get-Item -LiteralPath $asar).Length
    }
}
Write-Text (Join-Path $Baseline 'candidate-identity.json') (ConvertTo-Json -InputObject $cand -Depth 4)

# ---------------------------------------------------------------- 安装器身份
$inst = [ordered]@{ searched = @() }
$searchDirs = @(
    (Join-Path $Root 'dist\electron-candidate\installer'),
    (Join-Path $Root 'dist\electron-remediation'),
    (Join-Path $Root 'dist\installer-payload')
)
$found = @()
foreach ($d in $searchDirs) {
    $inst.searched += $d
    if (Test-Path -LiteralPath $d) {
        $found += @(Get-ChildItem -LiteralPath $d -Filter '*_electron.exe' -Recurse -File `
                -ErrorAction SilentlyContinue)
    }
}
$inst.count = $found.Count
$inst.items = @($found | Sort-Object LastWriteTime -Descending | Select-Object -First 5 | ForEach-Object {
        [ordered]@{
            path          = (Rel $_.FullName)
            bytes         = $_.Length
            lastWriteTime = $_.LastWriteTime.ToString('o')
            sha256        = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
            productVersion = $_.VersionInfo.ProductVersion
        }
    })
Write-Text (Join-Path $Baseline 'installer-identity.json') (ConvertTo-Json -InputObject $inst -Depth 6)

# ---------------------------------------------------------------- 汇总
Write-Host ("BASELINE runId={0}" -f $RunId)
Write-Host ("HEAD={0}" -f $head)
Write-Host ("status entries={0}" -f $statusCount)
Write-Host ("scope files hashed={0}" -f @($entries).Count)
Write-Host ("evidence={0}" -f $Evidence)
exit 0
