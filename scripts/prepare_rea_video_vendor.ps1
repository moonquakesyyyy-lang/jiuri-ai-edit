<#
.SYNOPSIS
  还原随包内置的 rea-video 分析器（vendor/rea-video + vendor/rea-video-python）。

.DESCRIPTION
  vendor/ 约 230 MB，不进 git，构建机用这个脚本还原：
    1. 上游源码 -> vendor/rea-video（不含 tests/eval/docs）
    2. 嵌入式 CPython 3.12.10 -> vendor/rea-video-python
    3. numpy / opencv-python-headless / Pillow / PyYAML / onnxruntime / RapidOCR -> Lib\site-packages
    4. 写 python312._pth（嵌入式发行版会忽略 PYTHONPATH，必须靠 _pth 找到源码与依赖）
    5. 冒烟：依赖导入 + 离线初始化 RapidOCR 本地模型

  模型权重（vendor/rea-video/models 下两个 .onnx，约 64 MB）不在这里下：
  上游首次真实分析时自动下载，用 REA_VIDEO_MODELS 指向该目录即可固化随包。

.EXAMPLE
  pwsh -NoProfile -File scripts\prepare_rea_video_vendor.ps1
  pwsh -NoProfile -File scripts\prepare_rea_video_vendor.ps1 -Source D:\新\_repos\rea-video-audit -Force
#>
[CmdletBinding()]
param(
  [string]$Source = 'D:\新\_repos\rea-video-audit',
  [string]$Root = (Split-Path -Parent $PSScriptRoot),
  [string]$PythonVersion = '3.12.10',
  [switch]$Force
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$PSStyle.OutputRendering = 'PlainText'

$vendor = Join-Path $Root 'vendor'
$srcDst = Join-Path $vendor 'rea-video'
$pyDst = Join-Path $vendor 'rea-video-python'

function Step($text) { Write-Host ("[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $text) }

if (-not (Test-Path $Source)) { throw "上游源码不存在：$Source" }
if (-not (Test-Path (Join-Path $Source 'rea_video\__init__.py'))) { throw "不是 rea-video 源码树：$Source" }

New-Item -ItemType Directory -Force -Path $vendor | Out-Null

# 1. 源码
if ((Test-Path $srcDst) -and -not $Force) {
  Step "已存在，跳过源码复制：vendor\rea-video"
} else {
  Step "复制上游源码 -> vendor\rea-video"
  if (Test-Path $srcDst) { Remove-Item $srcDst -Recurse -Force }
  New-Item -ItemType Directory -Force -Path $srcDst | Out-Null
  robocopy (Join-Path $Source 'rea_video') (Join-Path $srcDst 'rea_video') /E /XD __pycache__ /R:1 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
  if ($LASTEXITCODE -ge 8) { throw "robocopy 失败：$LASTEXITCODE" }
  foreach ($f in @('pyproject.toml', 'README.md', 'README_en.md')) {
    $p = Join-Path $Source $f
    if (Test-Path $p) { Copy-Item $p $srcDst -Force }
  }
}

# 2. 嵌入式 Python
$pyExe = Join-Path $pyDst 'python.exe'
if ((Test-Path $pyExe) -and -not $Force) {
  Step "已存在，跳过解释器：vendor\rea-video-python"
} else {
  Step "下载嵌入式 CPython $PythonVersion"
  if (Test-Path $pyDst) { Remove-Item $pyDst -Recurse -Force }
  New-Item -ItemType Directory -Force -Path $pyDst | Out-Null
  $zip = Join-Path $env:TEMP ("python-{0}-embed-amd64.zip" -f $PythonVersion)
  if (-not (Test-Path $zip)) {
    Invoke-WebRequest -Uri ("https://www.python.org/ftp/python/{0}/python-{0}-embed-amd64.zip" -f $PythonVersion) `
      -OutFile $zip -UseBasicParsing
  }
  Expand-Archive -LiteralPath $zip -DestinationPath $pyDst -Force

  # 3. 依赖
  Step "安装上游依赖到随包 site-packages"
  $site = Join-Path $pyDst 'Lib\site-packages'
  New-Item -ItemType Directory -Force -Path $site | Out-Null
  & python -m pip install --target $site --no-warn-script-location --quiet `
      numpy opencv-python-headless Pillow PyYAML onnxruntime
  if ($LASTEXITCODE -ne 0) { throw "pip install 失败：$LASTEXITCODE" }

  # 4. _pth：嵌入式发行版忽略 PYTHONPATH，源码与依赖都必须写进这里
  Step "写 python312._pth"
  $minor = ($PythonVersion -split '\.')[0..1] -join ''
  @(
    'python312.zip',
    '.',
    'Lib\site-packages',
    '..\rea-video',
    '',
    'import site'
  ) | Set-Content -LiteralPath (Join-Path $pyDst ("python{0}._pth" -f $minor)) -Encoding ascii
}

# 5. OCR：已有解释器也要补齐，沿用 headless OpenCV，避免重复安装 GUI OpenCV。
$site = Join-Path $pyDst 'Lib\site-packages'
$ocrRequirements = Join-Path $PSScriptRoot 'requirements-rea-ocr.txt'
Step "核对固定版本 OCR 依赖"
& $pyExe -c "import importlib.metadata as m,pathlib,sys;rows=pathlib.Path(sys.argv[1]).read_text().splitlines();sys.exit(0 if all(m.version(r.split('==')[0])==r.split('==')[1] for r in rows if r.strip()) else 1)" $ocrRequirements 2>$null
if ($LASTEXITCODE -ne 0) {
  & python -m pip install --target $site --upgrade --no-deps --no-warn-script-location --quiet -r $ocrRequirements
  if ($LASTEXITCODE -ne 0) { throw "OCR 依赖安装失败：$LASTEXITCODE" }
}

# 6. 冒烟
Step "冒烟：依赖 + 上游包导入"
Push-Location $pyDst
try {
  & '.\python.exe' -c "import numpy,cv2,onnxruntime,yaml,PIL,rea_video;print('numpy',numpy.__version__,'cv2',cv2.__version__,'ort',onnxruntime.__version__,'rea_video',getattr(rea_video,'__version__','?'))"
  if ($LASTEXITCODE -ne 0) { throw "冒烟失败：$LASTEXITCODE" }
  & '.\python.exe' -c "import sys;sys.addaudithook(lambda e,a: (_ for _ in ()).throw(OSError('Offline OCR smoke')) if e in ('socket.connect','socket.getaddrinfo','socket.sendto') else None);from rapidocr_onnxruntime import RapidOCR;RapidOCR(intra_op_num_threads=2,inter_op_num_threads=2);print('OCR local models ready')"
  if ($LASTEXITCODE -ne 0) { throw "OCR 本地模型初始化失败：$LASTEXITCODE" }
} finally {
  Pop-Location
}

$stat = Get-ChildItem $vendor -Recurse -File | Measure-Object -Property Length -Sum
Step ("完成：vendor = {0:N0} 个文件，{1:N1} MB" -f $stat.Count, ($stat.Sum / 1MB))
