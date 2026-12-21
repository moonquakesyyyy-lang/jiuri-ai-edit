# 绿色版打包：把已构建的 onedir 复制到短路径、打 ZIP、刷新 SHA256
# 单独可调用： powershell -ExecutionPolicy Bypass -File scripts\pack_portable.ps1 -AppDir dist\九日AI剪辑 -Artifacts dist\artifacts -Version <APP_VERSION>
#   <APP_VERSION> 取自 backend\jiuri\version.py，用 `. .\scripts\version.ps1; Get-AppVersion` 得到，脚本内不写死。
param(
    [Parameter(Mandatory = $true)][string]$AppDir,
    [Parameter(Mandatory = $true)][string]$Artifacts,
    [Parameter(Mandatory = $true)][string]$Version
)
$ErrorActionPreference = "Stop"
$AppDir = (Resolve-Path $AppDir).Path
New-Item -ItemType Directory -Force $Artifacts | Out-Null
$Artifacts = (Resolve-Path $Artifacts).Path
# 并发保护：同一产物目录只允许一个打包进程，避免两个 tar/zip 写同一文件。
$lock = Join-Path $Artifacts ".pack-portable.lock"
try { $null = New-Item -ItemType File -Path $lock -ErrorAction Stop }
catch { Write-Warning "已有打包进程在运行，跳过本次（$lock）"; exit 0 }
try {
$portableRoot = Join-Path (Split-Path $AppDir -Parent) "portable"
$portableStage = Join-Path $portableRoot "九日AI剪辑"
Remove-Item -Recurse -Force $portableRoot -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $portableRoot | Out-Null

# Copy-Item -Recurse 在 Hypit 深层路径（>260）会失败；robocopy 支持长路径。
$robocopy = Join-Path $env:SystemRoot "System32\Robocopy.exe"
if (Test-Path $robocopy) {
    & $robocopy $AppDir $portableStage /E /NFL /NDL /NJH /NJS /R:1 /W:1 | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "绿色版复制失败（robocopy=$LASTEXITCODE）" }
} else {
    Copy-Item $AppDir $portableStage -Recurse -Force
}
Set-Content (Join-Path $portableStage "portable.flag") "1" -Encoding ASCII

$zip = Join-Path $Artifacts ("九日AI剪辑_Portable_v{0}_win-x64.zip" -f $Version)
Remove-Item -Force $zip -ErrorAction SilentlyContinue
# tar/Compress-Archive 会丢 UTF-8 标志位或受长路径限制；统一用 pack_zip.py 打包并自校验。
python (Join-Path $PSScriptRoot "pack_zip.py") --source $portableStage --target $zip
if ($LASTEXITCODE -ne 0) { throw "绿色版 ZIP 打包或校验失败（exit=$LASTEXITCODE）" }
Remove-Item -Recurse -Force $portableRoot -ErrorAction SilentlyContinue

# 校验和只覆盖本次产物；旧版本归档保留但不混入清单
$current = @("九日AI剪辑_Setup_v$Version.exe", "九日AI剪辑_Portable_v${Version}_win-x64.zip")
$sumLines = Get-ChildItem $Artifacts -File | Where-Object { $current -contains $_.Name } | ForEach-Object {
    $hash = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower()
    Write-Host ("{0}  {1}  {2:N1} MB" -f $hash, $_.Name, ($_.Length / 1MB))
    "{0}  {1}" -f $hash, $_.Name
}
if (-not $sumLines) { throw "没有可记录的产物" }
[System.IO.File]::WriteAllText((Join-Path $Artifacts "SHA256SUMS.txt"), ($sumLines -join "`n") + "`n",
    (New-Object System.Text.UTF8Encoding($false)))
Write-Host "绿色版: $zip"
} finally { Remove-Item -Force $lock -ErrorAction SilentlyContinue }
