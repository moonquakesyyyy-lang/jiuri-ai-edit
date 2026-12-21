# 一键构建：测试 → FFmpeg 校验 → 前端构建（存在才做）→ PyInstaller → 冒烟/真实出片自检 → 安装包 → 绿色 ZIP → SHA256
# 用法： powershell -ExecutionPolicy Bypass -File scripts\build.ps1 [-Version <APP_VERSION>]
#   -Version 省略即取 backend\jiuri\version.py 的 APP_VERSION；显式传入必须与源码一致，否则构建报错。
param(
    [string]$Version = "",
    [switch]$SkipTests,
    [switch]$SkipInstaller,
    [switch]$SkipFfmpeg,
    [switch]$UseFfmpegCache,
    [switch]$SkipLegacy,
    [switch]$RestageLegacy
)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$artifacts = Join-Path $root "dist\artifacts"
$appDir = Join-Path $root "dist\九日AI剪辑"
$exeName = "九日AI剪辑.exe"
$sourceVersion = ((Select-String -Path (Join-Path $root "backend\jiuri\version.py") -Pattern '^APP_VERSION\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value)
if (-not $sourceVersion) { throw "无法从 backend/jiuri/version.py 读取源码版本" }
if (-not $Version) { $Version = $sourceVersion }
if ($Version -ne $sourceVersion) { throw "构建版本 $Version 与源码版本 $sourceVersion 不一致" }

function Step($name) { Write-Host "`n===== $name =====" -ForegroundColor Cyan }

# 启动随包 exe 并等它退出，返回退出码。
# 用 .NET Process 而不是 Start-Process，三个原因（都是实测踩出来的）：
#  1) UseShellExecute=$false 走 CreateProcess；Start-Process 默认走 ShellExecute，
#     未签名 exe 会弹「打开文件 - 安全警告」模态框，无人值守构建永久卡住
#     （表现为日志停在「5/7 冒烟」、构建进程无子进程、无任何报错）。
#  2) 带 -RedirectStandardOutput 时 PS5.1 的 Start-Process -PassThru 拿不到 ExitCode（实测为 $null），
#     会让 `$code -ne 0` 把成功的冒烟误判成失败；.NET Process 能可靠取到。
#  3) 异步读输出，避免管道缓冲区写满把子进程卡死；WaitForExit(ms) 提供硬超时。
function Invoke-Child($exe, $argList, $outLog, $errLog, $seconds, $label) {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $exe
    $psi.Arguments = (($argList | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' ')
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    $null = $proc.Start()
    $outTask = $proc.StandardOutput.ReadToEndAsync()
    $errTask = $proc.StandardError.ReadToEndAsync()
    if (-not $proc.WaitForExit($seconds * 1000)) {
        try { $proc.Kill() } catch { }
        throw "$label 超时（${seconds}s），可能弹出了错误对话框"
    }
    $proc.WaitForExit()   # 确保异步流读完
    $out = ""; $err = ""
    try { $out = $outTask.Result } catch { }
    try { $err = $errTask.Result } catch { }
    if ($outLog) { Set-Content -Path $outLog -Value $out -Encoding UTF8 }
    if ($errLog) { Set-Content -Path $errLog -Value $err -Encoding UTF8 }
    return $proc.ExitCode
}

Step "0/7 清理"
# Preserve previously released archives if the new candidate fails a build gate.
Remove-Item -Recurse -Force (Join-Path $root "build"), $appDir -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $artifacts | Out-Null

if (-not $SkipTests) {
    Step "1/7 测试"
    python -m pytest tests -q
    if ($LASTEXITCODE -ne 0) { throw "测试失败，终止构建（不做带病发布）" }
} else {
    Write-Warning "已跳过测试（-SkipTests），产物仅限本机调试"
}

if (-not $SkipFfmpeg) {
    Step "2/7 获取并校验 FFmpeg"
    & (Join-Path $PSScriptRoot "fetch_ffmpeg.ps1") -UseCache:$UseFfmpegCache
    if ($LASTEXITCODE -ne 0) { throw "FFmpeg 准备失败" }
} else {
    Write-Warning "已跳过 FFmpeg（-SkipFfmpeg）"
}

Step "3/7 前端构建"
$frontend = Join-Path $root "frontend"
if (Test-Path (Join-Path $frontend "package.json")) {
    Push-Location $frontend
    try {
        if (Test-Path "pnpm-lock.yaml") {
            pnpm install --frozen-lockfile; if ($LASTEXITCODE -ne 0) { throw "pnpm install 失败" }
            pnpm run build; if ($LASTEXITCODE -ne 0) { throw "前端构建失败" }
        } else {
            npm ci; if ($LASTEXITCODE -ne 0) { npm install }
            npm run build; if ($LASTEXITCODE -ne 0) { throw "前端构建失败" }
        }
    } finally { Pop-Location }
} else {
    Write-Warning "未找到 frontend/package.json：本次产物使用 desktop/fallback 最小验证页。正式发布必须指向 frontend/dist。"
}

Step "3.5/7 原引擎兼容运行时 staging"
# 原引擎（原 bch_* + 原 web_server + 原 Web 工作台）必须随包分发，
# 不能让产物回头去读 D:\新 上的旧工程绝对路径。
$legacySrc = Join-Path $root "legacy"
if ($SkipLegacy) {
    Write-Warning "已跳过原引擎兼容运行时（-SkipLegacy）：产物只有 v2 基础引擎"
} else {
    if ($RestageLegacy -or -not (Test-Path (Join-Path $legacySrc "app\src\legacy_bootstrap.py"))) {
        python (Join-Path $PSScriptRoot "stage_legacy.py")
        if ($LASTEXITCODE -ne 0) { throw "原引擎兼容运行时 staging 失败" }
    }
    if (-not (Test-Path (Join-Path $legacySrc "runtime\python\python.exe"))) {
        throw "兼容运行时缺失：$legacySrc\runtime\python\python.exe"
    }
    if (-not (Test-Path (Join-Path $legacySrc "VERSION.json"))) {
        throw "兼容运行时缺少 VERSION.json（无法核对引擎版本）"
    }
    # Always refresh our thin compatibility entry, even when the large runtime
    # is cached; otherwise a rebuilt desktop can silently ship the old adapter.
    Copy-Item (Join-Path $root "legacy_compat\legacy_bootstrap.py") (Join-Path $legacySrc "app\src\legacy_bootstrap.py") -Force
    python (Join-Path $PSScriptRoot "prepare_hypit_runtime.py") --legacy-root $legacySrc
    if ($LASTEXITCODE -ne 0) { throw "Hypit 独立候选未就绪；请在构建机准备随包浏览器，不允许回退系统 Chrome" }
    $legacyMb = [math]::Round(((Get-ChildItem $legacySrc -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), 1)
    Write-Host "兼容运行时: $legacySrc ($legacyMb MB)"

    # 换目录可用性门禁：随包解释器必须搬走后仍能导入，不依赖构建机路径
    Write-Host "[门禁] 运行时搬移自检（Python + Kino）…"
    python (Join-Path $PSScriptRoot "verify_runtime_relocation.py") --legacy-root $legacySrc
    if ($LASTEXITCODE -ne 0) { throw "随包运行时搬移后导入失败：交付包换目录不可用" }
}

Step "4/7 PyInstaller onedir"
python -m PyInstaller --noconfirm --clean (Join-Path $root "packaging\jiuri.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 打包失败" }
if (-not (Test-Path (Join-Path $appDir $exeName))) { throw "未生成 $exeName" }

if (-not $SkipLegacy) {
    Step "4.5/7 原引擎兼容运行时入包"
    $dst = Join-Path $appDir "legacy"
    Remove-Item $dst -Recurse -Force -ErrorAction SilentlyContinue
    $robocopy = Join-Path $env:SystemRoot "System32\Robocopy.exe"
    if (Test-Path $robocopy) {
        & $robocopy $legacySrc $dst /E /NFL /NDL /NJH /NJS /R:1 /W:1 | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "兼容运行时复制进包失败（robocopy=$LASTEXITCODE）" }
    } else {
        Copy-Item $legacySrc $dst -Recurse -Force
    }
    if (-not (Test-Path (Join-Path $dst "app\src\legacy_bootstrap.py"))) { throw "产物缺少 legacy\app\src\legacy_bootstrap.py" }
    $null = New-Item -ItemType Directory -Force (Join-Path $dst "data"),(Join-Path $dst "素材"),(Join-Path $dst "输出")
    Write-Host "已入包: $dst"
}
Copy-Item (Join-Path $root "README.md") $appDir -Force
# 首次运行说明 + 随包自检（纯文本，用户双击即用；不进 PyInstaller）
$extras = Join-Path $root "packaging\extras"
if (Test-Path $extras) { Copy-Item (Join-Path $extras "*") $appDir -Force }
Copy-Item (Join-Path $root "packaging\LICENSES") $appDir -Recurse -Force
# 交付文档随包：使用说明 + 迁移三件套 + 迁移报告，让产物自带说明书，
# 而不是"文档只躺在仓库里、用户拿到包看不到"。
$docsSrc = Join-Path $root "docs"
if (Test-Path $docsSrc) {
    $docsDst = Join-Path $appDir "docs"
    New-Item -ItemType Directory -Force $docsDst | Out-Null
    $docNames = @("使用说明.md", "migration-report.md", "migration-inventory.md", "migration-progress.md", "migration-decisions.md")
    $copied = @()
    foreach ($doc in $docNames) {
        $src = Join-Path $docsSrc $doc
        if (Test-Path $src) { Copy-Item $src $docsDst -Force; $copied += $doc }
    }
    if ($copied.Count -eq 0) { Write-Warning "docs 下未找到任何交付文档，包内将缺少使用说明" }
    else { Write-Host "已入包文档: $($copied -join ', ')" }
}
# WebView2 离线运行时：构建期取官方 standalone 安装器（钉 sha256 + 微软签名），随包进目录。
python (Join-Path $root "scripts\fetch_webview2_runtime.py")
if ($LASTEXITCODE -ne 0) { throw "随包 WebView2 离线运行时准备失败" }
$wv2Src = Join-Path $root "packaging\redist\WebView2"
$wv2Dst = Join-Path $appDir "redist\WebView2"
New-Item -ItemType Directory -Force $wv2Dst | Out-Null
Copy-Item (Join-Path $wv2Src "MicrosoftEdgeWebView2RuntimeInstallerX64.exe") $wv2Dst -Force
Copy-Item (Join-Path $wv2Src "webview2.json") $wv2Dst -Force
if (-not (Test-Path (Join-Path $wv2Dst "MicrosoftEdgeWebView2RuntimeInstallerX64.exe"))) { throw "产物缺少 redist\WebView2 离线运行时" }

Step "5/7 冒烟：产物自带运行时自检"
$smokeRoot = Join-Path $root ".smoke"
Remove-Item -Recurse -Force $smokeRoot -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $smokeRoot | Out-Null
$smokeData = Join-Path $smokeRoot "data"
$smokeJson = Join-Path $smokeRoot "result.json"
# Do not terminate an unrelated user editing session; each smoke process below
# is tracked and cleaned by its own PID.

$code = Invoke-Child (Join-Path $appDir $exeName) `
    @("--smoke", "--smoke-out", $smokeJson, "--data-dir", $smokeData) `
    (Join-Path $smokeRoot "smoke-stdout.log") (Join-Path $smokeRoot "smoke-stderr.log") 120 "健康自检"
if ($code -ne 0) {
    $errLog = Join-Path $smokeRoot "smoke-stderr.log"
    if (Test-Path $errLog) { Write-Host "--- 冒烟 stderr ---"; Get-Content $errLog -Tail 20 }
    throw "打包产物自检失败（exit=$code），日志: $smokeData\logs\desktop.log"
}
if (-not (Test-Path $smokeJson)) { throw "打包产物未输出自检结果" }
$smoke = Get-Content $smokeJson -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host ($smoke | ConvertTo-Json -Compress)
if (-not $smoke.ok) { throw "打包产物健康检查未通过" }
if (-not $smoke.ffmpeg) { throw "打包产物未找到随包 FFmpeg" }
if (-not $SkipLegacy) {
    if (-not $smoke.legacy) { throw "打包产物未报告原引擎状态（应含 legacy 段）" }
    if (-not $smoke.legacy.ready) { throw "打包产物原引擎未就绪：$($smoke.legacy.error) 日志 $smokeData\logs\legacy-service.log" }
    if ($smoke.legacy.module_count -ne 21) { throw "打包产物原引擎模块数异常：$($smoke.legacy.module_count)（基线 21）" }
    if (-not $smoke.legacy.session_auth) { throw "原引擎会话认证未启用" }
    if (-not $smoke.legacy.packaged_dependencies.hypit.self_contained) { throw "Hypit 执行依赖或候选仍含包外路径" }
    if (-not $smoke.legacy.packaged_dependencies.kino.ok) { throw "Kino 随包解释器/模块探测失败" }
    Write-Host "[冒烟] 原引擎 $($smoke.legacy.source_version) 模块 $($smoke.legacy.module_count) @ $($smoke.legacy.base_url)"
}
# 门禁：必须是随包 ffmpeg，不能是系统 PATH 顶包（否则干净环境会挂）
$bundled = Join-Path $appDir "_internal\tools\ffmpeg\ffmpeg.exe"
if (-not (Test-Path $bundled)) { throw "打包产物缺少随包 FFmpeg：$bundled" }
if ($smoke.ffmpegPath -and -not ($smoke.ffmpegPath.ToLower().StartsWith($appDir.ToLower()))) {
    throw "产物使用的是系统 FFmpeg（$($smoke.ffmpegPath)），不是随包版本"
}

Write-Host "[冒烟] 端到端真实出片自检…"
$selfJson = Join-Path $smokeRoot "selftest.json"
$selfOut = Join-Path $smokeRoot "selftest-out"
$code = Invoke-Child (Join-Path $appDir $exeName) `
    @("--selftest", "--smoke-out", $selfJson, "--selftest-out", $selfOut, "--data-dir", $smokeData) `
    (Join-Path $smokeRoot "selftest-stdout.log") (Join-Path $smokeRoot "selftest-stderr.log") 300 "端到端自检"
if ($code -ne 0) {
    $errLog = Join-Path $smokeRoot "selftest-stderr.log"
    if (Test-Path $errLog) { Write-Host "--- 自检 stderr ---"; Get-Content $errLog -Tail 20 }
    throw "端到端自检失败（exit=$code）"
}
$self = Get-Content $selfJson -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host ($self | ConvertTo-Json -Compress)
if (-not $self.ok) { throw "端到端自检未通过" }

Step "6/7 安装包"
$null = New-Item -ItemType Directory -Force $artifacts
if (-not $SkipInstaller) {
    $iscc = @(
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $iscc) { $iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source }
    if ($iscc) {
        # Inno only ships a flat bootstrap; the complete deep tree is written by
        # the in-package Node unpacker. The manifest must match THIS onedir.
        $payloadDir = Join-Path $root "dist\installer-payload"
        Remove-Item -Recurse -Force $payloadDir -ErrorAction SilentlyContinue
        python (Join-Path $root "scripts\build_installer_payload.py") --source $appDir --output $payloadDir
        if ($LASTEXITCODE -ne 0) { throw "完整安装 payload 准备失败" }
        & $iscc (Join-Path $root "packaging\installer.iss") "/DAppVersion=$Version" "/DPayloadDir=$payloadDir"
        if ($LASTEXITCODE -ne 0) { throw "Inno Setup 编译失败" }
    } else {
        Write-Warning "未找到 Inno Setup（ISCC.exe）。跳过安装包，仅产出绿色版。"
    }
} else {
    Write-Warning "已跳过安装包（-SkipInstaller）"
}

Step "7/7 绿色版 + SHA256"
& (Join-Path $PSScriptRoot "pack_portable.ps1") -AppDir $appDir -Artifacts $artifacts -Version $Version
if ($LASTEXITCODE -ne 0) { throw "绿色版打包失败（exit=$LASTEXITCODE）" }

Step "门禁：前后端同批对齐"
# R1（newbie-20261030-1506）：前端新、后端 exe 旧时界面仍显示「引擎就绪」。
# pywebview 布局只做静态检查（PYZ 模块 / 路由常量 / 版本 / 前端 build-info.json）。
python (Join-Path $PSScriptRoot "verify_release_alignment.py") --target $appDir --json (Join-Path $artifacts "release-alignment.json")
if ($LASTEXITCODE -ne 0) {
    Write-Host "发版门禁失败（exit=$LASTEXITCODE）：产物不得发布，详见 $artifacts\release-alignment.json" -ForegroundColor Red
    exit 1
}

Write-Host "`n产物目录: $artifacts" -ForegroundColor Green
Get-ChildItem $artifacts | Select-Object Name, Length | Format-Table -AutoSize

exit 0




