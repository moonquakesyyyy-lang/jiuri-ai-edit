@echo off
chcp 936 >nul
setlocal
set "SRC=%~dp0redist\WebView2\MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
if not exist "%SRC%" (
  echo 未找到随包离线运行时：%SRC%
  pause
  exit /b 1
)
reg query "HKLM\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" /v pv >nul 2>&1
if not errorlevel 1 (
  echo 已检测到 WebView2 运行时，无需安装。
  pause
  exit /b 0
)
echo 正在安装随包离线 WebView2 运行时（安装过程不联网）...
"%SRC%" /install
echo 退出码：%ERRORLEVEL%
pause
