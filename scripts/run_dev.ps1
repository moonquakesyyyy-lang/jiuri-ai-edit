# 开发模式启动：后端(8760) + 前端 dev server（存在则启动）+ 桌面壳（可选）
# 用法： pwsh -File scripts\run_dev.ps1 [-NoWindow] [-NoFrontend]
param(
    [switch]$NoWindow,
    [switch]$NoFrontend,
    [int]$Port = 8760
)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

$env:PYTHONPATH = (Join-Path $root "backend") + [IO.Path]::PathSeparator + (Join-Path $root "desktop")
$env:JIURI_DATA_DIR = Join-Path $root ".devdata"
$env:JIURI_DEBUG = "1"
New-Item -ItemType Directory -Force $env:JIURI_DATA_DIR | Out-Null

$frontend = Join-Path $root "frontend"
$devUrl = ""
if (-not $NoFrontend -and (Test-Path (Join-Path $frontend "package.json"))) {
    Write-Host "[dev] 启动前端 dev server (5173)…" -ForegroundColor Cyan
    Start-Process -FilePath "cmd.exe" -ArgumentList "/c", "npm run dev" -WorkingDirectory $frontend
    $devUrl = "http://127.0.0.1:5173"
    Start-Sleep -Seconds 3
}

Write-Host "[dev] 后端 http://127.0.0.1:$Port  (数据目录 $env:JIURI_DATA_DIR)" -ForegroundColor Cyan
if ($NoWindow -or -not (Get-Command python -ErrorAction SilentlyContinue)) {
    python -m jiuri --port $Port --no-auth --print-bootstrap
} else {
    $args = @("desktop/main.py", "--dev-url", $devUrl)
    if (-not $devUrl) { $args = @("desktop/main.py") }
    python @args
}
