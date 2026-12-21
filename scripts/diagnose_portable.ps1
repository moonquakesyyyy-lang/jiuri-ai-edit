# -*- coding: utf-8 -*-
<#
.SYNOPSIS
  绿色版启动诊断：在用户桌面运行，收集启动失败原因。

.DESCRIPTION
  不修改任何文件，只读环境、目录、日志，并尝试启动一次（20 秒后自动关闭）。
  结果同时打印到屏幕并写到桌面 jiuri-diagnose-<时间>.txt。

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File diagnose_portable.ps1
#>
[CmdletBinding()]
param(
    [string]$AppDir = ""
)

$ErrorActionPreference = 'Continue'
$lines = New-Object System.Collections.Generic.List[string]

function Add-Line([string]$Text) {
    $lines.Add($Text)
    Write-Host $Text
}

Add-Line "=== 九日AI剪辑 绿色版诊断 $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ==="

# 1. 定位程序
if (-not $AppDir) {
    $candidates = @(
        (Join-Path $PSScriptRoot '..\dist\electron-candidate\win-unpacked'),
        (Join-Path $PSScriptRoot 'win-unpacked'),
        $PSScriptRoot
    )
    foreach ($c in $candidates) {
        if (Test-Path (Join-Path $c '九日AI剪辑.exe')) { $AppDir = (Resolve-Path $c).Path; break }
    }
}
Add-Line "程序目录: $AppDir"
if (-not $AppDir -or -not (Test-Path (Join-Path $AppDir '九日AI剪辑.exe'))) {
    Add-Line "FAIL 找不到 九日AI剪辑.exe，请用 -AppDir 指定 win-unpacked 目录"
    $lines | Set-Content -LiteralPath (Join-Path ([Environment]::GetFolderPath('Desktop')) 'jiuri-diagnose.txt') -Encoding UTF8
    exit 1
}

$exe = Join-Path $AppDir '九日AI剪辑.exe'
$info = (Get-Item $exe).VersionInfo
Add-Line "主程序: $($info.ProductName) $($info.ProductVersion)  $([math]::Round((Get-Item $exe).Length/1MB,1)) MB"

# 2. 关键文件
$required = @(
    'resources\app.asar',
    'resources\backend\jiuri-backend.exe',
    'resources\backend\_internal\frontend\dist\index.html',
    'resources\backend\legacy\runtime\python\python.exe'
)
foreach ($rel in $required) {
    $ok = Test-Path (Join-Path $AppDir $rel)
    Add-Line ("{0} {1}" -f $(if ($ok) { 'OK  ' } else { 'MISS' }), $rel)
}

# 3. 环境变量
Add-Line "ELECTRON_RUN_AS_NODE=[$env:ELECTRON_RUN_AS_NODE]"
Add-Line "LOCALAPPDATA=$env:LOCALAPPDATA"
Add-Line "TEMP=$env:TEMP"

# 4. 数据目录
$dataRoot = Join-Path $env:LOCALAPPDATA 'JiuriAIEdit'
$profile = Join-Path $dataRoot 'shell-profile'
Add-Line "数据目录: $dataRoot (exists=$(Test-Path $dataRoot))"
Add-Line "单实例目录: $profile (exists=$(Test-Path $profile))"
try {
    New-Item -ItemType Directory -Force -Path (Join-Path $dataRoot 'logs') | Out-Null
    Set-Content -LiteralPath (Join-Path $dataRoot 'logs\probe.txt') -Value 'ok'
    Remove-Item (Join-Path $dataRoot 'logs\probe.txt') -Force
    Add-Line "数据目录可写: 是"
} catch {
    Add-Line "数据目录可写: 否 — $($_.Exception.Message)"
}

# 5. 残留进程
$left = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -like '*九日*' })
Add-Line "残留进程: $($left.Count)"
$left | ForEach-Object { Add-Line "  pid=$($_.Id) $($_.ProcessName)" }

# 6. 启动测试
Add-Line "--- 启动测试（20 秒）---"
$env:ELECTRON_RUN_AS_NODE = $null
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $exe
$psi.UseShellExecute = $false
$psi.WorkingDirectory = $AppDir
$proc = [System.Diagnostics.Process]::Start($psi)
Add-Line "pid=$($proc.Id)"
$exited = $proc.WaitForExit(20000)
if ($exited) {
    Add-Line ("退出码: {0} (0x{1:X8})" -f $proc.ExitCode, $proc.ExitCode)
} else {
    Add-Line "20 秒内仍在运行（窗口应已出现）"
    $proc.Kill()
}

# 7. 日志
$log = Join-Path $dataRoot 'logs\shell.log'
if (Test-Path $log) {
    Add-Line "--- shell.log 末尾 ---"
    Get-Content $log -Encoding UTF8 -Tail 40 | ForEach-Object { Add-Line $_ }
} else {
    Add-Line "shell.log 不存在（主进程未执行到写日志）"
}

$out = Join-Path ([Environment]::GetFolderPath('Desktop')) ("jiuri-diagnose-{0}.txt" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
$lines | Set-Content -LiteralPath $out -Encoding UTF8
Write-Host ""
Write-Host "报告已保存: $out"
