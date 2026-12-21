## 一次性重建链：把随包 WebView2 离线运行时并进 payload、安装包与绿色包。
# 单独执行： powershell -NoProfile -ExecutionPolicy Bypass -File scripts\rebuild_with_webview2.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$env:PYTHONIOENCODING = 'utf-8'
# 版本单源：只从 backend\jiuri\version.py 读，本脚本内不写版本字面量
. (Join-Path $PSScriptRoot 'version.ps1')
$AppVersion = Get-AppVersion
$app = Join-Path $root 'dist\九日AI剪辑'

Write-Host '[1/4] 同步随包文件（离线运行时 + 首次运行说明 + 助手脚本）'
$wv2 = Join-Path $app 'redist\WebView2'
New-Item -ItemType Directory -Force $wv2 | Out-Null
Copy-Item (Join-Path $root 'packaging\redist\WebView2\MicrosoftEdgeWebView2RuntimeInstallerX64.exe') $wv2 -Force
Copy-Item (Join-Path $root 'packaging\redist\WebView2\webview2.json') $wv2 -Force
Copy-Item (Join-Path $root 'packaging\extras\*') $app -Force
Copy-Item (Join-Path $root 'packaging\LICENSES') $app -Recurse -Force
if (-not (Test-Path (Join-Path $wv2 'MicrosoftEdgeWebView2RuntimeInstallerX64.exe'))) { throw '离线运行时未同步' }

Write-Host '[2/4] 重建完整 payload'
$payload = Join-Path $root 'dist\installer-payload'
Remove-Item -Recurse -Force $payload -ErrorAction SilentlyContinue
python (Join-Path $root 'scripts\build_installer_payload.py') --source $app --output $payload
if ($LASTEXITCODE -ne 0) { throw "payload 构建失败（$LASTEXITCODE）" }

Write-Host '[3/4] 编译安装包'
$iscc = @(
    'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
    'C:\Program Files\Inno Setup 6\ISCC.exe',
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw '未找到 ISCC.exe' }
& $iscc (Join-Path $root 'packaging\installer.iss') "/DAppVersion=$AppVersion" "/DPayloadDir=$payload"
if ($LASTEXITCODE -ne 0) { throw "ISCC 失败（$LASTEXITCODE）" }

Write-Host '[4/4] 重打绿色包并刷新 SHA256'
& (Join-Path $PSScriptRoot 'pack_portable.ps1') -AppDir $app -Artifacts (Join-Path $root 'dist\artifacts') -Version $AppVersion
if ($LASTEXITCODE -ne 0) { throw "绿色包失败（$LASTEXITCODE）" }

Write-Host 'REBUILD-OK'
