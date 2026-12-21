# 编译 Electron 薄壳安装器（只从已构建的候选包出发，离线）。
#
# 与旧 build_installer.ps1 的区别：
#   - 载荷来自 scripts/build_electron_installer_payload.py 的**干净载荷**，
#     不是 win-unpacked 原样打包；
#   - 产物落在 dist/electron-remediation/<RunId>/install，不写回旧候选目录；
#   - 版本/构建号来自版本单源，脚本里不写第二份。
param(
    [Parameter(Mandatory = $true)][string]$RunId,
    [string]$Candidate = '',
    [string]$OutRoot = '',
    [string]$PythonExe = '',
    [string]$IsccExe = '',
    [string]$InstallRoot = '',
    [switch]$Portable,
    [switch]$Reuse
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root

if (-not $PythonExe) {
    $PythonExe = $env:JIURI_PYTHON
    if (-not $PythonExe) { $PythonExe = 'python' }
}
if (-not $Candidate) { $Candidate = Join-Path $Root 'dist\electron-candidate' }
if (-not $OutRoot) { $OutRoot = Join-Path $Root 'dist\electron-remediation' }
if ($RunId -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,100}$' -or $RunId -in @('.', '..')) {
    throw 'E_RUNID: RunId 必须是单个安全目录名'
}
$Candidate = [IO.Path]::GetFullPath($Candidate)
$OutRoot = [IO.Path]::GetFullPath($OutRoot)
$candidateSource = Join-Path $Candidate 'win-unpacked'
$runTarget = [IO.Path]::GetFullPath((Join-Path $OutRoot $RunId))
foreach ($pathToCheck in @($candidateSource, $OutRoot, $runTarget)) {
    $cursor = $pathToCheck
    while ($cursor) {
        if (Test-Path -LiteralPath $cursor) {
            if ((Get-Item -LiteralPath $cursor -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "E_OUTPUT_LINK: $pathToCheck 包含链接路径"
            }
        }
        $parent = Split-Path -Parent $cursor
        if (-not $parent -or $parent -eq $cursor) { break }
        $cursor = $parent
    }
}
if ($runTarget.StartsWith($candidateSource.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase) -or
    $candidateSource.StartsWith($runTarget.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase) -or
    $runTarget -eq $candidateSource) { throw 'E_OUTPUT_OVERLAP: 候选与输出目录必须独立' }
if ((Test-Path -LiteralPath $runTarget) -and -not $Reuse -and
    @(Get-ChildItem -LiteralPath $runTarget -Force).Count) {
    throw "E_OUTPUT_EXISTS: $runTarget 已有内容，使用新的 RunId"
}
if (-not $IsccExe) {
    # 必须用 @() 包住整条管道：只剩一个候选时 Where-Object 会把结果降级成字符串，
    # 后面 $candidates[0] 就退化成「取第一个字符」→ 得到 'C'，
    # 于是 & $IsccExe 报 "无法将 C 项识别为 cmdlet"。本机只装一处 Inno Setup 时必现。
    $candidates = @(@(
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
    ) | Where-Object { $_ -and (Test-Path $_) })
    if ($candidates.Count -eq 0) { throw 'ENV_CONFLICT: 找不到 ISCC.exe，请用 -IsccExe 指定' }
    $IsccExe = $candidates[0]
}

$version = & $PythonExe (Join-Path $Root 'scripts\app_version.py') --json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'app_version.py 读取失败' }

# 载荷预算必须按安装器实际默认根目录计算。installer-electron.iss 的
# ShortInstallRoot 优先用 USERPROFILE 短路径下的 J2；中文用户名且无 8.3
# 短名时退回系统盘根目录。用 Program Files 作为默认预算会把本可安装的
# legacy 深层路径误判为超限，导致安装器无法编译。
if (-not $InstallRoot) {
    $InstallRoot = Join-Path $env:USERPROFILE 'J2'
    if ($InstallRoot -match '[^\x00-\x7F]') {
        $InstallRoot = Join-Path ([IO.Path]::GetPathRoot($env:SystemDrive)) 'J2'
    }
}

$outDir = Join-Path $OutRoot $RunId
$payloadArgs = @(
    (Join-Path $Root 'scripts\build_electron_installer_payload.py'),
    '--run-id', $RunId,
    '--candidate', $Candidate,
    '--out-root', $OutRoot
)
if ($Portable) { $payloadArgs += '--portable' }
if ($Reuse) { $payloadArgs += '--reuse' }
$payloadArgs += @('--install-root', [IO.Path]::GetFullPath($InstallRoot))
& $PythonExe @payloadArgs
if ($LASTEXITCODE -ne 0) { throw "载荷构建失败，退出码 $LASTEXITCODE" }

$payload = Join-Path $outDir 'payload'
$install = Join-Path $outDir 'install'
New-Item -ItemType Directory -Force -Path $install | Out-Null

$iss = Join-Path $Root 'packaging\installer-electron.iss'
& $IsccExe $iss `
    "/DAppVersion=$($version.version)" `
    "/DBuildId=$($version.build_id)" `
    "/DPayloadRoot=$outDir" `
    "/DOutputDir=$install"
if ($LASTEXITCODE -ne 0) { throw "Inno 编译失败，退出码 $LASTEXITCODE" }

$setup = Get-ChildItem -LiteralPath $install -Filter '*_electron.exe' |
    Sort-Object LastWriteTime | Select-Object -Last 1
if (-not $setup) { throw "安装器产物缺失: $install" }
$mb = [math]::Round($setup.Length / 1MB, 1)
Write-Host ("DONE setup={0} {1} MB version={2} build={3}" -f $setup.FullName, $mb,
    $version.version, $version.build_id)
Write-Host '注意：编译成功不等于安装/启动/卸载验收通过。'
