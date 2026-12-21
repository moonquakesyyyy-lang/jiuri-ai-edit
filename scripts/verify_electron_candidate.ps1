# -*- coding: utf-8 -*-
<#
.SYNOPSIS
  校验 Electron 候选包（P6 / R2-02）。

.DESCRIPTION
  结构检查 → asar 内容检查 → exe 版本信息 → 打包后 GUI 冒烟（Playwright）。
  只读候选目录，不改任何产物。

  分类口径（独立验收 A2 的修复点）：
    * 结果用 PASS / FAIL / BLOCKED / ENV_CONFLICT / NOT_RUN 五态表达，带 phase、
      error_code、process_exit_code、evidence_refs；
    * normal 启动失败或未知非零退出 **默认 FAIL**，不再一律写成环境冲突；
    * 只有「命中已知环境签名」且「同一 Electron 二进制的 A/B 沙箱探针支持该结论」时，
      才允许把 normal 判为 ENV_CONFLICT；
    * 结果文件缺失/无效一律 FAIL（不能当成「没证据就不算失败」）；
    * 脚本聚合退出码与子进程退出码分开保存互不覆盖。

  退出码：0 全部必需项 PASS；1 有 FAIL；2 有 BLOCKED；3 有 ENV_CONFLICT；4 有必需项 NOT_RUN。

.PARAMETER CandidateRoot
  候选根，默认 dist\electron-candidate。旧候选不得被本脚本改动。

.PARAMETER WithLegacy
  连原引擎一起验收（会真的启动 legacy，耗时 1-3 分钟）。

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts/verify_electron_candidate.ps1 -RunId repair2-20261029-172500 -EvidenceRoot docs\evidence\repair-round2
#>
[CmdletBinding()]
param(
    [string]$RunId = "",
    [string]$EvidenceRoot = "",
    [string]$CandidateRoot = "",
    [switch]$WithLegacy,
    [switch]$SkipGui,
    [switch]$CompatOnly
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root

Import-Module (Join-Path $Root 'scripts\lib\acceptance-status.psm1') -Force

if (-not $RunId) { $RunId = Get-Date -Format 'yyyyMMdd-HHmmss-fff' }
if (-not $EvidenceRoot) { $EvidenceRoot = Join-Path $Root 'docs\evidence\electron-shell' }
if (-not $CandidateRoot) { $CandidateRoot = Join-Path $Root 'dist\electron-candidate' }
$Evidence = Join-Path $EvidenceRoot $RunId

# 证据根独占：别的 RunId 写过就拒绝，禁止 Force 覆盖旧运行记录
Assert-FreshEvidenceRoot -Path $Evidence -RunId $RunId
New-Item -ItemType Directory -Force -Path $Evidence | Out-Null
$marker = Join-Path $Evidence 'RUNID.txt'
if (-not (Test-Path -LiteralPath $marker)) {
    [System.IO.File]::WriteAllText($marker, $RunId, (New-Object System.Text.UTF8Encoding($false)))
}

$LogPath = Join-Path $Evidence 'p6-verify.log'
Set-Content -LiteralPath $LogPath -Value '' -Encoding UTF8
$Candidate = $CandidateRoot
if (-not [System.IO.Path]::IsPathRooted($Candidate)) { $Candidate = Join-Path $Root $Candidate }
$Unpacked = Join-Path $Candidate 'win-unpacked'
$Python = $env:JIURI_PYTHON
if (-not $Python) { $Python = 'python' }

$Result = New-AcceptanceResult -Script 'verify_electron_candidate.ps1' -RunId $RunId -Target $Candidate

function Log([string]$Message) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $Message
    Write-Host $line
    Add-Content -LiteralPath $LogPath -Value $line -Encoding UTF8
}

function Get-ExpectedVersion {
    <#
    .SYNOPSIS
      读版本单源。`scripts/app_version.py --json` 的键是 `build_id`（下划线），
      历史脚本按 `buildId`（驼峰）取过——那会静默拿到 $null，把「版本一致」判成永远失败。
      这里显式取 `build_id`，兼容驼峰，并在取不到时直接抛错，绝不和 $null 比较。
    #>
    $raw = & $Python (Join-Path $Root 'scripts\app_version.py') --json
    if ($LASTEXITCODE -ne 0) { throw 'E_VERSION_SOURCE: app_version.py 读取失败' }
    $obj = $raw | ConvertFrom-Json
    $buildId = $null
    if ($obj.PSObject.Properties['build_id']) { $buildId = [string]$obj.build_id }
    elseif ($obj.PSObject.Properties['buildId']) { $buildId = [string]$obj.buildId }
    if ([string]::IsNullOrWhiteSpace($buildId)) {
        throw 'E_VERSION_SOURCE_EMPTY: app_version.py 没有给出 build_id，无法比对构建标识'
    }
    if ([string]::IsNullOrWhiteSpace([string]$obj.version)) {
        throw 'E_VERSION_SOURCE_EMPTY: app_version.py 没有给出 version'
    }
    return [ordered]@{ version = [string]$obj.version; build_id = $buildId }
}

function Invoke-Check {
    param(
        [string]$Id,
        [string]$Name,
        [string]$Phase,
        [scriptblock]$Body
    )
    try {
        $detail = & $Body
        Add-AcceptanceCheck -Result $Result -Id $Id -Name $Name -Phase $Phase -Status 'PASS' `
            -Detail ([string]$detail) | Out-Null
        Log ("PASS {0} :: {1}" -f $Name, $detail)
    } catch {
        $message = $_.Exception.Message
        $code = 'E_CHECK_FAILED'
        if ($message -match '^([A-Z_]+):\s*(.*)$') {
            $code = $Matches[1]
            $message = $Matches[2]
        }
        Add-AcceptanceCheck -Result $Result -Id $Id -Name $Name -Phase $Phase -Status 'FAIL' `
            -Detail $message -ErrorCode $code | Out-Null
        Log ("FAIL {0} :: {1} ({2})" -f $Name, $message, $code)
    }
}

# ---------------------------------------------------------------- 子进程探针
function Invoke-LaunchProbe {
    <#
    .SYNOPSIS
      直接 spawn 同一个 Electron 二进制，看它在给定参数下能否活过观察窗口。
      只为拿「同一二进制 + 不同参数」的 A/B 对照证据，不参与产品断言。
    #>
    param(
        [string]$Exe,
        [string[]]$Arguments,
        [int]$ObserveMs = 12000
    )
    $tag = [guid]::NewGuid().ToString('N')
    $outFile = Join-Path $env:TEMP ("r2-probe-out-" + $tag + '.log')
    $errFile = Join-Path $env:TEMP ("r2-probe-err-" + $tag + '.log')
    $started = Get-Date
    $proc = Start-Process -FilePath $Exe -ArgumentList $Arguments -PassThru `
        -RedirectStandardOutput $outFile -RedirectStandardError $errFile `
        -WorkingDirectory (Split-Path -Parent $Exe)
    $deadline = (Get-Date).AddMilliseconds($ObserveMs)
    $exited = $false
    while ((Get-Date) -lt $deadline) {
        if ($proc.HasExited) { $exited = $true; break }
        Start-Sleep -Milliseconds 250
    }
    $exitCode = $null
    if ($exited) {
        try { $exitCode = $proc.ExitCode } catch { $exitCode = $null }
    } else {
        # 观察到窗口内仍存活视为「能起来」，随后按归属 PID 收掉
        try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } catch { }
    }
    $stderr = ''
    if (Test-Path -LiteralPath $errFile) {
        $stderr = (Get-Content -LiteralPath $errFile -Raw -ErrorAction SilentlyContinue)
        Remove-Item -LiteralPath $errFile -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $outFile) { Remove-Item -LiteralPath $outFile -Force -ErrorAction SilentlyContinue }
    return [ordered]@{
        argv        = @($Exe) + @($Arguments)
        arguments   = @($Arguments)
        cwd         = (Split-Path -Parent $Exe)
        exited      = $exited
        exitCode    = $exitCode
        launched    = (-not $exited)
        stderrTail  = if ($stderr) { $stderr.Substring([Math]::Max(0, $stderr.Length - 4000)) } else { '' }
        observedMs  = $ObserveMs
        startedAt   = $started.ToString('o')
    }
}

function Get-NormalLaunchDiagnostics {
    <#
    .SYNOPSIS
      §4.2 同一 Electron 诊断：身份指纹 + 实际 argv/cwd/环境白名单 + A/B 沙箱对照。
    .DESCRIPTION
      A/B 必须是同一个 exe：默认参数 vs 追加 --no-sandbox。
      只有「默认失败 且 去沙箱能起来」才构成环境证据，否则视为产品问题。
    #>
    param([string]$Exe, [string]$DiagnosticsPath)

    $exe = $Exe
    $shell = Join-Path $Unpacked 'jiuri-shell.exe'
    $asar = Join-Path $Unpacked 'resources\app.asar'
    $backend = Join-Path $Unpacked 'resources\backend\jiuri-backend.exe'

    $fp = [ordered]@{}
    foreach ($item in @(@{ k = 'launcher'; p = $exe }, @{ k = 'shell'; p = $shell },
            @{ k = 'asar'; p = $asar }, @{ k = 'backend'; p = $backend })) {
        if (Test-Path -LiteralPath $item.p) {
            $fp[$item.k] = [ordered]@{
                path   = $item.p
                bytes  = (Get-Item -LiteralPath $item.p).Length
                sha256 = (Get-FileHash -LiteralPath $item.p -Algorithm SHA256).Hash.ToLowerInvariant()
            }
        } else {
            $fp[$item.k] = [ordered]@{ path = $item.p; missing = $true }
        }
    }

    $envAllow = [ordered]@{
        ELECTRON_RUN_AS_NODE = $env:ELECTRON_RUN_AS_NODE
        NODE_OPTIONS         = $env:NODE_OPTIONS
        NODE_PATH            = $env:NODE_PATH
        ELECTRON_DISABLE_CRASH_REPORTER = $env:ELECTRON_DISABLE_CRASH_REPORTER
        JIURI_COMPAT_MODE    = $env:JIURI_COMPAT_MODE
        JIURI_SHELL_HEADLESS = $env:JIURI_SHELL_HEADLESS
        JIURI_EXPECT_LEGACY  = $env:JIURI_EXPECT_LEGACY
    }

    Log '诊断：对同一 Electron 二进制做受控 A/B（同 exe、同 data-dir，仅沙箱/GPU flag 不同）'

    # A/B 必须是**受控变量**：
    #   * 同一个可执行文件（jiuri-shell.exe，Electron 本体）；
    #   * 同一组其它参数（含 --data-dir，缺它 main.cjs 会自己退出，探针就失去意义）；
    #   * 唯一差别 = launcher 在 compat 模式下追加的两个 flag。
    # 早期版本用 `--probe-launch=1` 当参数并且滤掉了 --data-dir，导致两轮都不是有效启动，
    # 对照不成立——那种「A/B」不能当环境证据。
    $probeShell = if (Test-Path -LiteralPath $shell) { $shell } else { $exe }
    $probeDataBase = Join-Path $env:TEMP ("r2-probe-data-" + [guid]::NewGuid().ToString('N'))
    $probeDataA = Join-Path $probeDataBase 'a'
    $probeDataB = Join-Path $probeDataBase 'b'
    New-Item -ItemType Directory -Force -Path $probeDataA, $probeDataB | Out-Null

    $commonArgs = @()
    $plain = Invoke-LaunchProbe -Exe $probeShell `
        -Arguments (@("--data-dir=$probeDataA") + $commonArgs) -ObserveMs 12000
    $noSandbox = Invoke-LaunchProbe -Exe $probeShell `
        -Arguments (@("--data-dir=$probeDataB", '--no-sandbox', '--disable-gpu') + $commonArgs) -ObserveMs 12000

    # launcher 层再取一份对照：normal（不追加 flag） vs compat（launcher 自行追加 flag）
    $launcherPlain = Invoke-LaunchProbe -Exe $exe `
        -Arguments @("--data-dir=$probeDataA") -ObserveMs 12000
    $launcherCompat = Invoke-LaunchProbe -Exe $exe `
        -Arguments @("--data-dir=$probeDataB", '--compat-mode') -ObserveMs 12000

    $supportsEnv = [bool]((-not $plain.launched) -and $noSandbox.launched)
    $diagnostics = [ordered]@{
        generatedAt      = (Get-Date).ToString('o')
        exe              = $exe
        probeShellExe    = $probeShell
        controlledVars   = 'same exe, same --data-dir, only --no-sandbox/--disable-gpu differ'
        fingerprints     = $fp
        envAllowList     = $envAllow
        probeShellPlain     = $plain
        probeShellNoSandbox = $noSandbox
        probeLauncherNormal = $launcherPlain
        probeLauncherCompat = $launcherCompat
        supportsEnvConflict = $supportsEnv
        conclusion       = if ($supportsEnv) {
            '同一 Electron 本体：无沙箱 flag 起不来、加 --no-sandbox/--disable-gpu 能起来 → 支持「本机 Chromium 沙箱不可用」这一环境前置条件；仍需干净桌面/安装版复核'
        } else {
            '同一 Electron 本体：受控 A/B 未形成「默认失败/去沙箱成功」对照 → 不构成环境证据，按产品失败处理'
        }
    }
    $json = ConvertTo-Json -InputObject $diagnostics -Depth 8
    [System.IO.File]::WriteAllText($DiagnosticsPath, $json, (New-Object System.Text.UTF8Encoding($false)))
    Log ("诊断结论：{0}" -f $diagnostics.conclusion)
    Log ("A/B: shell default launched={0} exit={1} / shell no-sandbox launched={2} exit={3}" -f `
            $plain.launched, $plain.exitCode, $noSandbox.launched, $noSandbox.exitCode)
    Log ("A/B: launcher normal launched={0} exit={1} / launcher compat launched={2} exit={3}" -f `
            $launcherPlain.launched, $launcherPlain.exitCode, $launcherCompat.launched, $launcherCompat.exitCode)
    if ($plain.stderrTail) { Log ("probe[shell-plain] stderr: " + $plain.stderrTail.Substring(0, [Math]::Min(600, $plain.stderrTail.Length))) }
    if ($noSandbox.stderrTail) { Log ("probe[shell-no-sandbox] stderr: " + $noSandbox.stderrTail.Substring(0, [Math]::Min(600, $noSandbox.stderrTail.Length))) }
    if ($launcherPlain.stderrTail) { Log ("probe[launcher-normal] stderr: " + $launcherPlain.stderrTail.Substring(0, [Math]::Min(600, $launcherPlain.stderrTail.Length))) }
    if ($launcherCompat.stderrTail) { Log ("probe[launcher-compat] stderr: " + $launcherCompat.stderrTail.Substring(0, [Math]::Min(600, $launcherCompat.stderrTail.Length))) }
    Remove-Item -LiteralPath $probeDataBase -Recurse -Force -ErrorAction SilentlyContinue
    return $diagnostics
}

# ---------------------------------------------------------------- 结构检查
Log "RunId=$RunId Candidate=$Candidate"

Invoke-Check -Id 'candidate-dir' -Name '候选目录存在' -Phase 'structure' -Body {
    if (-not (Test-Path -LiteralPath $Unpacked)) { throw "E_MISSING: 缺少 $Unpacked" }
    'win-unpacked 就绪'
}

Invoke-Check -Id 'main-exe' -Name '主程序 exe' -Phase 'structure' -Body {
    # 用户入口是 launcher（小），Electron 本体是 jiuri-shell.exe（大）。
    $exe = Join-Path $Unpacked '九日AI剪辑.exe'
    if (-not (Test-Path -LiteralPath $exe)) { throw 'E_MISSING: 缺少 九日AI剪辑.exe' }
    $size = [math]::Round((Get-Item -LiteralPath $exe).Length / 1KB, 1)
    if ($size -gt 512) { throw "E_LAUNCHER_SIZE: launcher 体积异常（疑似仍是 Electron 本体）: $size KB" }
    $shell = Join-Path $Unpacked 'jiuri-shell.exe'
    if (-not (Test-Path -LiteralPath $shell)) { throw 'E_MISSING: 缺少 jiuri-shell.exe' }
    $shellMb = [math]::Round((Get-Item -LiteralPath $shell).Length / 1MB, 1)
    if ($shellMb -lt 100) { throw "E_SHELL_SIZE: jiuri-shell.exe 体积异常: $shellMb MB" }
    "launcher=$size KB shell=$shellMb MB"
}

Invoke-Check -Id 'asar-thin-shell' -Name 'app.asar 只装薄壳' -Phase 'structure' -Body {
    $asar = Join-Path $Unpacked 'resources\app.asar'
    if (-not (Test-Path -LiteralPath $asar)) { throw 'E_MISSING: 缺少 app.asar' }
    $kb = [math]::Round((Get-Item -LiteralPath $asar).Length / 1KB, 1)
    if ($kb -gt 1024) { throw "E_ASAR_SIZE: app.asar 过大（疑似把前端/后端打进去了）: $kb KB" }
    $script = @'
const asar = require(process.argv[2]);
const files = asar.listPackage(process.argv[3]).map((p) => p.replace(/\\/g, '/'));
console.log(JSON.stringify(files));
'@
    $tmp = Join-Path $env:TEMP ("jiuri-asar-" + [guid]::NewGuid().ToString('N') + '.cjs')
    Set-Content -LiteralPath $tmp -Value $script -Encoding UTF8
    $asarModule = Join-Path $Root 'desktop\electron\node_modules\@electron\asar'
    $raw = & node $tmp $asarModule $asar
    Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    if ($LASTEXITCODE -ne 0) { throw 'E_ASAR_READ: asar 读取失败' }
    $files = $raw | ConvertFrom-Json
    $allowed = @('/main.cjs', '/preload.cjs', '/ipc.cjs', '/backend-client.cjs',
        '/data-root.cjs', '/updater.cjs', '/build-meta.json', '/package.json')
    $unexpected = @($files | Where-Object { $allowed -notcontains $_ })
    if ($unexpected.Count -gt 0) {
        throw ("E_ASAR_EXTRA: asar 含非薄壳文件: " + ($unexpected -join ', '))
    }
    foreach ($required in $allowed) {
        if ($files -notcontains $required) { throw "E_ASAR_MISSING: asar 缺少 $required" }
    }
    "$kb KB / $($files.Count) 个文件"
}

Invoke-Check -Id 'backend-runtime' -Name '后端 exe 与运行时' -Phase 'structure' -Body {
    $backend = Join-Path $Unpacked 'resources\backend'
    $exe = Join-Path $backend 'jiuri-backend.exe'
    if (-not (Test-Path -LiteralPath $exe)) { throw 'E_MISSING: 缺少 jiuri-backend.exe' }
    if (-not (Test-Path -LiteralPath (Join-Path $backend '_internal'))) { throw 'E_MISSING: 缺少 _internal' }
    $dist = Join-Path $backend '_internal\frontend\dist\index.html'
    if (-not (Test-Path -LiteralPath $dist)) { throw 'E_MISSING: 后端未内置前端 dist' }
    $ffmpeg = Join-Path $backend '_internal\tools\ffmpeg\ffmpeg.exe'
    $ffmpegNote = if (Test-Path -LiteralPath $ffmpeg) { 'ffmpeg 已内置' } else { 'ffmpeg 未内置（走系统 PATH）' }
    "exe + _internal + dist；$ffmpegNote"
}

if ($WithLegacy) {
    Invoke-Check -Id 'legacy-layer' -Name 'legacy 兼容层' -Phase 'structure' -Body {
        $legacy = Join-Path $Unpacked 'resources\backend\legacy'
        if (-not (Test-Path -LiteralPath (Join-Path $legacy 'runtime\python\python.exe'))) {
            throw 'E_MISSING: 缺少 legacy 运行时'
        }
        if (-not (Test-Path -LiteralPath (Join-Path $legacy 'app\src\legacy_bootstrap.py'))) {
            throw 'E_MISSING: 缺少 legacy_bootstrap.py'
        }
        'runtime + bootstrap 就绪'
    }
} else {
    Add-AcceptanceCheck -Result $Result -Id 'legacy-layer' -Name 'legacy 兼容层' -Phase 'structure' `
        -Status 'NOT_RUN' -Detail '未加 -WithLegacy，按契约跳过' -Required $false | Out-Null
    Log 'NOT_RUN legacy 兼容层 :: 未加 -WithLegacy'
}

Invoke-Check -Id 'licenses' -Name '许可文件' -Phase 'structure' -Body {
    $lic = Join-Path $Unpacked 'resources\backend\LICENSES\ELECTRON-SHELL-NOTICES.txt'
    if (-not (Test-Path -LiteralPath $lic)) { throw 'E_MISSING: 缺少 ELECTRON-SHELL-NOTICES.txt' }
    '就绪'
}

Invoke-Check -Id 'exe-version' -Name 'exe 版本信息' -Phase 'version' -Body {
    $exe = Join-Path $Unpacked '九日AI剪辑.exe'
    $info = (Get-Item -LiteralPath $exe).VersionInfo
    # 期望值来自版本单源，不在这里写死
    $expected = Get-ExpectedVersion
    if ($info.ProductVersion -notlike "$($expected.version)*") {
        throw "E_VERSION_MISMATCH: ProductVersion=$($info.ProductVersion) 期望前缀 $($expected.version)"
    }
    "ProductVersion=$($info.ProductVersion) FileVersion=$($info.FileVersion)"
}

Invoke-Check -Id 'build-manifest' -Name 'build-manifest.json' -Phase 'version' -Body {
    $manifest = Join-Path $Candidate 'build-manifest.json'
    if (-not (Test-Path -LiteralPath $manifest)) { throw 'E_MISSING: 缺少 build-manifest.json' }
    $data = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
    $expected = Get-ExpectedVersion
    if ($data.appVersion -ne $expected.version) { throw "E_VERSION_MISMATCH: appVersion=$($data.appVersion)" }
    if ($data.buildId -ne $expected.build_id) {
        throw "E_VERSION_MISMATCH: buildId=$($data.buildId) 期望 $($expected.build_id)"
    }
    "version=$($data.appVersion) build=$($data.buildId)"
}

# ---------------------------------------------------------------- GUI 冒烟
if (-not $SkipGui) {
    # 正常入口与兼容模式分两轮跑、分两张结果表：compat 的 PASS 不能算 normal 的 PASS。
    $modes = if ($CompatOnly) { @('compat') } else { @('normal', 'compat') }
    foreach ($mode in $modes) {
        $phase = "gui-$mode"
        $exe = Join-Path $Unpacked '九日AI剪辑.exe'
        $json = Join-Path $Evidence "p4-gui-$mode.json"

        $env:JIURI_RUN_ID = $RunId
        $env:JIURI_EVIDENCE_DIR = $Evidence
        $env:JIURI_APP_EXE = $exe
        $env:JIURI_SHELL_HEADLESS = '1'
        if ($mode -eq 'compat') { $env:JIURI_COMPAT_MODE = '1' } else { Remove-Item Env:JIURI_COMPAT_MODE -ErrorAction SilentlyContinue }
        if ($WithLegacy) { $env:JIURI_EXPECT_LEGACY = '1' } else { $env:JIURI_EXPECT_LEGACY = '0' }
        Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue

        Log ("---- GUI[{0}] 开始 ----" -f $mode)
        & node (Join-Path $Root 'scripts\electron_gui_acceptance.cjs') 2>&1 | ForEach-Object {
            Add-Content -LiteralPath $LogPath -Value $_ -Encoding UTF8
        }
        $childExit = $LASTEXITCODE
        $Result.subprocessExitCodes[$phase] = $childExit
        Log ("GUI[{0}] 子进程退出码 {1}" -f $mode, $childExit)

        $envEvidence = ''
        $diagPath = Join-Path $Evidence "normal-launch-diagnostics.json"
        if ($mode -eq 'normal' -and $childExit -ne 0) {
            # 只有同一 Electron 的 A/B 对照支持「环境因素」时，才把探针文件当环境证据
            $diag = Get-NormalLaunchDiagnostics -Exe $exe -DiagnosticsPath $diagPath
            if ($diag.supportsEnvConflict) { $envEvidence = $diagPath }
        }

        $errorText = ''
        if (Test-Path -LiteralPath $json) {
            try {
                $table = Get-Content -LiteralPath $json -Raw -Encoding UTF8 | ConvertFrom-Json
                if ($table.error) { $errorText = [string]$table.error }
                Log ("GUI[{0}] 表内 pass={1} fail={2}" -f $mode, $table.passed, $table.failed)
            } catch {
                $errorText = 'result table unreadable'
            }
        }

        $verdict = Resolve-ChildStatus -ExitCode $childExit -ResultPath $json `
            -ErrorText $errorText -RequiresResultFile $true -EnvEvidencePath $envEvidence

        $refs = @("p4-gui-$mode.json")
        if ($diagPath -and (Test-Path -LiteralPath $diagPath)) { $refs += 'normal-launch-diagnostics.json' }

        Add-AcceptanceCheck -Result $Result -Id "gui-$mode" -Name "打包后 GUI 冒烟 ($mode)" `
            -Phase $phase -Status $verdict.Status -Detail $verdict.Detail `
            -ErrorCode $verdict.ErrorCode -ProcessExitCode $childExit -EvidenceRefs $refs | Out-Null
        Log ("{0} GUI[{1}] :: {2} {3}" -f $verdict.Status, $mode, $verdict.ErrorCode, $verdict.Detail)
    }
} else {
    Add-AcceptanceCheck -Result $Result -Id 'gui' -Name '打包后 GUI 冒烟' -Phase 'gui' `
        -Status 'NOT_RUN' -Detail '未执行（-SkipGui）' -Required $false | Out-Null
    Log 'NOT_RUN 打包后 GUI 冒烟 :: -SkipGui'
}

# ---------------------------------------------------------------- 聚合
$null = Get-AcceptanceAggregate -Result $Result
$jsonPath = Join-Path $Evidence 'candidate-verify-result.json'
Write-AcceptanceResult -Result $Result -Path $jsonPath

$s = $Result.summary
Log ("SUMMARY pass={0} fail={1} blocked={2} env_conflict={3} not_run={4} gate={5} exit={6}" -f `
        $s.PASS, $s.FAIL, $s.BLOCKED, $s.ENV_CONFLICT, $s.NOT_RUN, $Result.gate, $Result.scriptExitCode)
foreach ($b in $Result.blocking) {
    Log ("BLOCKING {0} [{1}] {2} {3}" -f $b.id, $b.phase, $b.status, $b.errorCode)
}
Log ("RESULT {0}" -f $jsonPath)
exit $Result.scriptExitCode
