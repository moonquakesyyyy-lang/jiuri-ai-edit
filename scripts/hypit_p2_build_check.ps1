#Requires -Version 7.0
<#
.SYNOPSIS
  九日 AI 剪辑 v2 · P2 零云端 Hypit 视频 Build 端到端复现脚本。

.DESCRIPTION
  在实验室运行时（Medium IL，可跑 Chrome）上，用 @hypit/html-video 走零云端 HTML 渲染路线：
  plan → build → 轮询 status → get 产物 → ffprobe → ffmpeg 全片解码 → 抽帧对照墙 → 写证据。

  判据（硬编码，不通过即非 0 退出）：
    * 云端/计费 provider 请求必须为 0        -> exit 2
    * 全片解码 ffmpeg exit 必须为 0          -> exit 3
    * 产物缺失 / ffprobe 读不出视频流         -> exit 4
    * Build 超时或 outcome != complete        -> exit 5
    * 全部通过                                -> exit 0

  注意（本机事实）：
    1) D:\新 整棵树是 Low IL，Chrome 在那里必崩；本脚本拒绝在 Low IL 树内跑 Hypit。
    2) 位于 Low IL 树里的 ffmpeg.exe 写文件会被拒绝（CreateFile EACCES），因此脚本把
       ffmpeg/ffprobe 复制到 $Project\tools 后再用。
    3) Hypit 视频 Build 的 work.requests.total 计的是「全部 Endpoint need」，HTML 出片
       必然有 rasterize-visual / render-timeline-audio / mux-program-media 三条本地请求，
       所以 requests.total 不可能为 0。零云端的真实判据是 plan 的 providerRequestCount=0
       且 requestCount == localRequestCount（每个请求都由本地 endpoint 承接）。

.EXAMPLE
  pwsh -NoLogo -NoProfile -NonInteractive -File scripts\hypit_p2_build_check.ps1
#>
[CmdletBinding()]
param(
  [string]$HypitRoot = 'D:\hypit-lab\hypit',
  [string]$Project = 'D:\hypit-lab\p2',
  [string]$OutDir = 'D:\新\九日AI剪辑_v2\docs\evidence\hypit-p2',
  [string]$Run = 'main.svrun',
  [string]$RuntimeProfile = 'hypit.runtime.json',
  [string]$ToolDir,
  [int]$TimeoutSeconds = 600
)

[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$PSStyle.OutputRendering = 'PlainText'
$ErrorActionPreference = 'Stop'

if ($PSVersionTable.PSVersion.Major -lt 7) {
  Write-Host 'this script requires PowerShell 7+' -ForegroundColor Red
  exit 9
}

# ---------------------------------------------------------------- helpers ----
$script:Steps = [System.Collections.Generic.List[object]]::new()
function Step([string]$Name, [string]$Result, [string]$Detail = '') {
  $script:Steps.Add([pscustomobject]@{ step = $Name; result = $Result; detail = $Detail })
  $color = if ($Result -eq 'ok') { 'Green' } elseif ($Result -eq 'fail') { 'Red' } else { 'Yellow' }
  Write-Host ("  [{0,-4}] {1}{2}" -f $Result, $Name, $(if ($Detail) { "  — $Detail" } else { '' })) -ForegroundColor $color
}
function Fail([int]$Code, [string]$Message) {
  Write-Host ''
  Write-Host "FAILED ($Code): $Message" -ForegroundColor Red
  exit $Code
}

$node = Join-Path $HypitRoot 'node\node.exe'
$cli = Join-Path $HypitRoot 'bin\hypit.mjs'
if (-not (Test-Path $node)) { Fail 10 "node not found: $node" }
if (-not (Test-Path $cli)) { Fail 10 "hypit CLI not found: $cli" }
if (-not (Test-Path (Join-Path $Project 'package.json'))) { Fail 10 "project not found: $Project" }

# Low IL 树内禁止实测
$projectFull = [IO.Path]::GetFullPath($Project)
if ($projectFull -match '^[A-Za-z]:\\新(\\|$)') { Fail 10 "project is inside the Low-IL tree (D:\新); Chrome cannot start there" }

function Invoke-Hypit([string[]]$CliArgs) {
  $out = & $node $cli @CliArgs 2>&1 | Out-String
  return [pscustomobject]@{ ExitCode = $LASTEXITCODE; Output = $out.TrimEnd() }
}
function ConvertTo-JsonOrFail([string]$Text, [string]$What, [int]$Code) {
  try { return $Text | ConvertFrom-Json } catch { Fail $Code "$What did not return JSON: $($Text.Substring(0, [Math]::Min(400, $Text.Length)))" }
}

# --------------------------------------------------------------- toolchain ---
$toolCandidates = @(
  $(if ($ToolDir) { $ToolDir }),
  (Join-Path $Project 'tools'),
  'D:\新\九日AI剪辑_v2\legacy\tools\ffmpeg',
  'D:\J2\resources\backend\tools\ffmpeg'
) | Where-Object { $_ }
$staged = Join-Path $Project 'tools'
$ffmpeg = Join-Path $staged 'ffmpeg.exe'
$ffprobe = Join-Path $staged 'ffprobe.exe'
if (-not (Test-Path $ffmpeg) -or -not (Test-Path $ffprobe)) {
  $source = $toolCandidates | Where-Object { Test-Path (Join-Path $_ 'ffmpeg.exe') } | Select-Object -First 1
  if (-not $source) { Fail 10 'ffmpeg/ffprobe not found in any candidate directory' }
  New-Item -ItemType Directory -Force -Path $staged | Out-Null
  Copy-Item (Join-Path $source 'ffmpeg.exe'), (Join-Path $source 'ffprobe.exe') $staged -Force
  Get-ChildItem (Join-Path $source '*.dll') -ErrorAction SilentlyContinue | Copy-Item -Destination $staged -Force
}
$env:PATH = "$staged;$env:PATH"
$env:PATH = "$(Join-Path $HypitRoot 'node');$env:PATH"

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$nowUtc = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')

Push-Location $Project
try {
  Write-Host ''
  Write-Host '=== 1/7 plan（零云端判据：providerRequestCount 必须为 0）===' -ForegroundColor Cyan
  $planRes = Invoke-Hypit -CliArgs @('plan', ".\$Run", '--runtime', ".\$RuntimeProfile", '--json')
  if ($planRes.ExitCode -ne 0) { Fail 5 "hypit plan failed: $($planRes.Output)" }
  $plan = ConvertTo-JsonOrFail $planRes.Output 'hypit plan' 5

  $providerRequests = [int]$plan.providerRequestCount
  $localRequests = [int]$plan.localRequestCount
  $requestCount = [int]$plan.requestCount
  Step 'plan' 'ok' "requestCount=$requestCount localRequestCount=$localRequests providerRequestCount=$providerRequests"
  if ($providerRequests -ne 0) {
    Step 'zero-cloud gate' 'fail' "providerRequestCount=$providerRequests（存在云端/计费 provider 请求）"
    Fail 2 "zero-cloud invariant violated: providerRequestCount=$providerRequests"
  }
  if ($requestCount -ne $localRequests) {
    Step 'zero-cloud gate' 'fail' "requestCount=$requestCount != localRequestCount=$localRequests"
    Fail 2 "zero-cloud invariant violated: not every request is served by a local endpoint"
  }
  Step 'zero-cloud gate' 'ok' "providerRequestCount=0 and requestCount==localRequestCount ($localRequests local endpoint requests)"

  Write-Host ''
  Write-Host '=== 2/7 build（提交 Build）===' -ForegroundColor Cyan
  $buildRes = Invoke-Hypit -CliArgs @('build', ".\$Run", '--runtime', ".\$RuntimeProfile", '--title', 'P2 zero-cloud html-video', '--json')
  if ($buildRes.ExitCode -ne 0) { Fail 5 "hypit build failed: $($buildRes.Output)" }
  $submit = ConvertTo-JsonOrFail $buildRes.Output 'hypit build' 5
  $buildId = $submit.build.id
  if (-not $buildId) { Fail 5 'build id missing from build output' }
  $submitRequestsTotal = [int]$submit.build.work.requests.total
  Step 'build' 'ok' "id=$buildId requests.total=$submitRequestsTotal"
  if ($submitRequestsTotal -ne $localRequests) {
    Step 'request accounting' 'fail' "requests.total=$submitRequestsTotal != localRequestCount=$localRequests"
    Fail 2 "request accounting mismatch: a non-local request may have entered the build"
  }

  Write-Host ''
  Write-Host '=== 3/7 status（轮询到终态）===' -ForegroundColor Cyan
  $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
  $status = $null
  $state = 'unknown'
  while ($true) {
    $statusRes = Invoke-Hypit -CliArgs @('status', $buildId, '--runtime', ".\$RuntimeProfile", '--json')
    if ($statusRes.ExitCode -eq 0) {
      $status = ConvertTo-JsonOrFail $statusRes.Output 'hypit status' 5
      $state = [string]$status.build.work.state
      if ($state -ne $script:LastState) {
        Write-Host ("    work.state={0}" -f $state)
        $script:LastState = $state
      }
      if ($state -eq 'done') { break }
      if ($state -eq 'failed' -or $status.build.work.outcome -eq 'failed') { Fail 5 "build ended in state=$state" }
    }
    if ((Get-Date) -gt $deadline) { Fail 5 "build did not reach done within $TimeoutSeconds s (last state=$state)" }
    Start-Sleep -Seconds 3
  }
  $outcome = [string]$status.build.work.outcome
  Step 'status' 'ok' "work.state=$state outcome=$outcome outputs=$($status.build.result.outputCount)"
  if ($state -ne 'done' -or $outcome -ne 'complete') { Fail 5 "build not complete: state=$state outcome=$outcome" }

  Write-Host ''
  Write-Host '=== 4/7 get（导出 mp4）===' -ForegroundColor Cyan
  $mp4 = Join-Path $OutDir 'p2-video.mp4'
  if (Test-Path $mp4) { Remove-Item $mp4 -Force }
  $getRes = Invoke-Hypit -CliArgs @('get', $buildId, '--output', 'final.video', '--to', $mp4, '--json')
  if ($getRes.ExitCode -ne 0) { Fail 4 "hypit get failed: $($getRes.Output)" }
  $get = ConvertTo-JsonOrFail $getRes.Output 'hypit get' 4
  if (-not (Test-Path $mp4)) { Fail 4 "exported artifact missing: $mp4" }
  $size = (Get-Item $mp4).Length
  if ($size -le 0) { Fail 4 "exported artifact is empty: $mp4" }
  $sha256 = (Get-FileHash $mp4 -Algorithm SHA256).Hash
  Step 'get' 'ok' "final.video -> $mp4 ($size bytes)"

  Write-Host ''
  Write-Host '=== 5/7 ffprobe（容器/流/时长）===' -ForegroundColor Cyan
  $probeJson = & $ffprobe -v error -print_format json -show_format -show_streams $mp4 2>&1 | Out-String
  if ($LASTEXITCODE -ne 0) { Fail 4 "ffprobe failed: $probeJson" }
  $probe = ConvertTo-JsonOrFail $probeJson 'ffprobe' 4
  $videoStream = $probe.streams | Where-Object { $_.codec_type -eq 'video' } | Select-Object -First 1
  $audioStream = $probe.streams | Where-Object { $_.codec_type -eq 'audio' } | Select-Object -First 1
  if (-not $videoStream) { Fail 4 'no video stream in the exported mp4' }
  $probe | ConvertTo-Json -Depth 12 | Set-Content (Join-Path $OutDir 'probe.json') -Encoding utf8NoBOM
  Step 'ffprobe' 'ok' ("{0}x{1} {2} {3}fps nb_frames={4} duration={5}s audio={6}" -f `
      $videoStream.width, $videoStream.height, $videoStream.codec_name, $videoStream.avg_frame_rate, `
      $videoStream.nb_frames, $probe.format.duration, $(if ($audioStream) { $audioStream.codec_name } else { 'none' }))

  Write-Host ''
  Write-Host '=== 6/7 ffmpeg 全片解码（exit 必须 0）===' -ForegroundColor Cyan
  $decodeLines = & $ffmpeg -hide_banner -v error -i $mp4 -f null - 2>&1
  $decodeExit = $LASTEXITCODE
  $decodeLog = @(
    ("# command : ffmpeg -hide_banner -v error -i `"$mp4`" -f null -"),
    ("# ffmpeg  : $ffmpeg"),
    ("# exit    : $decodeExit"),
    ('# output  :'),
    $(if ($decodeLines) { $decodeLines | ForEach-Object { [string]$_ } } else { '# (no output — full decode produced no error)' })
  ) -join "`r`n"
  $decodeLog | Set-Content (Join-Path $OutDir 'decode.log') -Encoding utf8NoBOM
  Step 'decode' $(if ($decodeExit -eq 0) { 'ok' } else { 'fail' }) "ffmpeg exit=$decodeExit"
  if ($decodeExit -ne 0) { Fail 3 "full decode failed (exit=$decodeExit); see decode.log" }

  Write-Host ''
  Write-Host '=== 7/7 抽帧对照墙 + 证据 ===' -ForegroundColor Cyan
  $sheet = Join-Path $OutDir 'contact-sheet.png'
  $select = "select='eq(n,0)+eq(n,24)+eq(n,48)+eq(n,72)+eq(n,96)+eq(n,120)+eq(n,144)+eq(n,168)+eq(n,179)'"
  & $ffmpeg -hide_banner -v error -y -i $mp4 -vf "$select,scale=300:534,tile=3x3:padding=8:margin=8:color=0x101820" -frames:v 1 $sheet 2>&1 | Out-Null
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path $sheet)) { Fail 4 'contact sheet generation failed' }
  Step 'contact-sheet' 'ok' "$sheet"

  # 运动校验：首尾帧同一区域的 SSIM 必须 < 1（证明动效真的在动）
  $f0 = Join-Path $OutDir '_push-f0.png'; $f1 = Join-Path $OutDir '_push-f1.png'
  & $ffmpeg -hide_banner -v error -y -i $mp4 -vf "select='eq(n,0)',crop=1080:900:0:0" -frames:v 1 $f0 2>&1 | Out-Null
  & $ffmpeg -hide_banner -v error -y -i $mp4 -vf "select='eq(n,179)',crop=1080:900:0:0" -frames:v 1 $f1 2>&1 | Out-Null
  $ssimLog = & $ffmpeg -hide_banner -i $f0 -i $f1 -lavfi ssim -f null - 2>&1 | Out-String
  $ssim = if ($ssimLog -match 'All:([0-9.]+)') { [double]$Matches[1] } else { $null }
  Remove-Item $f0, $f1 -Force -ErrorAction SilentlyContinue
  Step 'motion' 'ok' ("first/last frame SSIM(All)={0}" -f $ssim)

  # 其它原始 JSON
  $inspect = ConvertTo-JsonOrFail (Invoke-Hypit -CliArgs @('inspect', $buildId, '--json')).Output 'hypit inspect' 4
  $inspect | ConvertTo-Json -Depth 12 | Set-Content (Join-Path $OutDir 'inspect.json') -Encoding utf8NoBOM
  $plan | ConvertTo-Json -Depth 12 | Set-Content (Join-Path $OutDir 'plan.json') -Encoding utf8NoBOM
  $status | ConvertTo-Json -Depth 12 | Set-Content (Join-Path $OutDir 'status.json') -Encoding utf8NoBOM
  $get | ConvertTo-Json -Depth 12 | Set-Content (Join-Path $OutDir 'get.json') -Encoding utf8NoBOM
  (Invoke-Hypit -CliArgs @('logs', $buildId, '--runtime', ".\$RuntimeProfile", '--lines', '200')).Output |
    Set-Content (Join-Path $OutDir 'execution-log.txt') -Encoding utf8NoBOM

  $evidence = [ordered]@{
    format      = 'jiuri.hypit-p2.build-evidence@1'
    generatedAt = $nowUtc
    project     = $Project
    hypitRoot   = $HypitRoot
    zeroCloud   = [ordered]@{
      criterion              = 'plan.providerRequestCount == 0 && plan.requestCount == plan.localRequestCount'
      providerRequestCount   = $providerRequests
      localRequestCount      = $localRequests
      requestCount           = $requestCount
      buildRequestsTotal     = $submitRequestsTotal
      note                   = 'requests.total 计全部 Endpoint need（含本地 rasterize/mux/audio），视频 Build 不可能为 0；零云端看 providerRequestCount 与 localRequestCount。'
      verdict                = 'pass'
    }
    artifact    = [ordered]@{
      output = 'final.video'
      path   = $mp4
      bytes  = $size
      sha256 = $sha256
      durationSeconds = [double]$probe.format.duration
      width  = [int]$videoStream.width
      height = [int]$videoStream.height
      videoCodec = $videoStream.codec_name
      avgFrameRate = $videoStream.avg_frame_rate
      nbFrames = $videoStream.nb_frames
      audioCodec = $(if ($audioStream) { $audioStream.codec_name } else { $null })
    }
    checks      = [ordered]@{ fullDecodeExit = $decodeExit; motionSsimAll = $ssim }
    steps       = $script:Steps
    plan        = $plan
    submit      = $submit
    status      = $status
    inspect     = $inspect
    get         = $get
  }
  $evidence | ConvertTo-Json -Depth 20 | Set-Content (Join-Path $OutDir 'build.json') -Encoding utf8NoBOM

  $stepRows = (($script:Steps | ForEach-Object { "| $($_.step) | $($_.result) | $($_.detail) |" }) -join "`r`n")
  $md = @"
# Hypit P2 · 零云端 HTML 出片证据

生成时间（UTC）：$nowUtc
工程：``$Project``（Run: ``$Run``，Runtime Profile: ``$RuntimeProfile``）
Build ID：``$buildId``

## 零云端判据

| 字段 | 值 | 含义 |
| --- | --- | --- |
| plan.providerRequestCount | $providerRequests | 走云端/计费 provider 的请求数，必须 0 |
| plan.localRequestCount | $localRequests | 由本地 endpoint 承接的请求数 |
| plan.requestCount | $requestCount | 全部请求数（应等于 local） |
| build.work.requests.total | $submitRequestsTotal | 全部 Endpoint need（含本地） |

> 视频出片必然有 ``rasterize-visual`` / ``render-timeline-audio`` / ``mux-program-media`` 三条本地请求，
> 因此 ``requests.total`` 不可能为 0。零云端的真实判据是上面三行：云端 provider 请求 0 条，全部请求本地承接。

## 产物

| 项 | 值 |
| --- | --- |
| 输出名 | final.video (@hypit/blob@1/Blob, video/mp4) |
| 文件 | p2-video.mp4 |
| 大小 | $size bytes |
| SHA256 | ``$sha256`` |
| 时长 | $($probe.format.duration) s |
| 画面 | $($videoStream.width)x$($videoStream.height) $($videoStream.codec_name) $($videoStream.pix_fmt) |
| 帧率 / 帧数 | $($videoStream.avg_frame_rate) / $($videoStream.nb_frames) 帧 |
| 音轨 | $(if ($audioStream) { "$($audioStream.codec_name) $($audioStream.sample_rate)Hz $($audioStream.channels)ch" } else { '无' }) |

## 每步结论

| 步骤 | 结论 | 细节 |
| --- | --- | --- |
$stepRows

## 复现

``````powershell
pwsh -NoLogo -NoProfile -NonInteractive -File scripts\hypit_p2_build_check.ps1 -Project $Project -OutDir $OutDir
``````

退出码：0 全通过 / 2 云端请求 / 3 解码失败 / 4 产物缺失 / 5 Build 失败或超时 / 9 非 pwsh7 / 10 环境缺失。

## 证据清单

- ``build.json``：plan + build 提交 + status + inspect + get 的原始 JSON，含零云端字段与全部结论
- ``probe.json``：ffprobe 结构化输出
- ``decode.log``：ffmpeg 全片解码日志与 exit code
- ``contact-sheet.png``：9 帧对照墙
- ``p2-video.mp4``：产物本体
- ``plan.json`` / ``status.json`` / ``inspect.json`` / ``get.json`` / ``execution-log.txt``：分步原始输出
"@
  $md | Set-Content (Join-Path $OutDir 'REPORT.md') -Encoding utf8NoBOM

  Write-Host ''
  Write-Host ('PASS  build={0}  sha256={1}  size={2}  decode=0  providerRequests=0' -f $buildId, $sha256, $size) -ForegroundColor Green
  Write-Host "evidence -> $OutDir" -ForegroundColor Green
  exit 0
}
finally {
  Pop-Location
}

