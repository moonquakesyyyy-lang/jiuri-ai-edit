@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo ========================================
echo   九日AI剪辑 - 随包环境自检
echo   （全部依赖都应在本目录内，不查本机安装）
echo ========================================
set FAIL=0
if not exist "九日AI剪辑.exe"                            ( echo [X] 缺少主程序 九日AI剪辑.exe & set FAIL=1 )
if not exist "legacy\runtime\python\python.exe"           ( echo [X] 缺少原引擎运行时 legacy\runtime\python & set FAIL=1 )
if not exist "legacy\app\src\web_server.py"              ( echo [X] 缺少原引擎源码 legacy\app\src\web_server.py & set FAIL=1 )
if not exist "legacy\tools\ffmpeg\ffmpeg.exe"            ( echo [X] 缺少 FFmpeg & set FAIL=1 )
if not exist "legacy\vendor\hypit\node\node.exe"         ( echo [X] 缺少 Hypit Node 引擎 & set FAIL=1 )
if not exist "legacy\vendor\hypit\bin\hypit.mjs"         ( echo [X] 缺少 Hypit CLI & set FAIL=1 )
if not exist "legacy\runtime\kino\python.exe"            ( echo [X] 缺少 Kino 运行时 & set FAIL=1 )
if not exist "legacy\vendor\hypit\browser\chrome-headless-shell-win64\chrome-headless-shell.exe" ( echo [X] 缺少随包 Hypit 浏览器 & set FAIL=1 )
if exist "legacy\config.ini" ( echo [OK] legacy\config.ini 存在 ) else ( echo [X] 缺少 legacy\config.ini & set FAIL=1 )
if "%FAIL%"=="1" ( echo. & echo 结论：包不完整，请重新解压完整 ZIP ^(建议 7-Zip / Bandizip^)。 & pause & exit /b 1 )

echo.
echo --- 版本探测 ---
"legacy\vendor\hypit\node\node.exe" --version
"legacy\vendor\hypit\node\node.exe" "legacy\vendor\hypit\bin\hypit.mjs" --version
"legacy\runtime\kino\python.exe" -c "import kinocut, kinocut_sound; print('kinocut', getattr(kinocut,'__version__','?'))"
"legacy\vendor\hypit\browser\chrome-headless-shell-win64\chrome-headless-shell.exe" --version
"legacy\tools\ffmpeg\ffmpeg.exe" -version 2>&1 | findstr /i "ffmpeg version"
"legacy\runtime\python\python.exe" -c "import fastapi, uvicorn, pydantic, sys; print('engine runtime', sys.version.split()[0], 'fastapi', fastapi.__version__)"

echo.
echo 结论：随包依赖齐全（以上若全部打印版本号即通过）。
echo 下一步：双击 九日AI剪辑.exe 启动；原引擎会在后台自动拉起。
pause
