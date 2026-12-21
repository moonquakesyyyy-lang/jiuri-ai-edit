# 冒烟测试：后端健康/鉴权 + 桌面启动链路 + FFmpeg 可用性
# 用法： pwsh -File scripts\smoke_test.ps1 [-SkipPytest]
param([switch]$SkipPytest)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

if (-not $SkipPytest) {
    Write-Host "[smoke] 后端与桌面单测…" -ForegroundColor Cyan
    python -m pytest tests/backend/test_health_auth.py tests/integration -q
    if ($LASTEXITCODE -ne 0) { throw "冒烟测试失败" }
}

Write-Host "[smoke] 桌面启动链路自检…" -ForegroundColor Cyan
$smokeRoot = Join-Path $root ".smoke"
New-Item -ItemType Directory -Force $smokeRoot | Out-Null
$data = Join-Path $smokeRoot "data"
$json = Join-Path $smokeRoot "result.json"
python desktop/main.py --smoke --smoke-out $json --data-dir $data
if ($LASTEXITCODE -ne 0) { throw "桌面自检失败" }
$result = Get-Content $json -Raw -Encoding UTF8 | ConvertFrom-Json
$result | ConvertTo-Json -Compress | Write-Host
if (-not $result.ok) { throw "健康检查未通过" }
if (-not $result.ffmpeg) { throw "未找到 FFmpeg" }

Write-Host "[smoke] 通过（前端模式: $($result.frontend.mode)）" -ForegroundColor Green
