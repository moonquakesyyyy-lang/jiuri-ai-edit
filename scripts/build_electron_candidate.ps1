# -*- coding: utf-8 -*-
<#
.SYNOPSIS
  构建九日AI剪辑 Electron 候选包（P5）。

.DESCRIPTION
  顺序：版本核对 → 前端构建 → PyInstaller 后端 → electron-builder --dir →
  legacy 铺入 → 结构自检 → 写 build-manifest.json。
  只写 dist/electron-candidate，不碰 dist/artifacts。

.PARAMETER RunId
  证据目录名；缺省用时间戳。

.PARAMETER SkipLegacy
  跳过 legacy 铺入（只做结构验证时用；正式候选不要加）。

.EXAMPLE
  pwsh -File scripts/build_electron_candidate.ps1 -RunId 20261028-010714-691
#>
[CmdletBinding()]
param(
    [string]$RunId = "",
    [string]$Python = "",
    [switch]$SkipFrontend,
    [switch]$SkipBackend,
    [switch]$SkipElectron,
    [switch]$SkipLegacy,
    [switch]$ReuseLegacy
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root

if (-not $RunId) { $RunId = Get-Date -Format 'yyyyMMdd-HHmmss-fff' }
$Evidence = Join-Path $Root "docs\evidence\electron-shell\$RunId"
New-Item -ItemType Directory -Force -Path $Evidence | Out-Null
$LogPath = Join-Path $Evidence 'p5-build.log'
$script:StepNo = 0

function Log([string]$Message) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $Message
    Write-Host $line
    Add-Content -LiteralPath $LogPath -Value $line -Encoding UTF8
}

function Step([string]$Name, [scriptblock]$Body) {
    $script:StepNo++
    Log ("STEP {0} {1}" -f $script:StepNo, $Name)
    $started = Get-Date
    & $Body
    $elapsed = [int]((Get-Date) - $started).TotalSeconds
    Log ("OK   {0} ({1}s)" -f $Name, $elapsed)
}

function Invoke-Native([string]$Exe, [string[]]$Arguments, [string]$WorkDir = $Root) {
    Log ("RUN  {0} {1}" -f $Exe, ($Arguments -join ' '))
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'   # 原生 stderr 在 Stop 模式下会被当成终止错误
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

if (-not $Python) {
    $Python = $env:JIURI_PYTHON
    if (-not $Python) { $Python = 'python' }
}

$Candidate = Join-Path $Root 'dist\electron-candidate'
$BackendStage = Join-Path $Candidate 'backend-stage\jiuri-backend'
$Unpacked = Join-Path $Candidate 'win-unpacked'
$ShellDir = Join-Path $Root 'desktop\electron'

Log "RunId=$RunId Root=$Root Python=$Python"
Log "Candidate=$Candidate"

# ---------------------------------------------------------------- 1. 版本
$version = $null
Step '版本单一来源核对' {
    $raw = & $Python (Join-Path $Root 'scripts\app_version.py') --json
    if ($LASTEXITCODE -ne 0) { throw 'app_version.py 读取失败' }
    $script:VersionInfo = $raw | ConvertFrom-Json
    $version = $script:VersionInfo
    Log ("version={0} build={1}" -f $version.version, $version.build_id)
    # 版本号不在这里写死：唯一来源是 backend/jiuri/version.py，这里只校验形状。
    if ($version.version -notmatch '^\d+\.\d+\.\d+$') {
        throw "APP_VERSION 格式非法: $($version.version)"
    }
    if ($version.build_id -notmatch '^r\d+\.[A-Za-z0-9._-]+$') {
        throw "BUILD_ID 格式非法: $($version.build_id)"
    }

    $pkgPath = Join-Path $ShellDir 'package.json'
    $pkg = Get-Content -LiteralPath $pkgPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($pkg.version -ne $version.version) {
        Log ("同步 package.json version: {0} -> {1}" -f $pkg.version, $version.version)
        $pkg.version = $version.version
        [System.IO.File]::WriteAllText($pkgPath, ($pkg | ConvertTo-Json -Depth 20) + "`n", (New-Object System.Text.UTF8Encoding($false)))
    }
    foreach ($dep in @('electron', 'electron-builder', 'playwright')) {
        $locked = $pkg.devDependencies.$dep
        if (-not $locked) { throw "package.json 缺少 $dep" }
        if ($locked -match '[\^~]') { throw "$dep 版本必须是精确版本，实际 $locked" }
    }
    Log ("electron={0} builder={1} playwright={2}" -f $pkg.devDependencies.electron,
        $pkg.devDependencies.'electron-builder', $pkg.devDependencies.playwright)
}

# ---------------------------------------------------------------- 2. 前端
if (-not $SkipFrontend) {
    Step '前端构建 (vue-tsc + vite build)' {
        Invoke-Native 'npm.cmd' @('run', 'build') (Join-Path $Root 'frontend')
        if (-not (Test-Path (Join-Path $Root 'frontend\dist\index.html'))) {
            throw '前端构建产物缺失'
        }
    }
} else {
    Log 'SKIP 前端构建'
}

# ---------------------------------------------------------------- 3. 后端
if (-not $SkipBackend) {
    Step 'PyInstaller 后端 (guardian + worker)' {
        if (Test-Path $BackendStage) { Remove-Item -Recurse -Force $BackendStage }
        Invoke-Native $Python @(
            '-m', 'PyInstaller', 'packaging/jiuri-backend.spec',
            '--noconfirm', '--clean',
            '--distpath', (Join-Path $Candidate 'backend-stage'),
            '--workpath', (Join-Path $Root '.pyinstaller\electron-backend')
        )
        $exe = Join-Path $BackendStage 'jiuri-backend.exe'
        if (-not (Test-Path $exe)) { throw "后端 exe 缺失: $exe" }
        $size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
        Log "backend exe = $size MB"
    }
} else {
    Log 'SKIP 后端打包'
}

# ---------------------------------------------------------------- 3.5 壳元数据
# build-meta.json 必须先进 app.asar，main.cjs 启动时读它做版本绑定。
Step '壳元数据 build-meta.json' {
    $node = (Get-Command node -ErrorAction Stop).Source
    & $node (Join-Path $Root 'scripts\electron_shell_meta.cjs') --check | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Log 'build-meta.json 与版本单源不一致，重新生成'
        & $node (Join-Path $Root 'scripts\electron_shell_meta.cjs') | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'electron_shell_meta.cjs 生成失败' }
    }
    $metaPath = Join-Path $ShellDir 'build-meta.json'
    if (-not (Test-Path $metaPath)) { throw "build-meta.json 缺失: $metaPath" }
    $meta = Get-Content -LiteralPath $metaPath -Raw -Encoding UTF8 | ConvertFrom-Json
    # Step 的脚本块在子作用域里跑，$version 出了块就是 $null，这里读 $script:VersionInfo
    $want = $script:VersionInfo
    if ($meta.appVersion -ne $want.version) { throw "build-meta appVersion=$($meta.appVersion) 期望 $($want.version)" }
    if ($meta.buildId -ne $want.build_id) { throw "build-meta buildId=$($meta.buildId) 期望 $($want.build_id)" }
    Log ("meta appVersion={0} buildId={1}" -f $meta.appVersion, $meta.buildId)
}

# ---------------------------------------------------------------- 4. Electron
if (-not $SkipElectron) {
    Step 'electron-builder --dir' {
        $env:ELECTRON_RUN_AS_NODE = $null
        $legacyBackup = Join-Path $Candidate 'legacy-backup'
        $legacyLive = Join-Path $Unpacked 'resources\backend\legacy'
        if ($ReuseLegacy -and (Test-Path $legacyLive)) {
            if (Test-Path $legacyBackup) { Remove-Item -Recurse -Force $legacyBackup }
            Move-Item -LiteralPath $legacyLive -Destination $legacyBackup
            Log 'legacy 已暂存，重建后原样移回'
        }
        if (Test-Path $Unpacked) { Remove-Item -Recurse -Force $Unpacked }
        Invoke-Native 'npm.cmd' @('run', 'pack:dir') $ShellDir
        $appExe = Join-Path $Unpacked '九日AI剪辑.exe'
        if (-not (Test-Path $appExe)) { throw "候选 exe 缺失: $appExe" }
        $backendExe = Join-Path $Unpacked 'resources\backend\jiuri-backend.exe'
        if (-not (Test-Path $backendExe)) { throw "resources/backend 缺失: $backendExe" }
        $asar = Join-Path $Unpacked 'resources\app.asar'
        if (-not (Test-Path $asar)) { throw "app.asar 缺失: $asar" }
        Log ("app.asar = {0} KB" -f [math]::Round((Get-Item $asar).Length / 1KB, 1))
    }
} else {
    Log 'SKIP electron-builder'
}

# ---------------------------------------------------------------- 4.5 launcher
# Electron 本体改名 jiuri-shell.exe，用户看到的名字由维护中的 launcher 提供。
# 这样「正常入口绝不悄悄加 --no-sandbox」才有唯一落点。
Step 'launcher 编译与 exe 改名' {
    $shellExe = Join-Path $Unpacked 'jiuri-shell.exe'
    $launcherExe = Join-Path $Unpacked '九日AI剪辑.exe'
    if (Test-Path $shellExe) {
        Log 'jiuri-shell.exe 已存在（重复构建），跳过改名'
    } elseif (Test-Path $launcherExe) {
        Move-Item -LiteralPath $launcherExe -Destination $shellExe -Force
        Log 'Electron 本体已改名 jiuri-shell.exe'
    } else {
        throw "候选目录既没有 jiuri-shell.exe 也没有 九日AI剪辑.exe"
    }
    Invoke-Native $Python @(
        (Join-Path $Root 'scripts\electron_launcher_build.py'),
        '--output', $launcherExe
    )
    if (-not (Test-Path $launcherExe)) { throw "launcher 编译失败: $launcherExe" }
    $shellMb = [math]::Round((Get-Item $shellExe).Length / 1MB, 1)
    $launcherKb = [math]::Round((Get-Item $launcherExe).Length / 1KB, 1)
    Log ("jiuri-shell.exe = {0} MB, launcher = {1} KB" -f $shellMb, $launcherKb)
}

# ---------------------------------------------------------------- 5. legacy
if (-not $SkipLegacy) {
    Step 'legacy 兼容层铺入 resources/backend/legacy' {
        $source = Join-Path $Root 'legacy'
        $target = Join-Path $Unpacked 'resources\backend\legacy'
        $legacyBackup = Join-Path $Candidate 'legacy-backup'
        if (-not (Test-Path $source)) { throw 'legacy/ 不存在' }
        if ($ReuseLegacy -and (Test-Path $legacyBackup)) {
            if (Test-Path $target) { Remove-Item -Recurse -Force $target }
            Move-Item -LiteralPath $legacyBackup -Destination $target
            Log 'legacy 从暂存区移回（未重新复制）'
        } else {
            New-Item -ItemType Directory -Force -Path $target | Out-Null
            $rcArgs = @($source, $target, '/MIR', '/MT:16', '/R:1', '/W:1', '/NFL', '/NDL', '/NJH', '/NJS')
            Log ("RUN  robocopy {0}" -f ($rcArgs -join ' '))
            $robocopy = Join-Path $env:SystemRoot 'System32\robocopy.exe'
            if (-not (Test-Path $robocopy)) { $robocopy = 'robocopy' }
            & $robocopy @rcArgs | Out-Null
            $code = $LASTEXITCODE
            if ($code -ge 8) { throw "robocopy 失败，退出码 $code" }
        }
        if (-not (Test-Path (Join-Path $target 'runtime\python\python.exe'))) {
            throw 'legacy 运行时缺失'
        }
        # ReuseLegacy只复用大型第三方运行时，维护中的代码/模板/默认配置每次强制刷新。
        # 否则旧目录原样移回会把修复后的源码静默换回旧版。
        foreach ($item in Get-ChildItem -LiteralPath (Join-Path $source 'app\src') -Filter '*.py' -File) {
            Copy-Item -LiteralPath $item.FullName -Destination (Join-Path $target ('app\src\' + $item.Name)) -Force
        }
        Copy-Item -LiteralPath (Join-Path $Root 'legacy_compat\legacy_bootstrap.py') `
            -Destination (Join-Path $target 'app\src\legacy_bootstrap.py') -Force
        Copy-Item -LiteralPath (Join-Path $source 'config.ini') -Destination (Join-Path $target 'config.ini') -Force
        foreach ($template in @('koubo', 'ranking', 'street')) {
            $templateTarget = Join-Path $target ('hypit-templates\' + $template)
            New-Item -ItemType Directory -Force -Path $templateTarget | Out-Null
            foreach ($name in @('template.json', 'main.svml', 'main.svrun', 'recipes.svs')) {
                Copy-Item -LiteralPath (Join-Path $source ('hypit-templates\' + $template + '\' + $name)) `
                    -Destination (Join-Path $templateTarget $name) -Force
            }
        }
        Log 'legacy 铺入完成，受维护源码/模板/配置已刷新'
    }
    # 原引擎冷启动的最大一块：包里没有字节码，每次启动都重编上千个 .py（实测 import web_server
    # 3.0s→1.7s，首次 12s）。在源码刷新之后编译，保证 pyc 与随包源码一致。
    Step '原引擎字节码预编译 (precompile_legacy.py)' {
        Invoke-Native $Python @(
            (Join-Path $Root 'scripts\precompile_legacy.py'),
            (Join-Path $Unpacked 'resources\backend\legacy'),
            '--json', (Join-Path $Evidence 'legacy-precompile.json')
        )
    }
} else {
    Log 'SKIP legacy 铺入（结构验证模式）'
}

# ---------------------------------------------------------------- 6. 许可与清单
Step '许可文件与 build-manifest.json' {
    $licTarget = Join-Path $Unpacked 'resources\backend\LICENSES'
    New-Item -ItemType Directory -Force -Path $licTarget | Out-Null
    Copy-Item -LiteralPath (Join-Path $Root 'packaging\LICENSES\ELECTRON-SHELL-NOTICES.txt') `
        -Destination (Join-Path $licTarget 'ELECTRON-SHELL-NOTICES.txt') -Force

    $files = @(
        '九日AI剪辑.exe',
        'jiuri-shell.exe',
        'resources\app.asar',
        'resources\backend\jiuri-backend.exe'
    )
    $hashes = @{}
    foreach ($rel in $files) {
        $full = Join-Path $Unpacked $rel
        if (Test-Path $full) {
            $hashes[$rel] = (Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash
        }
    }
    $manifest = [ordered]@{
        runId = $RunId
        appVersion = $script:VersionInfo.version
        buildId = $script:VersionInfo.build_id
        builtAt = (Get-Date).ToString('o')
        legacyStaged = (-not $SkipLegacy)
        files = $hashes
    }
    $manifestJson = $manifest | ConvertTo-Json -Depth 6
    [System.IO.File]::WriteAllText((Join-Path $Candidate 'build-manifest.json'), $manifestJson, (New-Object System.Text.UTF8Encoding($false)))
    Log 'build-manifest.json 已写入'
}

# ---------------------------------------------------------------- 7. 发版门禁
# R1（newbie-20261030-1506）：前端新、后端 exe 旧 → 素材扫描 405、Agent 对话 404。
# 静态查 PYZ 模块/路由/版本，再用 worker 协议实机起后端探测 health 与关键路由。
Step '门禁：前后端同批对齐 (verify_release_alignment.py)' {
    Invoke-Native $Python @(
        (Join-Path $Root 'scripts\verify_release_alignment.py'),
        '--target', $Unpacked,
        '--json', (Join-Path $Evidence 'release-alignment.json')
    )
}

Log "DONE candidate=$Candidate"
