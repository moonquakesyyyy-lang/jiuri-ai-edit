## 编译安装包 + 重打绿色包（payload 已就绪）
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$env:PYTHONIOENCODING = 'utf-8'
# 版本单源：只从 backend\jiuri\version.py 读，本脚本内不写版本字面量
. (Join-Path $PSScriptRoot 'version.ps1')
$AppVersion = Get-AppVersion
$iscc = @(
    'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
    'C:\Program Files\Inno Setup 6\ISCC.exe',
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw '未找到 ISCC.exe' }
Write-Host '[1/2] 编译安装包'
& $iscc (Join-Path $root 'packaging\installer.iss') "/DAppVersion=$AppVersion" "/DPayloadDir=$(Join-Path $root 'dist\installer-payload')"
if ($LASTEXITCODE -ne 0) { throw "ISCC 失败（$LASTEXITCODE）" }
Write-Host '[2/2] 重打绿色包'
& (Join-Path $PSScriptRoot 'pack_portable.ps1') -AppDir (Join-Path $root 'dist\九日AI剪辑') -Artifacts (Join-Path $root 'dist\artifacts') -Version $AppVersion
if ($LASTEXITCODE -ne 0) { throw "绿色包失败（$LASTEXITCODE）" }
Write-Host 'FINALIZE-OK'
