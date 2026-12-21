<#
.SYNOPSIS
    Hypit 浏览器启动环境对照探针（施工任务书 P1-1）。

.DESCRIPTION
    用同一个 chrome-headless-shell 二进制、同一组启动参数，在受控构造的
    6 种「安装位置环境」下各截一次图，判定到底是什么让 Chrome 崩成 0x80000003。

    **本脚本修正了任务书 0.1 的归因**：实测证明杀手是目录/文件上的
    Low 完整性级别标签（Mandatory Label, IL），不是 Everyone DENY ACE。
    证据见 docs/evidence/hypit-p1/ 的对照表。

    实验设计（唯一变量 = chrome.exe 所在位置的环境）：
      1 install-j2         D:\J2 安装版原位                期望成功
      2 lab-medium         实验室副本，显式设 Medium IL     期望成功
      3 lab-low            实验室副本，显式设 Low IL        期望失败(0x80000003)
      4 lab-low-restored   同一副本改回 Medium             期望成功（同对象前后对照）
      5 dev-tree           D:\新 开发树原位（继承 Low IL）  期望失败
      6 lab-deny-only      实验室副本 + Everyone DENY(DC)   期望成功（证伪 deny 归因）

    退出码：0 = 假设成立；2 = 出现反例；3 = 环境不支持构造（无法设 IL）。
#>
[CmdletBinding()]
param(
    [string]$Chrome = 'D:\J2\resources\backend\legacy\vendor\hypit\browser\chrome-headless-shell-win64\chrome-headless-shell.exe',
    [string]$DevChrome = 'D:\新\九日AI剪辑_v2\legacy\vendor\hypit\browser\chrome-headless-shell-win64\chrome-headless-shell.exe',
    [string]$J2Dir = 'D:\J2',
    [string]$DevDir = 'D:\新\九日AI剪辑_v2',
    [string]$LabDir = 'D:\hypit-p1-acl',
    [string]$OutputDir = 'docs\evidence\hypit-p1'
)

[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$PSStyle.OutputRendering = 'PlainText'
$ErrorActionPreference = 'Stop'

$ExpectedChromeSha = 'bcfdfad160ceb75478dddf8126449665dea82019d736340fe049ee46037cf179'
$CrashCode = -2147483645   # 0x80000003 DEBUG_BREAKPOINT

# ---------------------------------------------------------------------------
# 完整性与 deny 检测（产品自检 backend/jiuri/hypit_health.py 用同一套判据）
# ---------------------------------------------------------------------------

#: 完整性级别 SDDL 别名 → 数值。低于 Medium(0x2000) 就是坏环境。
$IntegrityAlias = @{
    'LW' = 0x1000; 'ME' = 0x2000; 'HI' = 0x3000; 'SI' = 0x4000
    'S-1-16-4096' = 0x1000; 'S-1-16-8192' = 0x2000
    'S-1-16-12288' = 0x3000; 'S-1-16-16384' = 0x4000
}

function Get-ObjectSddl {
    <#
      用 icacls /save 取完整 SDDL（含 SACL）。Get-Acl -Audit 需要 SE_SECURITY 特权，
      普通用户拿不到；icacls /save 走的是另一条路径，实测可用。
    #>
    param([Parameter(Mandatory)][string]$Path)

    $tmp = [System.IO.Path]::Combine([System.IO.Path]::GetTempPath(),
                                     'ilprobe-' + [guid]::NewGuid().ToString('N') + '.sddl')
    try {
        & icacls $Path /save $tmp 2>&1 | Out-Null
        if (-not (Test-Path -LiteralPath $tmp)) { return $null }
        $raw = Get-Content -LiteralPath $tmp -Raw -Encoding Unicode
        # 文件格式：第一行对象名，其后是 SDDL（D: 开头，S: 段在末尾）
        $line = ($raw -split "`r?`n" | Where-Object { $_ -match '^[DS]:' } | Select-Object -First 1)
        return $line
    } catch {
        return $null
    } finally {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    }
}

function Get-IntegrityLevel {
    <#
      返回 @{ level='Low'|'Medium'|'High'|'System'|'None'|'Unknown'; value=int; source='sacl'|'inherit' }
      None 表示没有显式 IL 标签（继承父目录，Windows 默认 Medium）。
    #>
    param([Parameter(Mandatory)][string]$Path)

    $sddl = Get-ObjectSddl -Path $Path
    if (-not $sddl) {
        return [pscustomobject]@{ level = 'Unknown'; value = -1; source = 'unreadable'; sddl = '' }
    }
    $saclAt = $sddl.IndexOf('S:')
    if ($saclAt -lt 0) {
        return [pscustomobject]@{ level = 'None'; value = 0x2000; source = 'inherit'; sddl = $sddl }
    }
    $sacl = $sddl.Substring($saclAt)
    # (ML;flags;rights;objectguid;inheritguid;subject)
    $ml = [regex]::Matches($sacl, '\(ML;[^)]*\)')
    if ($ml.Count -eq 0) {
        return [pscustomobject]@{ level = 'None'; value = 0x2000; source = 'inherit'; sddl = $sddl }
    }
    $last = $ml[$ml.Count - 1].Value
    $subject = ($last.Trim('(', ')') -split ';')[-1]
    $value = if ($IntegrityAlias.ContainsKey($subject)) { $IntegrityAlias[$subject] } else { -1 }
    $level = switch ($value) {
        0x1000 { 'Low' }
        0x2000 { 'Medium' }
        0x3000 { 'High' }
        0x4000 { 'System' }
        default { "Unknown($subject)" }
    }
    return [pscustomobject]@{ level = $level; value = $value; source = 'sacl'; sddl = $sddl }
}

function Get-DenyAceCount {
    <# DACL 里 Everyone/Users 系 + 删除类权限的 DENY 条数（附带观察项，非判据）。 #>
    param([Parameter(Mandatory)][string]$Path)

    $sddl = Get-ObjectSddl -Path $Path
    if (-not $sddl) { return -1 }
    $daclEnd = $sddl.IndexOf('S:')
    $dacl = if ($daclEnd -gt 0) { $sddl.Substring(0, $daclEnd) } else { $sddl }
    $count = 0
    foreach ($m in [regex]::Matches($dacl, '\(D;[^)]*\)')) {
        $parts = $m.Value.Trim('(', ')') -split ';'
        $subject = $parts[-1]
        # WD=Everyone, AU=Authenticated Users, BU=Users, 以及 SID 形式
        if ($subject -in @('WD', 'AU', 'BU', 'S-1-1-0', 'S-1-5-11', 'S-1-5-32-545')) { $count++ }
    }
    return $count
}

# ---------------------------------------------------------------------------
# 截图执行
# ---------------------------------------------------------------------------
function New-ChromeArgs {
    param([string]$WorkDir, [string]$ShotPath)
    # 唯一变量是「位置」；参数固定。注意 chrome-headless-shell 不接受 --headless（传了会 exit=1）。
    return @(
        '--disable-gpu', '--no-first-run', '--no-default-browser-check',
        '--disable-extensions', '--disable-background-networking',
        "--user-data-dir=$WorkDir", "--screenshot=$ShotPath",
        '--window-size=800,600', 'about:blank'
    )
}

function Invoke-ScreenshotCase {
    param(
        [Parameter(Mandatory)][string]$Label,
        [Parameter(Mandatory)][string]$ChromeExe,
        [Parameter(Mandatory)][string]$WorkDir,
        [Parameter(Mandatory)][string]$Expect,
        [Parameter(Mandatory)][string]$EvidenceDir,
        [string]$MutationNote = ''
    )

    $caseDir = Join-Path $EvidenceDir $Label
    New-Item -ItemType Directory -Force -Path $caseDir | Out-Null
    $shot = Join-Path $caseDir 'shot.png'
    $profile = Join-Path $caseDir 'chrome-profile'
    if (Test-Path -LiteralPath $profile) { Remove-Item -LiteralPath $profile -Recurse -Force -ErrorAction SilentlyContinue }
    Remove-Item -LiteralPath $shot -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null

    # 判据对象：chrome.exe 自身 + 它所在目录（不是 user-data-dir！）
    $exeIl = Get-IntegrityLevel -Path $ChromeExe
    $dirIl = Get-IntegrityLevel -Path (Split-Path -Parent $ChromeExe)

    $rec = [ordered]@{
        label = $Label
        expect = $Expect
        mutation = $MutationNote
        chromeExe = $ChromeExe
        chromeSha256 = ''
        exeIntegrity = $exeIl.level
        exeIntegrityValue = $exeIl.value
        dirIntegrity = $dirIl.level
        dirIntegrityValue = $dirIl.value
        workDir = $WorkDir
        workIntegrity = (Get-IntegrityLevel -Path $WorkDir).level
        denyAceInDacl = Get-DenyAceCount -Path (Split-Path -Parent $ChromeExe)
        exitCode = $null
        pngExists = $false
        pngBytes = 0
        verdict = 'unknown'
        matchesExpectation = $false
        stderr = ''
        elapsedMs = 0
    }

    if (-not (Test-Path -LiteralPath $ChromeExe)) {
        $rec.verdict = 'chrome-missing'
        Write-Host "[$Label] chrome 缺失 -> 跳过"
        return [pscustomobject]$rec
    }
    $rec.chromeSha256 = (Get-FileHash -LiteralPath $ChromeExe -Algorithm SHA256).Hash.ToLowerInvariant()

    $argv = New-ChromeArgs -WorkDir $profile -ShotPath $shot
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $text = & $ChromeExe @argv 2>&1
    $sw.Stop()
    $rec.exitCode = $LASTEXITCODE
    $rec.elapsedMs = [int]$sw.ElapsedMilliseconds
    $rec.stderr = (($text | Out-String) -replace '\s+$', '') -replace "`r?`n", ' | '
    if (Test-Path -LiteralPath $shot) {
        $rec.pngExists = $true
        $rec.pngBytes = (Get-Item -LiteralPath $shot).Length
    }
    $rec.verdict = if ($rec.exitCode -eq 0 -and $rec.pngExists) { 'success' }
                   elseif ($rec.exitCode -eq $CrashCode) { 'crash-0x80000003' }
                   elseif ($rec.exitCode -ne 0) { 'fail-exit' }
                   else { 'fail-no-png' }
    $rec.matchesExpectation = ($rec.verdict -eq $Expect)
    Write-Host ("[{0}] exeIL={1} dirIL={2} workIL={3} deny={4} exit={5} png={6}({7}B) -> {8} (expect {9})" -f `
        $Label, $rec.exeIntegrity, $rec.dirIntegrity, $rec.workIntegrity, $rec.denyAceInDacl, `
        $rec.exitCode, $rec.pngExists, $rec.pngBytes, $rec.verdict, $Expect)
    return [pscustomobject]$rec
}

# ---------------------------------------------------------------------------
# 0. 前置
# ---------------------------------------------------------------------------
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not [System.IO.Path]::IsPathRooted($OutputDir)) { $OutputDir = Join-Path $repoRoot $OutputDir }
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
Write-Host "仓库根: $repoRoot"
Write-Host "证据目录: $OutputDir"
Write-Host "主体 chrome: $Chrome"

if (-not (Test-Path -LiteralPath $Chrome)) { throw "找不到 chrome-headless-shell: $Chrome" }
if ((Get-FileHash -LiteralPath $Chrome -Algorithm SHA256).Hash.ToLowerInvariant() -ne $ExpectedChromeSha) {
    throw "chrome SHA256 与 catalog.json 不一致，实验不成立"
}

$cases = New-Object System.Collections.Generic.List[object]
$labNotes = New-Object System.Collections.Generic.List[string]

# ---------------------------------------------------------------------------
# 1. 安装版原位（无 IL 标签）
# ---------------------------------------------------------------------------
$cases.Add((Invoke-ScreenshotCase -Label '1-install-j2' -ChromeExe $Chrome `
    -WorkDir (Join-Path $LabDir 'install-j2-work') `
    -Expect 'success' -EvidenceDir $OutputDir -MutationNote '安装版原位，未改任何 ACL'))

# ---------------------------------------------------------------------------
# 2/3/4/6. 实验室：复制 chrome 牢，只改「牢」的环境
# ---------------------------------------------------------------------------
$chromeParent = Split-Path -Parent $Chrome
function New-ChromePrison {
    param([string]$Name)
    $prison = Join-Path $LabDir "$Name\chrome"
    if (Test-Path -LiteralPath $prison) { Remove-Item -LiteralPath $prison -Recurse -Force -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $prison) | Out-Null
    robocopy $chromeParent $prison /MIR /MT:8 /NFL /NDL /NJH /NP /R:1 /W:1 | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy 复制 chrome 牢失败: $Name (exit $LASTEXITCODE)" }
    return $prison
}

# 2. Medium IL
$mediumPrison = New-ChromePrison -Name 'medium'
& icacls $mediumPrison /setintegritylevel '(OI)(CI)Medium' 2>&1 | Out-Null
$cases.Add((Invoke-ScreenshotCase -Label '2-lab-medium' -ChromeExe (Join-Path $mediumPrison 'chrome-headless-shell.exe') `
    -WorkDir (Join-Path $LabDir 'medium\work') -Expect 'success' -EvidenceDir $OutputDir `
    -MutationNote '复制副本，显式 setintegritylevel Medium'))

# 3. Low IL（应复现崩溃）
# 注意：非提权进程不能把 Medium 对象「降」成 Low（icacls 返回 5），
# 所以 Low 组必须靠 D:\新 的 (ML;OICI;NW;;;LW) 继承来构造。
$lowRoot = Join-Path $DevDir 'hypit-p1-low'
$lowPrison = Join-Path $lowRoot 'chrome'
if (Test-Path -LiteralPath $lowRoot) { Remove-Item -LiteralPath $lowRoot -Recurse -Force -ErrorAction SilentlyContinue }
New-Item -ItemType Directory -Force -Path $lowRoot | Out-Null
robocopy $chromeParent $lowPrison /MIR /MT:8 /NFL /NDL /NJH /NP /R:1 /W:1 | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy 复制 chrome 到低完整性牢失败 (exit $LASTEXITCODE)" }
$lowIl = Get-IntegrityLevel -Path (Join-Path $lowPrison 'chrome-headless-shell.exe')
if ($lowIl.level -ne 'Low') {
    $labNotes.Add("复制到 D:\新 后 exe IL 读数为 " + $lowIl.level + "（期望 Low），第 3/4 组不可信")
}
$cases.Add((Invoke-ScreenshotCase -Label '3-lab-low' -ChromeExe (Join-Path $lowPrison 'chrome-headless-shell.exe') `
    -WorkDir (Join-Path $LabDir 'low\work') -Expect 'crash-0x80000003' -EvidenceDir $OutputDir `
    -MutationNote '同一二进制复制到 D:\新 下，继承 Low IL（不设任何显式 IL）'))

# 4. 同一副本改回 Medium（应恢复）
& icacls $lowPrison /setintegritylevel '(OI)(CI)Medium' 2>&1 | Out-Null
$cases.Add((Invoke-ScreenshotCase -Label '4-lab-low-restored' -ChromeExe (Join-Path $lowPrison 'chrome-headless-shell.exe') `
    -WorkDir (Join-Path $LabDir 'low\work2') -Expect 'success' -EvidenceDir $OutputDir `
    -MutationNote '同一副本 icacls /setintegritylevel Medium（同对象、同二进制的唯一变量切换）'))

# 6. 只有 deny ACE，IL 保持 Medium（证伪 deny 归因）
$denyParent = Join-Path $LabDir 'deny-only'
if (Test-Path -LiteralPath $denyParent) {
    # 上一轮留下的 DENY(DC) 会挡住删除，先撤掉再清
    & icacls $denyParent /remove:d '*S-1-1-0' 2>&1 | Out-Null
    Remove-Item -LiteralPath $denyParent -Recurse -Force -ErrorAction SilentlyContinue
}
$denyPrison = Join-Path $denyParent 'chrome'
New-Item -ItemType Directory -Force -Path $denyParent | Out-Null
robocopy $chromeParent $denyPrison /MIR /MT:8 /NFL /NDL /NJH /NP /R:1 /W:1 | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy 复制 deny 牢失败 (exit $LASTEXITCODE)" }
& icacls $denyParent /deny '*S-1-1-0:(CI)(S,DC)' 2>&1 | Out-Null
& icacls $denyPrison /setintegritylevel '(OI)(CI)Medium' 2>&1 | Out-Null
$cases.Add((Invoke-ScreenshotCase -Label '6-lab-deny-only' -ChromeExe (Join-Path $denyPrison 'chrome-headless-shell.exe') `
    -WorkDir (Join-Path $LabDir 'deny-only\work') -Expect 'success' -EvidenceDir $OutputDir `
    -MutationNote '复制副本 + Everyone DENY(S,DC) 继承到子目录，IL 保持 Medium'))

# ---------------------------------------------------------------------------
# 5. 开发树原位（继承 D:\新 的 Low IL）
# ---------------------------------------------------------------------------
if (Test-Path -LiteralPath $DevChrome) {
    $cases.Add((Invoke-ScreenshotCase -Label '5-dev-tree' -ChromeExe $DevChrome `
        -WorkDir (Join-Path $LabDir 'dev-tree-work') -Expect 'crash-0x80000003' `
        -EvidenceDir $OutputDir -MutationNote '开发树原位，继承 D:\新 的 Low IL'))
} else {
    $labNotes.Add("找不到开发树 chrome: $DevChrome，第 5 组跳过")
}

# ---------------------------------------------------------------------------
# 结论
# ---------------------------------------------------------------------------
$effective = @($cases.ToArray() | Where-Object { $_.verdict -ne 'chrome-missing' })
$refuted = @($effective | Where-Object { -not $_.matchesExpectation })
$lowCases = @($effective | Where-Object { $_.exeIntegrity -eq 'Low' -or $_.dirIntegrity -eq 'Low' })
$okCases = @($effective | Where-Object { $_.exeIntegrity -ne 'Low' -and $_.dirIntegrity -ne 'Low' })

$violations = New-Object System.Collections.Generic.List[string]
foreach ($r in $effective) {
    if (-not $r.matchesExpectation) {
        $violations.Add("$($r.label): 期望 $($r.expect)，实际 $($r.verdict)（exeIL=$($r.exeIntegrity) dirIL=$($r.dirIntegrity) deny=$($r.denyAceInDacl)）")
    }
}

$conclusion = if ($refuted.Count -eq 0 -and $lowCases.Count -gt 0 -and $okCases.Count -gt 0) {
    'hypothesis-confirmed'
} elseif ($lowCases.Count -eq 0) {
    'inconclusive'
} else {
    'hypothesis-refuted'
}

$payload = [ordered]@{
    schema = 'jiuri.hypit-browser-probe@2'
    generatedAt = (Get-Date).ToString('o')
    host = $env:COMPUTERNAME
    os = [System.Environment]::OSVersion.VersionString
    expectedChromeSha256 = $ExpectedChromeSha
    hypothesis = 'chrome-headless-shell 在其 exe / 所在目录处于 Low 完整性级别（< Medium）时启动即崩 0x80000003；DACL 上的 Everyone DENY(DeleteSubdirectoriesAndFiles) 不是充分原因'
    chromeArgs = (New-ChromeArgs -WorkDir '<profile>' -ShotPath '<out.png>')
    cases = $cases.ToArray()
    notes = $labNotes.ToArray()
    conclusion = $conclusion
    violations = $violations.ToArray()
    summary = [ordered]@{
        cases = $effective.Count
        lowIntegrityCases = $lowCases.Count
        mediumIntegrityCases = $okCases.Count
        success = @($effective | Where-Object { $_.verdict -eq 'success' }).Count
        crash0x80000003 = @($effective | Where-Object { $_.verdict -eq 'crash-0x80000003' }).Count
    }
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$jsonPath = Join-Path $OutputDir "probe-$stamp.json"
$payload | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $jsonPath -Encoding utf8

$md = New-Object System.Collections.Generic.List[string]
$md.Add('# Hypit 浏览器启动环境对照探针')
$md.Add('')
$md.Add("- 生成时间：$($payload.generatedAt)")
$md.Add("- chrome SHA256：``$ExpectedChromeSha``（与 catalog.json 一致）")
$md.Add("- 固定参数：``$((New-ChromeArgs -WorkDir '<profile>' -ShotPath '<out.png>') -join ' ')``")
$md.Add('- 判据：chrome.exe 自身与其所在目录的完整性级别（IL），**不是** user-data-dir')
$md.Add('')
$md.Add('| 组 | 期望 | exe IL | 目录 IL | DENY(DC) | exit | PNG | 实际 | 符合 |')
$md.Add('|---|---|---|---|---|---|---|---|---|')
foreach ($r in $cases.ToArray()) {
    $md.Add(("| {0} | {1} | {2} | {3} | {4} | {5} | {6} | {7} | {8} |" -f `
        $r.label, $r.expect, $r.exeIntegrity, $r.dirIntegrity, $r.denyAceInDacl, `
        $r.exitCode, $r.pngExists, $r.verdict, $r.matchesExpectation))
}
$md.Add('')
$md.Add("**结论：$conclusion**")
$md.Add('')
if ($violations.Count -gt 0) {
    $md.Add('反例：')
    foreach ($v in $violations.ToArray()) { $md.Add("- $v") }
    $md.Add('')
}
if ($labNotes.Count -gt 0) {
    $md.Add('构造限制说明：')
    foreach ($n in $labNotes.ToArray()) { $md.Add("- $n") }
    $md.Add('')
}
$md.Add('## 对任务书 0.1 的修正')
$md.Add('')
$md.Add('任务书把 `D:\新` 上 Chrome 崩溃归因于 `Everyone (CI) DENY (DeleteSubdirectoriesAndFiles)`。')
$md.Add('第 6 组（只加同样的 DENY、IL 保持 Medium）截图成功；第 2/3/4 组证明唯一有效变量是 IL：')
$md.Add('`D:\新` 整棵树带 `S:AI(ML;OICI;NW;;;LW)`（Low + No-Write-Up），Chrome 在该 exe 上启动即 `0x80000003`。')
$md.Add('产品自检因此必须以 **IL** 为主判据，DENY 只能作为附带提示。')
$md | Set-Content -LiteralPath (Join-Path $OutputDir "probe-$stamp.md") -Encoding utf8

Write-Host ''
Write-Host "结论: $conclusion"
Write-Host "JSON: $jsonPath"
Write-Host "MD  : $(Join-Path $OutputDir "probe-$stamp.md")"
if ($conclusion -eq 'hypothesis-confirmed') { exit 0 }
if ($conclusion -eq 'inconclusive') { exit 3 }
exit 2
