# -*- coding: utf-8 -*-
<#
.SYNOPSIS
  校验 Electron 安装器（P6 补充 / R2-03 前置）：产物 → 静默安装 → 启动冒烟 → 卸载。

.DESCRIPTION
  只操作显式指定的临时安装目录，不动用户已安装的程序与用户数据。

  R2-02 / S1 修正（对照独立验收 A3、施工方案 §4.3）：
    * **移除「目标存在就递归删除」的默认行为**：测试目标预存在则直接 BLOCKED 退出，
      不删任何不属于本轮的东西；
    * 安装目录由本脚本创建时写入归属标记 `.r2-owner.json`，清理只认本轮 RunId 的目录；
    * 失败时保留安装日志与诊断，先正规卸载再清理确认归属的临时目录；
    * 结果用 PASS / FAIL / BLOCKED / ENV_CONFLICT / NOT_RUN 五态，带 phase、error_code、
      process_exit_code、evidence_refs；脚本聚合退出码与子进程退出码分开保存。

  退出码：0 全部必需项 PASS；1 有 FAIL；2 有 BLOCKED；3 有 ENV_CONFLICT；4 有必需项 NOT_RUN。

.PARAMETER Modes
  安装后启动冒烟要跑哪些模式。默认只跑 compat（保持既有行为）；
  传 normal 或 both 会把正常入口也如实测一遍（可能 ENV_CONFLICT，只有带证据才成立）。

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\verify_installer.ps1 -RunId repair2-20261029-172500 -EvidenceRoot docs\evidence\repair-round2
#>
[CmdletBinding()]
param(
    [string]$RunId = "",
    [string]$SetupPath = "",
    [string]$EvidenceRoot = "",
    [string]$InstallDir = "",
    [string]$CandidateRoot = "",
    [ValidateSet('compat', 'normal', 'both')][string]$Modes = 'compat',
    [switch]$SkipInstall,
    [switch]$SkipGui
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root

Import-Module (Join-Path $Root 'scripts\lib\acceptance-status.psm1') -Force

if (-not $RunId) { $RunId = Get-Date -Format 'yyyyMMdd-HHmmss-fff' }
if (-not $EvidenceRoot) { $EvidenceRoot = Join-Path $Root 'docs\evidence\electron-shell' }
$Evidence = Join-Path $EvidenceRoot $RunId

Assert-FreshEvidenceRoot -Path $Evidence -RunId $RunId
New-Item -ItemType Directory -Force -Path $Evidence | Out-Null
$marker = Join-Path $Evidence 'RUNID.txt'
if (-not (Test-Path -LiteralPath $marker)) {
    [System.IO.File]::WriteAllText($marker, $RunId, (New-Object System.Text.UTF8Encoding($false)))
}

$LogPath = Join-Path $Evidence 'p6-installer.log'
Set-Content -LiteralPath $LogPath -Value '' -Encoding UTF8
$Python = $env:JIURI_PYTHON
if (-not $Python) { $Python = 'python' }

$Result = New-AcceptanceResult -Script 'verify_installer.ps1' -RunId $RunId -Target $InstallDir

function Log([string]$Message) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $Message
    Write-Host $line
    Add-Content -LiteralPath $LogPath -Value $line -Encoding UTF8
}

function Invoke-Check {
    param([string]$Id, [string]$Name, [string]$Phase, [scriptblock]$Body,
        [bool]$Required = $true)
    try {
        $detail = & $Body
        Add-AcceptanceCheck -Result $Result -Id $Id -Name $Name -Phase $Phase -Status 'PASS' `
            -Detail ([string]$detail) -Required $Required | Out-Null
        Log ("PASS {0} :: {1}" -f $Name, $detail)
    } catch {
        $message = $_.Exception.Message
        $code = 'E_CHECK_FAILED'
        if ($message -match '^([A-Z_]+):\s*(.*)$') {
            $code = $Matches[1]
            $message = $Matches[2]
        }
        Add-AcceptanceCheck -Result $Result -Id $Id -Name $Name -Phase $Phase -Status 'FAIL' `
            -Detail $message -ErrorCode $code -Required $Required | Out-Null
        Log ("FAIL {0} :: {1} ({2})" -f $Name, $message, $code)
    }
}

function Get-ExpectedVersion {
    $raw = & $Python (Join-Path $Root 'scripts\app_version.py') --json
    if ($LASTEXITCODE -ne 0) { throw 'E_VERSION_SOURCE: app_version.py 读取失败' }
    $obj = $raw | ConvertFrom-Json
    $buildId = $null
    if ($obj.PSObject.Properties['build_id']) { $buildId = [string]$obj.build_id }
    elseif ($obj.PSObject.Properties['buildId']) { $buildId = [string]$obj.buildId }
    if ([string]::IsNullOrWhiteSpace([string]$obj.version)) {
        throw 'E_VERSION_SOURCE_EMPTY: app_version.py 没有给出 version'
    }
    return [ordered]@{ version = [string]$obj.version; build_id = $buildId }
}

function Invoke-LaunchProbeSafe {
    <#
    .SYNOPSIS
      直接 spawn 安装版 exe，看它在给定参数下能否活过观察窗口（只为拿 A/B 对照）。
    #>
    param([string]$Exe, [string[]]$Arguments, [int]$ObserveMs = 12000)
    $tag = [guid]::NewGuid().ToString('N')
    $errFile = Join-Path $env:TEMP ("r2-probe-err-" + $tag + '.log')
    $outFile = Join-Path $env:TEMP ("r2-probe-out-" + $tag + '.log')
    $info = [ordered]@{
        argv = @($Exe) + @($Arguments); arguments = @($Arguments)
        cwd = (Split-Path -Parent $Exe); exited = $true; exitCode = $null
        launched = $false; stderrTail = ''; observedMs = $ObserveMs
        startedAt = (Get-Date).ToString('o')
    }
    try {
        $proc = Start-Process -FilePath $Exe -ArgumentList $Arguments -PassThru `
            -RedirectStandardOutput $outFile -RedirectStandardError $errFile `
            -WorkingDirectory (Split-Path -Parent $Exe)
        # 取一次 Handle，否则进程退出后 ExitCode 读成 null
        $null = $proc.Handle
        $deadline = (Get-Date).AddMilliseconds($ObserveMs)
        while ((Get-Date) -lt $deadline) {
            if ($proc.HasExited) { $info.exited = $true; break }
            $info.exited = $false
            Start-Sleep -Milliseconds 250
        }
        if ($info.exited) {
            try { $info.exitCode = $proc.ExitCode } catch { }
        } else {
            $info.launched = $true
            # 必须收整棵进程树：只杀壳会留下 backend/worker/legacy python 占住安装目录，卸载残留
            $tk = Join-Path $env:SystemRoot 'System32\taskkill.exe'
            try { & $tk /T /F /PID $proc.Id 2>&1 | Out-Null } catch { }
            Start-Sleep -Milliseconds 1500
        }
    } catch {
        $info.error = $_.Exception.Message
    }
    if (Test-Path -LiteralPath $errFile) {
        $text = Get-Content -LiteralPath $errFile -Raw -ErrorAction SilentlyContinue
        if ($text) { $info.stderrTail = $text.Substring([Math]::Max(0, $text.Length - 4000)) }
        Remove-Item -LiteralPath $errFile -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $outFile) { Remove-Item -LiteralPath $outFile -Force -ErrorAction SilentlyContinue }
    return $info
}

# ---------------------------------------------------------------- 定位安装器
if (-not $SetupPath) {
    $searchRoots = @()
    if ($CandidateRoot) { $searchRoots += (Join-Path $CandidateRoot 'installer') }
    $searchRoots += (Join-Path $Root "dist\electron-remediation\$RunId\install")
    $searchRoots += (Join-Path $Root 'dist\electron-candidate\installer')
    foreach ($dir in $searchRoots) {
        if (-not (Test-Path -LiteralPath $dir)) { continue }
        $found = @(Get-ChildItem -LiteralPath $dir -Filter '*_electron.exe' -File -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending)
        if ($found.Count -gt 0) { $SetupPath = $found[0].FullName; break }
    }
}

Log "RunId=$RunId SetupPath=$SetupPath Modes=$Modes"

# ---------------------------------------------------------------- 安装前检查
# 产物缺失是「依赖缺失」→ BLOCKED，不是产品断言失败（施工方案 §4.1）。
$setupMissing = $false
if (-not $SetupPath) { $setupMissing = $true }
elseif (-not (Test-Path -LiteralPath $SetupPath)) { $setupMissing = $true }

if ($setupMissing) {
    Add-AcceptanceCheck -Result $Result -Id 'setup-exists' -Name '安装器产物存在' -Phase 'artifact' `
        -Status 'BLOCKED' `
        -Detail ("未找到安装器产物（SetupPath='{0}'）；需先由 S5 构建真实安装器，解除后重跑本轮" -f $SetupPath) `
        -ErrorCode 'E_SETUP_NOT_FOUND' | Out-Null
    Log 'BLOCKED 安装器产物缺失，后续安装/卸载检查不执行'
    $null = Get-AcceptanceAggregate -Result $Result
    Write-AcceptanceResult -Result $Result -Path (Join-Path $Evidence 'installer-verify-result.json')
    Log ("SUMMARY pass={0} fail={1} blocked={2} env_conflict={3} not_run={4} gate={5}" -f `
            $Result.summary.PASS, $Result.summary.FAIL, $Result.summary.BLOCKED,
        $Result.summary.ENV_CONFLICT, $Result.summary.NOT_RUN, $Result.gate)
    exit $Result.scriptExitCode
}

Invoke-Check -Id 'setup-exists' -Name '安装器产物存在' -Phase 'artifact' -Body {
    $mb = [math]::Round((Get-Item -LiteralPath $SetupPath).Length / 1MB, 1)
    if ($mb -lt 100) { throw "E_SETUP_SIZE: 体积异常（payload 未打入？）: $mb MB" }
    "$mb MB"
}

Invoke-Check -Id 'setup-version' -Name '安装器版本信息' -Phase 'artifact' -Body {
    $info = (Get-Item -LiteralPath $SetupPath).VersionInfo
    $expected = Get-ExpectedVersion
    if ($info.ProductVersion -notlike "$($expected.version)*") {
        throw "E_VERSION_MISMATCH: ProductVersion=$($info.ProductVersion) 期望前缀 $($expected.version)"
    }
    "ProductVersion=$($info.ProductVersion) FileVersion=$($info.FileVersion)"
}

if ($SkipInstall) {
    Add-AcceptanceCheck -Result $Result -Id 'install' -Name '静默安装' -Phase 'install' `
        -Status 'NOT_RUN' -Detail '-SkipInstall' -Required $false | Out-Null
    Log 'NOT_RUN 安装/卸载（-SkipInstall）'
    $null = Get-AcceptanceAggregate -Result $Result
    Write-AcceptanceResult -Result $Result -Path (Join-Path $Evidence 'installer-verify-result.json')
    Log ("SUMMARY pass={0} fail={1} blocked={2} env_conflict={3} not_run={4} gate={5}" -f `
            $Result.summary.PASS, $Result.summary.FAIL, $Result.summary.BLOCKED,
        $Result.summary.ENV_CONFLICT, $Result.summary.NOT_RUN, $Result.gate)
    exit $Result.scriptExitCode
}

# ---------------------------------------------------------------- 安装目录
# 安装目录必须短：legacy 内 pnpm 深路径最长 234 单元，259 的上限只剩 24 给根目录。
# %TEMP%\jc 有 36 单元，会直接被解包器 preflight 拒绝，所以取盘符根下的短目录。
if (-not $InstallDir) {
    $drive = [System.IO.Path]::GetPathRoot($Root)
    $InstallDir = Join-Path $drive 'jc'
}
$target = $InstallDir
$Result.target = $target

# 关键修正：预存在目标一律不删。旧行为 `Remove-Item -Recurse -Force` 会误删不属于本轮的东西。
if (Test-Path -LiteralPath $target) {
    Add-AcceptanceCheck -Result $Result -Id 'install-target-free' -Name '安装目标未被占用' `
        -Phase 'install' -Status 'BLOCKED' `
        -Detail "目标已存在，按 R2 规则不递归删除：$target（请显式指定空目录或人工确认归属后清理）" `
        -ErrorCode 'E_TARGET_EXISTS' | Out-Null
    Log "BLOCKED 安装目标已存在，拒绝递归删除：$target"
    $null = Get-AcceptanceAggregate -Result $Result
    Write-AcceptanceResult -Result $Result -Path (Join-Path $Evidence 'installer-verify-result.json')
    Log ("SUMMARY pass={0} fail={1} blocked={2} env_conflict={3} not_run={4} gate={5}" -f `
            $Result.summary.PASS, $Result.summary.FAIL, $Result.summary.BLOCKED,
        $Result.summary.ENV_CONFLICT, $Result.summary.NOT_RUN, $Result.gate)
    exit $Result.scriptExitCode
}

$installLog = Join-Path $env:TEMP ("jiuri-install-" + [guid]::NewGuid().ToString('N') + '.log')
$ownedTarget = $false

# 安装器不能从含非 ASCII 目录名的路径启动：本机实测 Inno 引导器在该路径下
# 连自解压都不做（退出码 1、不写日志），而同一文件放到盘符根下即可正常安装。
# 这里复制到短 ASCII 路径再跑，免得把这条环境限制误判成安装器缺陷。
$asciiDir = Join-Path ([System.IO.Path]::GetPathRoot($Root)) ('js-' + [guid]::NewGuid().ToString('N'))
$runSetup = Join-Path $asciiDir 'setup.exe'
$copyReady = $false
Invoke-Check -Id 'setup-copy-identity' -Name '安装器执行复制件身份' -Phase 'artifact' -Body {
    $source = (Get-Item -LiteralPath $SetupPath -ErrorAction Stop).FullName
    $before = Get-FileHash -LiteralPath $source -Algorithm SHA256 -ErrorAction Stop
    New-Item -ItemType Directory -Path $asciiDir -ErrorAction Stop | Out-Null
    Copy-Item -LiteralPath $source -Destination $runSetup -ErrorAction Stop
    $copy = Get-FileHash -LiteralPath $runSetup -Algorithm SHA256 -ErrorAction Stop
    $after = Get-FileHash -LiteralPath $source -Algorithm SHA256 -ErrorAction Stop
    $identity = [ordered]@{ sourcePath = $source; executionPath = $runSetup; algorithm = 'SHA256'; sourceBefore = $before.Hash; copy = $copy.Hash; sourceAfter = $after.Hash; matches = ($before.Hash -eq $copy.Hash -and $after.Hash -eq $copy.Hash) }
    [System.IO.File]::WriteAllText((Join-Path $Evidence 'installer-copy-identity.json'), (ConvertTo-Json -InputObject $identity), (New-Object System.Text.UTF8Encoding($false)))
    if (-not $identity.matches) { throw 'E_SETUP_COPY_MISMATCH: 复制前后安装器 SHA256 不一致' }
    $script:copyReady = $true
    "源路径 $source；执行路径 $runSetup；SHA256 $($copy.Hash)"
}
if (-not $copyReady) {
    $null = Get-AcceptanceAggregate -Result $Result
    Write-AcceptanceResult -Result $Result -Path (Join-Path $Evidence 'installer-verify-result.json')
    exit $Result.scriptExitCode
}

try {
    Invoke-Check -Id 'install-silent' -Name '静默安装' -Phase 'install' -Body {
        # 再次检查，避免复制期间目标被其他进程占用。
        if (Test-Path -LiteralPath $target) { throw 'E_TARGET_EXISTS: 安装前目标已被占用，拒绝执行' }
        # 参数值必须自己带引号：Start-Process 的 -ArgumentList 只是用空格拼成一串，
        # 不会替含空格的路径转义。不加引号时 `/DIR=D:\a b\c` 会被拆成 `/DIR=D:\a` + `b\c`，
        # 安装器退出码 0 却装到别处（r18 实测：装进了 D:\a）。
        $arguments = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-',
            "/LOG=`"$installLog`"", "/DIR=`"$target`"")
        $proc = Start-Process -FilePath $runSetup -ArgumentList $arguments -Wait -PassThru
        $Result.subprocessExitCodes['installer'] = $proc.ExitCode
        if ($proc.ExitCode -ne 0) {
            if (-not (Test-Path -LiteralPath $installLog)) {
                throw "E_INSTALLER_INIT: setup 未能初始化（退出码 $($proc.ExitCode)，未生成安装日志）"
            }
            throw "E_INSTALLER_EXIT: 安装器退出码 $($proc.ExitCode)，日志 $installLog"
        }
        if (-not (Test-Path -LiteralPath $target)) {
            $hint = ''
            if (Test-Path -LiteralPath $installLog) {
                $hint = (Select-String -LiteralPath $installLog -Pattern 'Dest filename' |
                    Select-Object -First 1).Line
            }
            throw "E_INSTALL_NO_TARGET: 安装目录未创建（退出码 0；实际落点：$hint）"
        }
        $script:ownedTarget = $true
        # 归属标记：清理只认本轮 RunId 的目录
        $ownerPath = Join-Path $target '.r2-owner.json'
        $owner = [ordered]@{ runId = $RunId; createdBy = 'verify_installer.ps1'; createdAt = (Get-Date).ToString('o') }
        [System.IO.File]::WriteAllText($ownerPath, (ConvertTo-Json -InputObject $owner),
            (New-Object System.Text.UTF8Encoding($false)))
        "退出码 0，目录 $target"
    }

    if ($Result.summary.FAIL -eq 0 -or $script:ownedTarget) {
        Invoke-Check -Id 'install-content' -Name '安装内容完整' -Phase 'install' -Body {
            $required = @(
                '九日AI剪辑.exe',
                'resources\app.asar',
                'resources\backend\jiuri-backend.exe',
                'resources\backend\_internal\frontend\dist\index.html',
                'resources\backend\legacy\runtime\python\python.exe',
                'resources\backend\LICENSES\ELECTRON-SHELL-NOTICES.txt'
            )
            $missing = @($required | Where-Object { -not (Test-Path -LiteralPath (Join-Path $target $_)) })
            if ($missing.Count -gt 0) { throw ("E_CONTENT_MISSING: 缺少 " + ($missing -join ', ')) }
            "$($required.Count) 项齐全"
        }

        Invoke-Check -Id 'installed-exe-version' -Name '安装后 exe 版本' -Phase 'install' -Body {
            $exe = Join-Path $target '九日AI剪辑.exe'
            if (-not (Test-Path -LiteralPath $exe)) { throw 'E_MISSING: 安装后主程序不存在' }
            $info = (Get-Item -LiteralPath $exe).VersionInfo
            $expected = Get-ExpectedVersion
            if ($info.ProductVersion -notlike "$($expected.version)*") {
                throw "E_VERSION_MISMATCH: ProductVersion=$($info.ProductVersion) 期望前缀 $($expected.version)"
            }
            "ProductVersion=$($info.ProductVersion)"
        }

        # 仅对选定启动文件比对，不代表全载荷一致。
        Invoke-Check -Id 'payload-consistency' -Name '选定启动文件与候选一致' -Phase 'install' -Body {
            if (-not $CandidateRoot) {
                throw 'E_SKIP_NO_CANDIDATE: 未提供 -CandidateRoot，无法比对载荷'
            }
            # 必须是绝对路径：下面按 FullName.Substring(base.Length) 取相对路径，相对根会切错位
            $candRootFull = $CandidateRoot
            if (-not [System.IO.Path]::IsPathRooted($candRootFull)) { $candRootFull = Join-Path $Root $candRootFull }
            $candUnpacked = [System.IO.Path]::GetFullPath((Join-Path $candRootFull 'win-unpacked'))
            if (-not (Test-Path -LiteralPath $candUnpacked)) {
                throw "E_CANDIDATE_MISSING: 候选未解包目录不存在 $candUnpacked"
            }
            $samples = @('九日AI剪辑.exe', 'jiuri-shell.exe', 'resources\app.asar', 'resources\backend\jiuri-backend.exe', 'resources\backend\_internal\frontend\dist\index.html')
            # 只枚举 Electron 根目录 DLL 与前端 assets，不遍历 legacy 二进制树。
            foreach ($base in @($candUnpacked, $target)) {
                $samples += @(Get-ChildItem -LiteralPath $base -Filter '*.dll' -File -ErrorAction Stop | ForEach-Object { $_.Name })
                $assets = Join-Path $base 'resources\backend\_internal\frontend\dist\assets'
                if (-not (Test-Path -LiteralPath $assets -PathType Container)) { throw "E_ASSETS_MISSING: $assets" }
                $samples += @(Get-ChildItem -LiteralPath $assets -File -Recurse -ErrorAction Stop | ForEach-Object { 'resources\backend\_internal\frontend\dist\assets\' + $_.FullName.Substring($assets.Length + 1) })
            }
            $samples = @($samples | Sort-Object -Unique)
            $records = @()
            foreach ($rel in $samples) {
                $a = Join-Path $candUnpacked $rel; $b = Join-Path $target $rel
                $ha = $null; $hb = $null
                if (Test-Path -LiteralPath $a -PathType Leaf) { $ha = (Get-FileHash -LiteralPath $a -Algorithm SHA256 -ErrorAction Stop).Hash }
                if (Test-Path -LiteralPath $b -PathType Leaf) { $hb = (Get-FileHash -LiteralPath $b -Algorithm SHA256 -ErrorAction Stop).Hash }
                $records += [ordered]@{ relativePath = $rel; candidatePath = $a; installedPath = $b; candidateSha256 = $ha; installedSha256 = $hb; matches = [bool]($ha -and $hb -and $ha -eq $hb) }
            }
            $identity = [ordered]@{ scope = 'selected startup files, root DLLs and frontend assets only; not full payload'; files = $records }
            [System.IO.File]::WriteAllText((Join-Path $Evidence 'startup-file-identity.json'), (ConvertTo-Json -InputObject $identity -Depth 8), (New-Object System.Text.UTF8Encoding($false)))
            $mismatch = @($records | Where-Object { -not $_.matches })
            if ($mismatch.Count -gt 0) { throw ("E_PAYLOAD_MISMATCH: " + (($mismatch | ForEach-Object { $_.relativePath }) -join ', ')) }
            "$($samples.Count) 项启动相关文件 SHA256 一致；不代表全载荷一致"
        }

        if (-not $SkipGui) {
            # 注意：PowerShell 变量名大小写不敏感，`$modes` 与参数 `$Modes` 是同一个变量。
            # 给它赋数组会触发参数的 [ValidateSet] 校验失败
            # （"the value  is not a valid value for the Modes variable"），所以必须换名。
            $guiModes = @()
            if ($Modes -eq 'both') { $guiModes = @('normal', 'compat') }
            elseif ($Modes -eq 'normal') { $guiModes = @('normal') }
            else { $guiModes = @('compat') }

            foreach ($mode in $guiModes) {
                $phase = "installed-gui-$mode"
                $json = Join-Path $Evidence "p4-gui-$mode-installed.json"
                $env:JIURI_RUN_ID = $RunId
                $env:JIURI_EVIDENCE_DIR = $Evidence
                $env:JIURI_TABLE_SUFFIX = '-installed'
                $env:JIURI_APP_EXE = Join-Path $target '九日AI剪辑.exe'
                $env:JIURI_SHELL_HEADLESS = '1'
                # 安装包带了 legacy 就按「期待 legacy」跑：否则 GUI 验收会设 JIURI_NO_LEGACY=1，
                # agent 路由 503 被如实判失败，这测的是配置而不是安装版
                $installedLegacy = Test-Path -LiteralPath (Join-Path $target 'resources\backend\legacy\runtime\python\python.exe')
                $env:JIURI_EXPECT_LEGACY = if ($installedLegacy) { '1' } else { '0' }
                Log ("安装版 legacy 已铺入={0} → JIURI_EXPECT_LEGACY={1}" -f $installedLegacy, $env:JIURI_EXPECT_LEGACY)
                if ($mode -eq 'compat') { $env:JIURI_COMPAT_MODE = '1' }
                else { Remove-Item Env:JIURI_COMPAT_MODE -ErrorAction SilentlyContinue }
                Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue

                Log ("---- 安装后启动冒烟[$mode] 开始 ----")
                & node (Join-Path $Root 'scripts\electron_gui_acceptance.cjs') 2>&1 | ForEach-Object {
                    Add-Content -LiteralPath $LogPath -Value $_ -Encoding UTF8
                }
                $childExit = $LASTEXITCODE
                $Result.subprocessExitCodes[$phase] = $childExit
                Log ("安装后冒烟[{0}] 子进程退出码 {1}" -f $mode, $childExit)

                $errorText = ''
                if (Test-Path -LiteralPath $json) {
                    try {
                        $table = Get-Content -LiteralPath $json -Raw -Encoding UTF8 | ConvertFrom-Json
                        if ($table.error) { $errorText = [string]$table.error }
                        Log ("安装后冒烟[{0}] 表内 pass={1} fail={2}" -f $mode, $table.passed, $table.failed)
                    } catch {
                        $errorText = 'result table unreadable'
                    }
                }

                # 环境证据：安装版同样要求「同一 exe 的 A/B 对照」，没有就按产品失败处理
                $envEvidence = ''
                if ($childExit -ne 0 -and $mode -eq 'normal') {
                    $probeExe = Join-Path $target '九日AI剪辑.exe'
                    $diagPath = Join-Path $Evidence 'normal-launch-diagnostics-installed.json'
                    # 探针必须用隔离数据根：不带 --data-dir 会落到真实 %LOCALAPPDATA%\JiuriAIEdit
                    $probeData = Join-Path $env:TEMP ('r3-probe-data-' + [guid]::NewGuid().ToString('N'))
                    $plain = Invoke-LaunchProbeSafe -Exe $probeExe -Arguments @("--data-dir=$probeData\a")
                    $noSandbox = Invoke-LaunchProbeSafe -Exe $probeExe -Arguments @("--data-dir=$probeData\b", '--compat-mode')
                    $supports = [bool]((-not $plain.launched) -and $noSandbox.launched)
                    $diag = [ordered]@{
                        generatedAt = (Get-Date).ToString('o')
                        exe = $probeExe
                        probePlain = $plain
                        probeNoSandbox = $noSandbox
                        supportsEnvConflict = $supports
                    }
                    [System.IO.File]::WriteAllText($diagPath, (ConvertTo-Json -InputObject $diag -Depth 8),
                        (New-Object System.Text.UTF8Encoding($false)))
                    if ($supports) { $envEvidence = $diagPath }
                    Log ("安装版 normal 诊断：supportsEnvConflict=$supports")
                }

                $verdict = Resolve-ChildStatus -ExitCode $childExit -ResultPath $json `
                    -ErrorText $errorText -RequiresResultFile $true -EnvEvidencePath $envEvidence
                $refs = @("p4-gui-$mode-installed.json")
                Add-AcceptanceCheck -Result $Result -Id "installed-gui-$mode" `
                    -Name "安装后启动冒烟 ($mode)" -Phase $phase -Status $verdict.Status `
                    -Detail $verdict.Detail -ErrorCode $verdict.ErrorCode `
                    -ProcessExitCode $childExit -EvidenceRefs $refs | Out-Null
                Log ("{0} 安装后冒烟[{1}] :: {2} {3}" -f $verdict.Status, $mode, $verdict.ErrorCode, $verdict.Detail)
            }
        }

        Invoke-Check -Id 'uninstall-silent' -Name '静默卸载' -Phase 'uninstall' -Body {
            $unins = Join-Path $target 'unins000.exe'
            if (-not (Test-Path -LiteralPath $unins)) { throw 'E_MISSING: 缺少 unins000.exe' }
            $proc = Start-Process -FilePath $unins -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART') -Wait -PassThru
            $Result.subprocessExitCodes['uninstaller'] = $proc.ExitCode
            if ($null -eq $proc.ExitCode -or $proc.ExitCode -ne 0) { throw "E_UNINSTALL_EXIT: 卸载器退出码 $($proc.ExitCode)" }
            $deadline = (Get-Date).AddSeconds(180)
            while ((Test-Path -LiteralPath (Join-Path $target '九日AI剪辑.exe')) -and (Get-Date) -lt $deadline) {
                Start-Sleep -Milliseconds 500
            }
            if (Test-Path -LiteralPath (Join-Path $target '九日AI剪辑.exe')) {
                throw 'E_UNINSTALL_INCOMPLETE: 卸载后主程序仍在'
            }
            # 只看主程序不够：解包器曾因删不掉「自己正在跑的 node.exe」而在 EPERM 处整体中止，
            # 主程序没了但留下 28,450 个文件 / 1.4 GB。必须证明整棵树清干净。
            # 例外：`.r2-owner.json` 是本轮自己写的归属标记，卸载器没义务删它；
            # 把它算成产品残留属门禁误判（首轮实测就因此假 FAIL 过一次），单独说明、不计入失败。
            $markerName = '.r2-owner.json'
            $legacyRoot = Join-Path $target 'resources\backend\legacy'
            if (Test-Path -LiteralPath $legacyRoot -PathType Container) {
                if ((Get-Item -LiteralPath $legacyRoot -Force -ErrorAction Stop).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                    throw 'E_UNINSTALL_RESIDUE: legacy 根目录包含 reparse point'
                }
                $allowedLegacyNames = @('config.ini', 'data', '素材', '输出')
                $legacyEntries = @(Get-ChildItem -LiteralPath $legacyRoot -Force -ErrorAction Stop)
                $unexpectedLegacy = @($legacyEntries | Where-Object { $_.Name -notin $allowedLegacyNames })
                if ($unexpectedLegacy.Count -gt 0) {
                    throw ('E_UNINSTALL_RESIDUE: legacy 目录含程序文件或未知项（例：' +
                        $unexpectedLegacy[0].Name + '）；禁止遍历其二进制树')
                }
                $invalidLegacy = @($legacyEntries | Where-Object {
                    ($_.Name -eq 'config.ini' -and $_.PSIsContainer) -or
                    ($_.Name -ne 'config.ini' -and -not $_.PSIsContainer) -or
                    ($_.Attributes -band [IO.FileAttributes]::ReparsePoint)
                })
                if ($invalidLegacy.Count -gt 0) {
                    throw ('E_UNINSTALL_RESIDUE: legacy 可变数据项类型异常（' +
                        $invalidLegacy[0].Name + ')')
                }
            }
            $leftover = @()
            if (Test-Path -LiteralPath $target) {
                $markerPath = Join-Path $target $markerName
                $pendingDirectories = New-Object 'System.Collections.Generic.Stack[string]'
                $pendingDirectories.Push($target)
                while ($pendingDirectories.Count -gt 0) {
                    $currentDirectory = $pendingDirectories.Pop()
                    foreach ($entry in @(Get-ChildItem -LiteralPath $currentDirectory -Force -ErrorAction Stop)) {
                        if ($entry.FullName -eq $markerPath -or $entry.FullName -eq $legacyRoot) { continue }
                        if ($entry.PSIsContainer) {
                            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                                $leftover += $entry
                            } else {
                                $pendingDirectories.Push($entry.FullName)
                            }
                        } else {
                            $leftover += $entry
                        }
                    }
                }
            }
            if ($leftover.Count -gt 0) {
                $sample = ($leftover | Select-Object -First 3 | ForEach-Object {
                        $_.FullName.Substring($target.Length + 1) }) -join '; '
                throw "E_UNINSTALL_RESIDUE: 卸载后残留 $($leftover.Count) 个文件（例：$sample）"
            }
            $markerNote = ''
            if (Test-Path -LiteralPath (Join-Path $target $markerName)) {
                $markerNote = '（仅剩本轮自写归属标记 .r2-owner.json，已排除）'
            }
            "退出码 $($proc.ExitCode)，未发现可枚举的非标记文件残留$markerNote（未验证空目录及系统级残留）"
        }
    }
} finally {
    # 失败也要保留诊断：安装日志先进证据根，再决定目录清理
    if (Test-Path -LiteralPath $installLog) {
        $keep = Join-Path $Evidence 'install.log'
        Copy-Item -LiteralPath $installLog -Destination $keep -Force -ErrorAction SilentlyContinue
        Log "安装日志已保存到 $keep"
    }
    # 只清理「本轮创建且带归属标记」的目录
    if (Test-Path -LiteralPath $target) {
        $ownerPath = Join-Path $target '.r2-owner.json'
        $owned = $false
        if (Test-Path -LiteralPath $ownerPath) {
            try {
                $owner = Get-Content -LiteralPath $ownerPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $owned = ([string]$owner.runId -eq $RunId)
            } catch { $owned = $false }
        }
        if ($owned -and $script:ownedTarget -and -not ((Get-Item -LiteralPath $target -Force -ErrorAction Stop).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            try {
                Remove-Item -LiteralPath $target -Recurse -Force -ErrorAction Stop
                if (Test-Path -LiteralPath $target) { throw '清理后目录仍存在' }
                Log "已清理本轮归属的临时安装目录 $target"
            } catch {
                Add-AcceptanceCheck -Result $Result -Id 'cleanup' -Name '本轮安装目录清理' `
                    -Phase 'cleanup' -Status 'FAIL' -ErrorCode 'E_CLEANUP_FAILED' `
                    -Detail $_.Exception.Message | Out-Null
                Log "FAIL 清理本轮目录失败：$($_.Exception.Message)"
            }
        } else {
            Log "保留未确认归属的目录，未删除：$target"
        }
    }
    if (Test-Path -LiteralPath $installLog) { Remove-Item -LiteralPath $installLog -Force -ErrorAction SilentlyContinue }
}

$null = Get-AcceptanceAggregate -Result $Result
$jsonPath = Join-Path $Evidence 'installer-verify-result.json'
Write-AcceptanceResult -Result $Result -Path $jsonPath
Log ("SUMMARY pass={0} fail={1} blocked={2} env_conflict={3} not_run={4} gate={5} exit={6}" -f `
        $Result.summary.PASS, $Result.summary.FAIL, $Result.summary.BLOCKED,
    $Result.summary.ENV_CONFLICT, $Result.summary.NOT_RUN, $Result.gate, $Result.scriptExitCode)
Log ("RESULT {0}" -f $jsonPath)
exit $Result.scriptExitCode
