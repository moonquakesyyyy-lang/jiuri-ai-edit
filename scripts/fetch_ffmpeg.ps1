# 获取固定版本 FFmpeg：下载 → SHA256 校验 → 解包 → 只拷 ffmpeg/ffprobe 到 tools\ffmpeg
# 校验失败直接抛错，绝不静默换版本（版本不一致会让滤镜/编码行为漂移）。
param(
    [string]$Dest = "",
    [string]$LockFile = "",
    [string]$CacheDir = "",
    [switch]$UseCache
)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
if (-not $Dest) { $Dest = Join-Path $root "tools\ffmpeg" }
if (-not $LockFile) { $LockFile = Join-Path $root "packaging\ffmpeg.lock.json" }
if (-not $CacheDir) { $CacheDir = Join-Path $root ".cache" }

if (-not (Test-Path $LockFile)) { throw "缺少 FFmpeg 锁文件: $LockFile" }
$lock = Get-Content $LockFile -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host "[ffmpeg] 目标版本 $($lock.version) ($($lock.channel))"

New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
$zip = Join-Path $CacheDir ("ffmpeg-{0}-essentials_build.zip" -f $lock.version)

if (-not $UseCache -or -not (Test-Path $zip)) {
    Write-Host "[ffmpeg] 下载 $($lock.source)"
    $ProgressPreference = "SilentlyContinue"
    Invoke-WebRequest -Uri $lock.source -OutFile $zip -UseBasicParsing -TimeoutSec 600
}

$actual = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
if ($actual -ne $lock.sha256.ToLower()) {
    throw "FFmpeg 校验失败：期望 $($lock.sha256)，实际 $actual（拒绝使用未校验产物）"
}
$size = (Get-Item $zip).Length
Write-Host "[ffmpeg] SHA256 校验通过 ($size bytes)"

$extract = Join-Path $CacheDir ("ffmpeg-" + $lock.version)
if (Test-Path $extract) { Remove-Item -Recurse -Force $extract }
Expand-Archive -Path $zip -DestinationPath $extract -Force

$ffmpegExe = Get-ChildItem $extract -Recurse -Filter ffmpeg.exe | Select-Object -First 1
if (-not $ffmpegExe) { throw "压缩包内未找到 ffmpeg.exe" }
$binDir = $ffmpegExe.Directory.FullName

New-Item -ItemType Directory -Force -Path $Dest | Out-Null
Copy-Item (Join-Path $binDir "ffmpeg.exe") $Dest -Force
Copy-Item (Join-Path $binDir "ffprobe.exe") $Dest -Force
$license = Get-ChildItem $extract -Recurse -Include "LICENSE*", "COPYING*" |
    Where-Object { -not $_.PSIsContainer } | Select-Object -First 1
if ($license) { Copy-Item $license.FullName (Join-Path $Dest "FFMPEG-LICENSE.txt") -Force }

@(
    "version=$($lock.version)",
    "channel=$($lock.channel)",
    "source=$($lock.source)",
    "sha256=$($lock.sha256)",
    "fetched_at=$((Get-Date).ToString('s'))"
) | Set-Content (Join-Path $Dest "SOURCE.txt") -Encoding UTF8

$version = & (Join-Path $Dest "ffmpeg.exe") -version | Select-Object -First 1
if (-not $version.StartsWith("ffmpeg version $($lock.version)")) {
    throw "FFmpeg 版本不符：$version"
}
Write-Host "[ffmpeg] 就绪: $Dest"
Write-Host "        $version"
