# -*- coding: utf-8 -*-
<#
.SYNOPSIS
  在独占目录内构建一个「带当前源码修复」的 Electron 候选包，不覆盖既有候选。

.DESCRIPTION
  与 scripts/build_electron_candidate.ps1 的区别：那个脚本会把产物写进
  dist/electron-candidate、frontend/dist、.pyinstaller，并改写
  desktop/electron/package.json —— 会毁掉上一轮证据引用的旧候选。
  本脚本把每一项隐式写入都显式重定向到 -RunRoot：

    frontend 构建   → dist 由 vite --outDir 指向 <RunRoot>/frontend-dist
                      （另把结果同步进 frontend/dist，因为 PyInstaller spec 只认这个路径；
                        它在 .gitignore 内，属构建产物，不是源码）
    PyInstaller     → --distpath <RunRoot>/backend-stage, --workpath <RunRoot>/pyinstaller
    electron-builder→ 生成的临时 config（directories.output / extraResources 全部重定向）
    launcher        → <RunRoot>/win-unpacked
    build-meta      → 不写工作树；由本脚本核对后直接拷进 app.asar 的 files 列表

  与正式构建的差异（必须如实标注）：
    * 默认不铺 legacy（-WithLegacy 才铺，3.3 GB 复制）。不铺时 GUI 只能证明
      「窗口/布局/壳」层面，不能证明原引擎业务。
    * 不签名、不生成安装器。

.PARAMETER RunRoot
  本轮独占输出根目录，必须不存在或为空；脚本不会删除任何已存在的非本轮目录。

.EXAMPLE
  pwsh -File scripts/build_candidate_isolated.ps1 -RunRoot docs/evidence/repair-round3/build-r3-1
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$RunRoot,
    [string]$Python = "",
    [switch]$SkipFrontend,
    [switch]$SkipBackend,
    [switch]$WithLegacy
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
if ([System.IO.Path]::IsPathRooted($RunRoot)) {
    $RunRoot = [System.IO.Path]::GetFullPath($RunRoot)
} else {
    $RunRoot = [System.IO.Path]::GetFullPath((Join-Path $Root $RunRoot))
}
$LogPath = Join-Path $RunRoot 'build.log'

function Assert-PlainPath([string]$TargetPath) {
    $absolute = [System.IO.Path]::GetFullPath($TargetPath)
    $cursor = $absolute
    while ($cursor) {
        if (Test-Path -LiteralPath $cursor) {
            $item = Get-Item -LiteralPath $cursor -Force
            if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                throw "E_BUILD_REPARSE_PATH: $absolute 包含链接路径 $cursor"
            }
        }
        $parent = Split-Path -Parent $cursor
        if (-not $parent -or $parent -eq $cursor) { break }
        $cursor = $parent
    }
    return $absolute
}

function Assert-RunTarget([string]$TargetPath) {
    $absolute = Assert-PlainPath $TargetPath
    $prefix = $RunRoot.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
    if (-not $absolute.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "E_BUILD_TARGET_OUTSIDE_RUN: $absolute 不在 $RunRoot 内"
    }
    return $absolute
}

$RunRoot = Assert-PlainPath $RunRoot
$volumeRoot = [System.IO.Path]::GetPathRoot($RunRoot).TrimEnd('\', '/')
$rootAbsolute = [System.IO.Path]::GetFullPath($Root).TrimEnd('\', '/')
if ($RunRoot.TrimEnd('\', '/') -eq $volumeRoot -or
    $RunRoot.TrimEnd('\', '/') -eq $rootAbsolute -or
    $rootAbsolute.StartsWith($RunRoot.TrimEnd('\', '/') + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "E_BUILD_RUNROOT: $RunRoot 必须是专用构建目录"
}

function Log([string]$Message) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $Message
    Write-Host $line
    Add-Content -LiteralPath $LogPath -Value $line -Encoding UTF8
}

# ---- 归属检查：只允许写本轮独占目录，绝不删除别人的东西 --------------------
if (Test-Path -LiteralPath $RunRoot) {
    $existing = @(Get-ChildItem -LiteralPath $RunRoot -Force -ErrorAction Stop)
    if ($existing.Count -gt 0) {
        throw "E_RUNROOT_NOT_EMPTY: $RunRoot 已有内容，拒绝复用（避免覆盖既有证据/候选）"
    }
} else {
    New-Item -ItemType Directory -Force -Path $RunRoot | Out-Null
}
$ownerPath = Join-Path $RunRoot '.build-owner.json'
[System.IO.File]::WriteAllText($ownerPath,
    (@{ runRoot = $RunRoot; startedAt = (Get-Date).ToString('o'); script = 'build_candidate_isolated' } | ConvertTo-Json),
    (New-Object System.Text.UTF8Encoding($false)))

if (-not $Python) { $Python = $env:JIURI_PYTHON; if (-not $Python) { $Python = 'python' } }

$FrontendStage = Join-Path $RunRoot 'frontend-dist'
$BackendStage = Join-Path $RunRoot 'backend-stage'
# electron-builder 会在 directories.output 下自建 win-unpacked，
# 所以 output 给独立子目录，避免出现 output\win-unpacked\win-unpacked 这种套娃。
$BuildOutput = Join-Path $RunRoot 'output'
$Unpacked = Join-Path $BuildOutput 'win-unpacked'
$ShellDir = Join-Path $Root 'desktop\electron'
$BuilderConfig = Join-Path $RunRoot 'electron-builder.isolated.yml'

Log "RunRoot=$RunRoot"
Log "WithLegacy=$WithLegacy"

function Invoke-Native([string]$Exe, [string[]]$Arguments, [string]$WorkDir = $Root) {
    Log ("RUN  {0} {1}" -f $Exe, ($Arguments -join ' '))
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    Push-Location -LiteralPath $WorkDir
    try {
        & $Exe @Arguments 2>&1 | ForEach-Object {
            $text = if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { [string]$_ }
            Add-Content -LiteralPath $LogPath -Value $text -Encoding UTF8
        }
        $code = $LASTEXITCODE
    } finally {
        Pop-Location
        $ErrorActionPreference = $previous
    }
    if ($code -ne 0) { throw ("{0} 退出码 {1}" -f $Exe, $code) }
}

# ---------------------------------------------------------------- 1. 版本核对
Log '---- 1. 版本单一来源 ----'
$raw = & $Python (Join-Path $Root 'scripts\app_version.py') --json
if ($LASTEXITCODE -ne 0) { throw 'app_version.py 读取失败' }
$version = $raw | ConvertFrom-Json
Log ("version={0} build={1}" -f $version.version, $version.build_id)
if ($version.version -notmatch '^\d+\.\d+\.\d+$') { throw "APP_VERSION 格式非法: $($version.version)" }

$metaPath = Join-Path $ShellDir 'build-meta.json'
$node = (Get-Command node -ErrorAction Stop).Source
& $node (Join-Path $Root 'scripts\electron_shell_meta.cjs') --check | Out-Null
if ($LASTEXITCODE -ne 0) {
    # 只生成到临时位置再比对，不擅自改写工作树里的 build-meta.json
    throw 'E_BUILD_META_STALE: desktop/electron/build-meta.json 与版本单源不一致，请先人工确认是否重新生成'
}
$meta = Get-Content -LiteralPath $metaPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($meta.appVersion -ne $version.version) { throw "build-meta appVersion=$($meta.appVersion) 期望 $($version.version)" }
if ($meta.buildId -ne $version.build_id) { throw "build-meta buildId=$($meta.buildId) 期望 $($version.build_id)" }
Log ("meta appVersion={0} buildId={1}" -f $meta.appVersion, $meta.buildId)

# ---------------------------------------------------------------- 2. 前端
if (-not $SkipFrontend) {
    Log '---- 2. 前端构建（隔离输出） ----'
    Invoke-Native $node @(
        (Join-Path $Root 'frontend\node_modules\vite\bin\vite.js'), 'build',
        '--outDir', $FrontendStage, '--emptyOutDir'
    ) (Join-Path $Root 'frontend')
    if (-not (Test-Path (Join-Path $FrontendStage 'index.html'))) { throw '前端隔离产物缺失' }
    # PyInstaller spec 只从 frontend/dist 读，同步一份到那个被 .gitignore 覆盖的构建目录
    $trackedDist = Join-Path $Root 'frontend\dist'
    $null = Assert-RunTarget $FrontendStage
    $checkedDist = Assert-PlainPath $trackedDist
    $expectedDist = [System.IO.Path]::GetFullPath((Join-Path $Root 'frontend\dist'))
    if (-not $checkedDist.Equals($expectedDist, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "E_BUILD_FRONTEND_TARGET: $checkedDist 不是本项目 frontend/dist"
    }
    if (Test-Path -LiteralPath $trackedDist) {
        $gi = & git -C $Root check-ignore --quiet frontend/dist 2>&1
        if ($LASTEXITCODE -ne 0) { throw 'E_DIST_TRACKED: frontend/dist 未被忽略，拒绝覆盖' }
    }
    New-Item -ItemType Directory -Force -Path $trackedDist | Out-Null
    $rc = Join-Path $env:SystemRoot 'System32\robocopy.exe'
    & $rc $FrontendStage $trackedDist /MIR /NFL /NDL /NJH /NJS | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "同步 frontend/dist 失败，robocopy 退出码 $LASTEXITCODE" }
    Log '前端产物已就绪（frontend/dist 为忽略项，属构建产物）'
}

# ---------------------------------------------------------------- 3. 后端
if (-not $SkipBackend) {
    Log '---- 3. PyInstaller 后端（隔离输出） ----'
    Invoke-Native $Python @(
        '-m', 'PyInstaller', (Join-Path $Root 'packaging\jiuri-backend.spec'),
        '--noconfirm', '--clean',
        '--distpath', $BackendStage,
        '--workpath', (Join-Path $RunRoot 'pyinstaller')
    )
    $exe = Join-Path $BackendStage 'jiuri-backend\jiuri-backend.exe'
    if (-not (Test-Path $exe)) { throw "后端 exe 缺失: $exe" }
    Log ("backend exe = {0} MB" -f [math]::Round((Get-Item $exe).Length / 1MB, 1))
}

# ---------------------------------------------------------------- 4. electron-builder
Log '---- 4. electron-builder --dir（临时 config，全部重定向） ----'
# 先把路径规整成 yaml 能吃的正斜杠形式，避免在 here-string 里做 -replace 解析歧义
function AsYamlPath([string]$p) { return ($p -replace '\\', '/') }
$yamlOutput = AsYamlPath $BuildOutput
$yamlBuildResources = AsYamlPath (Join-Path $Root 'packaging')
$yamlBackend = AsYamlPath (Join-Path $BackendStage 'jiuri-backend')
$yamlIcon = AsYamlPath (Join-Path $Root 'assets\app.ico')
$configText = @"
appId: Jiuri.JiuriAIEdit.Desktop.2
productName: 九日AI剪辑
copyright: Copyright © 2026 Jiuri
asar: true
directories:
  output: $yamlOutput
  buildResources: $yamlBuildResources
files:
  - main.cjs
  - preload.cjs
  - ipc.cjs
  - backend-client.cjs
  - data-root.cjs
  - updater.cjs
  - build-meta.json
  - package.json
extraResources:
  - from: $yamlBackend
    to: backend
    filter:
      - "**/*"
win:
  target:
    - dir
  icon: $yamlIcon
  signAndEditExecutable: true
  requestedExecutionLevel: asInvoker
"@
[System.IO.File]::WriteAllText($BuilderConfig, $configText, (New-Object System.Text.UTF8Encoding($false)))
Log "临时 config: $BuilderConfig"

$env:ELECTRON_RUN_AS_NODE = $null
$builderCli = Join-Path $ShellDir 'node_modules\electron-builder\cli.js'
if (-not (Test-Path $builderCli)) { throw "electron-builder cli 缺失: $builderCli" }
Invoke-Native $node @($builderCli, '--dir', '--win', '--x64', '--config', $BuilderConfig) $ShellDir

$appExe = Join-Path $Unpacked '九日AI剪辑.exe'
if (-not (Test-Path $appExe)) { throw "候选 exe 缺失: $appExe" }
$backendExe = Join-Path $Unpacked 'resources\backend\jiuri-backend.exe'
if (-not (Test-Path $backendExe)) { throw "resources/backend 缺失: $backendExe" }
if (-not (Test-Path (Join-Path $Unpacked 'resources\app.asar'))) { throw 'app.asar 缺失' }

# ---------------------------------------------------------------- 5. launcher
Log '---- 5. launcher 编译与壳改名 ----'
$shellExe = Join-Path $Unpacked 'jiuri-shell.exe'
if (-not (Test-Path $shellExe)) {
    $null = Assert-RunTarget $appExe
    $null = Assert-RunTarget $shellExe
    Move-Item -LiteralPath $appExe -Destination $shellExe -Force
    Log 'Electron 本体已改名 jiuri-shell.exe'
}
Invoke-Native $Python @(
    (Join-Path $Root 'scripts\electron_launcher_build.py'), '--out', $Unpacked
)
if (-not (Test-Path $appExe)) { throw "launcher 编译失败: $appExe" }
Log ("jiuri-shell.exe={0} MB launcher={1} KB" -f `
        [math]::Round((Get-Item $shellExe).Length / 1MB, 1),
    [math]::Round((Get-Item $appExe).Length / 1KB, 1))

# ---------------------------------------------------------------- 6. legacy（可选）
if ($WithLegacy) {
    Log '---- 6. legacy 铺入 ----'
    $target = Join-Path $Unpacked 'resources\backend\legacy'
    $null = Assert-RunTarget $target
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    $rc = Join-Path $env:SystemRoot 'System32\robocopy.exe'
    & $rc (Join-Path $Root 'legacy') $target /MIR /MT:16 /R:1 /W:1 /NFL /NDL /NJH /NJS | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "legacy 复制失败，robocopy 退出码 $LASTEXITCODE" }
    if (-not (Test-Path (Join-Path $target 'runtime\python\python.exe'))) { throw 'legacy 运行时缺失' }
    $bootstrapTarget = Join-Path $target 'app\src\legacy_bootstrap.py'
    $null = Assert-RunTarget $bootstrapTarget
    Copy-Item -LiteralPath (Join-Path $Root 'legacy_compat\legacy_bootstrap.py') -Destination $bootstrapTarget -Force
    Invoke-Native $Python @(
        (Join-Path $Root 'scripts\precompile_legacy.py'), $target,
        '--json', (Join-Path $RunRoot 'legacy-precompile.json')
    )
    Log 'legacy 铺入完成'
} else {
    Log '---- 6. legacy 未铺入（-WithLegacy 才铺）----'
}

# ---------------------------------------------------------------- 6b. 许可文件（与正式构建一致）
Log '---- 6b. 许可文件 ----'
$licTarget = Join-Path $Unpacked 'resources\backend\LICENSES'
New-Item -ItemType Directory -Force -Path $licTarget | Out-Null
Copy-Item -LiteralPath (Join-Path $Root 'packaging\LICENSES\ELECTRON-SHELL-NOTICES.txt') `
    -Destination (Join-Path $licTarget 'ELECTRON-SHELL-NOTICES.txt') -Force
Log 'ELECTRON-SHELL-NOTICES.txt 已铺入'

# ---------------------------------------------------------------- 7. 主体指纹
Log '---- 7. 主体指纹 ----'
$hashes = [ordered]@{}
foreach ($rel in @('九日AI剪辑.exe', 'jiuri-shell.exe', 'resources\app.asar', 'resources\backend\jiuri-backend.exe')) {
    $full = Join-Path $Unpacked $rel
    if (Test-Path -LiteralPath $full) {
        $hashes[$rel] = (Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash
    }
}
if ($WithLegacy) {
    $bootstrapRel = 'resources\backend\legacy\app\src\legacy_bootstrap.py'
    $hashes[$bootstrapRel] = (Get-FileHash -LiteralPath (Join-Path $Unpacked $bootstrapRel) -Algorithm SHA256).Hash
}
$manifest = [ordered]@{
    runRoot    = $RunRoot
    appVersion = $version.version
    buildId    = $version.build_id
    builtAt    = (Get-Date).ToString('o')
    legacyStaged = [bool]$WithLegacy
    isolated   = $true
    files      = $hashes
}
$manifestPath = Join-Path $RunRoot 'build-manifest.json'
[System.IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 6),
    (New-Object System.Text.UTF8Encoding($false)))
# verify_electron_candidate.ps1 按 <CandidateRoot>\build-manifest.json + <CandidateRoot>\win-unpacked 取，
# 这里 CandidateRoot = $BuildOutput，放一份同内容副本
[System.IO.File]::WriteAllText((Join-Path $BuildOutput 'build-manifest.json'), ($manifest | ConvertTo-Json -Depth 6),
    (New-Object System.Text.UTF8Encoding($false)))
Log "build-manifest.json = $manifestPath（副本在 $BuildOutput，供 verify -CandidateRoot 使用）"
Log ("DONE candidate={0}" -f $Unpacked)
Log "NOTE 本候选未签名、未生成安装器；legacy 是否铺入见 legacyStaged。"
