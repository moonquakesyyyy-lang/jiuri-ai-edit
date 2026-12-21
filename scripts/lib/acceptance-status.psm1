# -*- coding: utf-8 -*-
<#
验收结果分类与聚合（R2-02 / S1）。

单一职责：把「子进程怎么退出的」翻译成结构化状态，并按门禁规则聚合。
不负责跑进程、不负责执行业务断言。

状态集（互斥）：
  PASS          断言通过
  FAIL          产品/断言失败，或退出码未知但无可证环境前置条件
  BLOCKED       依赖缺失/工具受阻，本机无法执行该检查（不是产品结论）
  ENV_CONFLICT  已匹配的环境前置条件故障，且**带证据**
  NOT_RUN       本轮未执行（含显式跳过）

关键规则（对应独立验收 A2）：
  1. 子进程启动失败或未知非零退出，默认 FAIL，不得自动归为 ENV_CONFLICT。
  2. 只有「匹配已知环境签名」且「提供了环境证据」才允许 ENV_CONFLICT。
  3. 结果文件缺失或无效一律 FAIL，不能当成「没证据所以不算失败」。
  4. 聚合退出码与子进程退出码分开保存，互不覆盖。
#>

Set-StrictMode -Version 2.0

$script:StatusOrder = @('FAIL', 'BLOCKED', 'ENV_CONFLICT', 'NOT_RUN', 'PASS')

#: 聚合状态 → 脚本退出码。顺序即优先级（先命中先返回）。
$script:ExitCodes = @{
    PASS         = 0
    FAIL         = 1
    BLOCKED      = 2
    ENV_CONFLICT = 3
    NOT_RUN      = 4
}

#: 已知环境签名：必须同时提供证据才允许判 ENV_CONFLICT。
$script:KnownEnvSignatures = @(
    @{ code = 'E_ENV_CHROMIUM_SANDBOX'; pattern = '(?i)(process failed to launch|failed to launch|chrome.?sandbox|--no-sandbox)' },
    @{ code = 'E_ENV_CRASHPAD'; pattern = '(?i)crashpad' },
    @{ code = 'E_ENV_GPU_PROCESS'; pattern = '(?i)(gpu process|gpu_init|gpu initialization)' },
    @{ code = 'E_ENV_DISPLAY'; pattern = '(?i)(no display|cannot open display|session 0|interactive desktop)' }
)

function New-AcceptanceResult {
    <#
    .SYNOPSIS
      建立一份验收结果容器。
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Script,
        [Parameter(Mandatory = $true)][string]$RunId,
        [string]$Target = ''
    )
    return [ordered]@{
        script             = $Script
        runId              = $RunId
        target             = $Target
        startedAt          = (Get-Date).ToString('o')
        finishedAt         = $null
        checks             = @()
        subprocessExitCodes = [ordered]@{}
        summary            = [ordered]@{}
        gate               = $null
        scriptExitCode     = $null
        blocking           = @()
    }
}

function Add-AcceptanceCheck {
    <#
    .SYNOPSIS
      追加一条检查记录。
    #>
    param(
        [Parameter(Mandatory = $true)]$Result,
        [Parameter(Mandatory = $true)][string]$Id,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Phase,
        [Parameter(Mandatory = $true)][ValidateSet('PASS', 'FAIL', 'BLOCKED', 'ENV_CONFLICT', 'NOT_RUN')][string]$Status,
        [string]$Detail = '',
        [string]$ErrorCode = '',
        [object]$ProcessExitCode = $null,
        [string[]]$EvidenceRefs = @(),
        [bool]$Required = $true
    )
    $check = [ordered]@{
        id               = $Id
        name             = $Name
        phase            = $Phase
        status           = $Status
        required         = $Required
        detail           = $Detail
        errorCode        = $ErrorCode
        processExitCode  = $ProcessExitCode
        evidenceRefs     = @($EvidenceRefs)
    }
    $Result.checks = @($Result.checks) + $check
    return $check
}

function Resolve-LaunchErrorSignature {
    <#
    .SYNOPSIS
      判断错误文本是否命中已知环境签名；返回 code 或空串。
    #>
    param([string]$Text)
    if ([string]::IsNullOrWhiteSpace($Text)) { return '' }
    foreach ($sig in $script:KnownEnvSignatures) {
        if ($Text -match $sig.pattern) { return $sig.code }
    }
    return ''
}

function Resolve-ChildStatus {
    <#
    .SYNOPSIS
      把一个子进程的退出码 + 结果文件翻译成结构化状态。

    .PARAMETER RequiresResultFile
      该项必须产出结果文件。为真时，缺失/无效一律 FAIL。
    .PARAMETER EnvEvidencePath
      环境证据文件（如沙箱对照探针）。当前接口没有可信的被测目标身份，
      因此不能将任何文件绑定到本次子进程；一律保守判 FAIL。
    .OUTPUTS
      hashtable：Status / ErrorCode / Detail / ResultFailed / EnvSignature
    #>
    param(
        [Parameter(Mandatory = $true)][int]$ExitCode,
        [string]$ResultPath = '',
        [string]$ErrorText = '',
        [bool]$RequiresResultFile = $false,
        [string]$EnvEvidencePath = ''
    )

    $out = @{
        Status       = 'FAIL'
        ErrorCode    = ''
        Detail       = ''
        ResultFailed = $null
        EnvSignature = ''
    }

    # ---- 结果文件（缺失/无效都是失败，不是「没证据」）
    $result = $null
    if ($ResultPath) {
        if (-not (Test-Path -LiteralPath $ResultPath)) {
            if ($RequiresResultFile -or $ExitCode -eq 0) {
                $out.Status = 'FAIL'
                $out.ErrorCode = 'E_RESULT_MISSING'
                $out.Detail = "结果文件缺失：$ResultPath（退出码 $ExitCode）"
                return $out
            }
        } else {
            try {
                $result = Get-Content -LiteralPath $ResultPath -Raw -Encoding UTF8 | ConvertFrom-Json
            } catch {
                $out.Status = 'FAIL'
                $out.ErrorCode = 'E_RESULT_INVALID'
                $out.Detail = "结果文件不是合法 JSON：$ResultPath"
                return $out
            }
        }
    } elseif ($RequiresResultFile) {
        $out.Status = 'FAIL'
        $out.ErrorCode = 'E_RESULT_PATH_UNSET'
        $out.Detail = '该检查要求结果文件但未提供路径'
        return $out
    }

    # GUI 结果必须包含非负整数计数且至少实际执行一项；空 JSON、字符串或零项
    # 不能仅凭进程退出 0 冒充成功。
    if ($RequiresResultFile -and $ExitCode -eq 0) {
        $passedProp = if ($null -ne $result) { $result.PSObject.Properties['passed'] } else { $null }
        $failedProp = if ($null -ne $result) { $result.PSObject.Properties['failed'] } else { $null }
        # StrictMode 下缺属性直接抛错，必须先判属性存在再读值。
        $countsValid = $false
        if ($null -ne $passedProp -and $null -ne $failedProp) {
            # PowerShell 7 把 JSON 整数解析成 Int64，5.1 是 Int32；只认 Int32 会把
            # 合法的 14/14 表全判死，所以两种整数类型都收。
            $passedIsInt = ($result.passed -is [int]) -or ($result.passed -is [long])
            $failedIsInt = ($result.failed -is [int]) -or ($result.failed -is [long])
            $countsValid = $passedIsInt -and $failedIsInt -and
                $result.passed -ge 0 -and $result.failed -ge 0 -and
                ($result.passed + $result.failed) -gt 0
        }
        if (-not $countsValid) {
            $out.ErrorCode = 'E_RESULT_INVALID'
            $out.Detail = 'GUI 结果缺少有效的 passed/failed 计数或没有实际执行检查'
            return $out
        }
    }
    if ($null -ne $result -and $null -ne $result.PSObject.Properties['failed']) {
        try { $out.ResultFailed = [int]$result.failed } catch {
            $out.ErrorCode = 'E_RESULT_INVALID'
            $out.Detail = '结果 failed 计数无效'
            return $out
        }
    }

    # StrictMode 下访问不存在的属性会抛错，必须先判属性是否存在
    $resultError = ''
    if ($null -ne $result -and $null -ne $result.PSObject.Properties['error']) {
        $resultError = [string]$result.error
    }

    $signature = Resolve-LaunchErrorSignature ($ErrorText + ' ' + $out.Detail)
    if (-not $signature -and $resultError) {
        $signature = Resolve-LaunchErrorSignature $resultError
    }
    $out.EnvSignature = $signature

    switch ($ExitCode) {
        0 {
            # 退出码 0 但自报有失败：表里说的失败必须当真
            if ($null -ne $out.ResultFailed -and $out.ResultFailed -gt 0) {
                $out.Status = 'FAIL'
                $out.ErrorCode = 'E_REPORTED_FAILURES'
                $out.Detail = "退出码 0 但结果自报 $($out.ResultFailed) 项失败"
            } else {
                $out.Status = 'PASS'
                $out.ErrorCode = ''
                $out.Detail = '退出码 0'
            }
            return $out
        }
        2 {
            # 子进程自称环境冲突：必须「签名命中」+「有环境证据」两件同时成立
            if (-not $signature) {
                $out.Status = 'FAIL'
                $out.ErrorCode = 'E_ENV_UNRECOGNIZED'
                $out.Detail = '退出码 2 但未匹配任何已知环境签名，按产品失败处理'
                return $out
            }
            # 证据文件是外部输入，存在、JSON 格式或自报 supportsEnvConflict
            # 都不能证明它对应当前子进程。调用方目前不提供可校验的目标身份，
            # 因此没有办法建立必要的身份绑定，必须拒绝所有环境证据。
            # 将来只有在调用方提供可信身份、验证结构化 A/B 和差异后才能放宽。
            $out.Status = 'FAIL'
            $out.ErrorCode = 'E_ENV_UNPROVEN'
            $out.Detail = "退出码 2 且命中 $signature，但当前接口无法将环境证据绑定到本次目标（$EnvEvidencePath），不能归为环境冲突"
            return $out
        }
        3 {
            $out.Status = 'BLOCKED'
            $out.ErrorCode = 'E_BLOCKED'
            $out.Detail = '子进程报告工具/依赖受阻'
            return $out
        }
        1 {
            $out.Status = 'FAIL'
            $out.ErrorCode = if ($null -ne $out.ResultFailed -and $out.ResultFailed -gt 0) {
                'E_ASSERTION_FAILED'
            } else {
                'E_CHILD_EXIT_1'
            }
            $out.Detail = '子进程断言失败或异常退出'
            return $out
        }
        default {
            $out.Status = 'FAIL'
            $out.ErrorCode = 'E_UNKNOWN_EXIT'
            $out.Detail = "未知退出码 $ExitCode：默认按产品失败处理，需人工定性"
            return $out
        }
    }
}

function Get-AcceptanceAggregate {
    <#
    .SYNOPSIS
      按门禁规则聚合：任一必需子项非 PASS 即阻止父门禁；返回 gate / scriptExitCode / 阻塞项。
    #>
    param([Parameter(Mandatory = $true)]$Result)

    $checks = @($Result.checks)
    $summary = [ordered]@{ PASS = 0; FAIL = 0; BLOCKED = 0; ENV_CONFLICT = 0; NOT_RUN = 0 }
    $blocking = @()
    foreach ($c in $checks) {
        $summary[$c.status] = [int]$summary[$c.status] + 1
        if ($c.required -and $c.status -ne 'PASS') {
            $blocking += [ordered]@{
                id       = $c.id
                name     = $c.name
                phase    = $c.phase
                status   = $c.status
                errorCode = $c.errorCode
            }
        }
    }

    $gate = 'PASS'
    foreach ($status in $script:StatusOrder) {
        if ($status -eq 'PASS') { continue }
        foreach ($c in $blocking) {
            if ($c.status -eq $status) { $gate = $status; break }
        }
        if ($gate -ne 'PASS') { break }
    }

    $Result.summary = $summary
    $Result.gate = $gate
    $Result.blocking = $blocking
    $Result.scriptExitCode = $script:ExitCodes[$gate]
    $Result.finishedAt = (Get-Date).ToString('o')
    return $Result
}

function Write-AcceptanceResult {
    <#
    .SYNOPSIS
      落盘为 JSON（不覆盖其它 RunId 的记录由调用方负责）。
    #>
    param(
        [Parameter(Mandatory = $true)]$Result,
        [Parameter(Mandatory = $true)][string]$Path
    )
    $dir = Split-Path -Parent $Path
    if ($dir -and -not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    $json = ConvertTo-Json -InputObject $Result -Depth 8
    [System.IO.File]::WriteAllText($Path, $json, (New-Object System.Text.UTF8Encoding($false)))
}

function Assert-FreshEvidenceRoot {
    <#
    .SYNOPSIS
      证据根独占：已被别的 RunId 写过就拒绝，避免 Force 覆盖旧运行记录。
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$RunId
    )
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $marker = Join-Path $Path 'RUNID.txt'
    if (Test-Path -LiteralPath $marker) {
        $owner = (Get-Content -LiteralPath $marker -Raw -Encoding UTF8).Trim()
        if ($owner -and $owner -ne $RunId) {
            throw "E_EVIDENCE_OWNED: 证据根 $Path 属于 RunId=$owner，拒绝写入 $RunId"
        }
        return
    }
    $existing = @(Get-ChildItem -LiteralPath $Path -File -ErrorAction SilentlyContinue)
    if ($existing.Count -gt 0) {
        throw "E_EVIDENCE_NOT_EMPTY: 证据根 $Path 已有 $($existing.Count) 个文件且无归属标记，拒绝写入"
    }
}

Export-ModuleMember -Function New-AcceptanceResult, Add-AcceptanceCheck, Resolve-ChildStatus,
    Get-AcceptanceAggregate, Write-AcceptanceResult, Assert-FreshEvidenceRoot,
    Resolve-LaunchErrorSignature
