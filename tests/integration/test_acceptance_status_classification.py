# -*- coding: utf-8 -*-
"""验收结果分类的脚本回归（R2-02 / S1，对照独立验收 A2）。

这一组用例只证明**验收设施本身**的分类正确性，不证明产品业务通过：
* 子进程启动失败或未知非零退出必须判 FAIL，不得自动写成 ENV_CONFLICT；
* 当前接口不能绑定被测目标，环境冲突证据一律保守判 FAIL；
* 结果文件缺失/无效一律 FAIL；
* 聚合退出码与子进程退出码分开保存；
* 装卸脚本不得「目标存在就递归删除」。

纪律：
* 每条用例都在 tmp_path 里跑，不碰仓库里的真实候选/安装目录；
* PowerShell 以 `-ExecutionPolicy Bypass -NoProfile` 调用（与生产入口一致）；
* 断言看结构化结果 JSON，不靠日志文本猜。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
MODULE = SCRIPTS / "lib" / "acceptance-status.psm1"
CANDIDATE_SCRIPT = SCRIPTS / "verify_electron_candidate.ps1"
INSTALLER_SCRIPT = SCRIPTS / "verify_installer.ps1"

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="这些脚本只在 Windows 上运行")


def _powershell() -> str:
    for name in ("powershell.exe", "powershell"):
        found = shutil_which(name)
        if found:
            return found
    pytest.skip("本机没有 powershell.exe")


def shutil_which(name: str) -> str:
    from shutil import which
    return which(name) or ""


def _run(args: list[str], cwd: Path | None = None, timeout: int = 300,
         exe: str | None = None) -> subprocess.CompletedProcess:
    """跑一条 PowerShell 命令，返回完整进程结果（退出码单独保留）。"""
    full = [exe or _powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass"] + args
    return subprocess.run(full, capture_output=True, text=True, errors="replace",
                          timeout=timeout, cwd=str(cwd or ROOT))


def _classify(cases: list[dict], tmp_path: Path, exe: str | None = None) -> list[dict]:
    """在 PowerShell 里对给定用例逐条调用 Resolve-ChildStatus，回读 JSON。"""
    payload = tmp_path / "cases.json"
    payload.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "verdicts.json"
    driver = tmp_path / "driver.ps1"
    driver.write_text(textwrap.dedent(f"""
        $ErrorActionPreference = 'Stop'
        Import-Module '{MODULE}' -Force
        $cases = Get-Content -LiteralPath '{payload}' -Raw -Encoding UTF8 | ConvertFrom-Json
        $result = @()
        foreach ($c in $cases) {{
            $r = Resolve-ChildStatus -ExitCode ([int]$c.exitCode) -ResultPath ([string]$c.resultPath) `
                -ErrorText ([string]$c.errorText) -RequiresResultFile ([bool]$c.requiresResultFile) `
                -EnvEvidencePath ([string]$c.envEvidencePath)
            $result += [ordered]@{{
                name = $c.name; status = $r.Status; errorCode = $r.ErrorCode
                detail = $r.Detail; envSignature = $r.EnvSignature
            }}
        }}
        $json = ConvertTo-Json -InputObject $result -Depth 6
        [System.IO.File]::WriteAllText('{out}', $json, (New-Object System.Text.UTF8Encoding($false)))
        """).strip(), encoding="utf-8-sig")

    completed = _run(["-File", str(driver)], exe=exe)
    assert completed.returncode == 0, (completed.stdout + completed.stderr)[-3000:]
    data = json.loads(out.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else [data]


# ---------------------------------------------------------------- 分类单元回归


def test_unknown_launch_failure_is_fail_not_env_conflict(tmp_path):
    """核心回归：normal 启动失败但无环境证据 → FAIL（A2 的直接修复点）。"""
    verdicts = _classify([
        {"name": "launch-unknown", "exitCode": 2, "resultPath": "",
         "errorText": "Process failed to launch!", "requiresResultFile": False,
         "envEvidencePath": ""},
    ], tmp_path)
    v = verdicts[0]
    assert v["status"] == "FAIL", v
    assert v["errorCode"] == "E_ENV_UNPROVEN", v
    assert v["envSignature"] == "E_ENV_CHROMIUM_SANDBOX", v


def test_env_conflict_requires_target_bound_evidence(tmp_path):
    """仅有未绑定目标身份的证据文件不能证明环境冲突。"""
    probe = tmp_path / "normal-launch-diagnostics.json"
    probe.write_text('{"supportsEnvConflict": true}', encoding="utf-8")
    verdicts = _classify([
        {"name": "with-evidence", "exitCode": 2, "resultPath": "",
         "errorText": "Process failed to launch!", "requiresResultFile": False,
         "envEvidencePath": str(probe)},
        {"name": "no-evidence-file", "exitCode": 2, "resultPath": "",
         "errorText": "Process failed to launch!", "requiresResultFile": False,
         "envEvidencePath": str(tmp_path / "absent.json")},
    ], tmp_path)
    by_name = {v["name"]: v for v in verdicts}
    assert by_name["with-evidence"]["status"] == "FAIL"
    assert by_name["with-evidence"]["errorCode"] == "E_ENV_UNPROVEN"
    assert by_name["no-evidence-file"]["status"] == "FAIL"
    assert by_name["no-evidence-file"]["errorCode"] == "E_ENV_UNPROVEN"


def test_exit_two_with_unrecognized_signature_is_fail(tmp_path):
    """退出码 2 但签名对不上：不能因为「子进程自称环境」就放过。"""
    probe = tmp_path / "probe.json"
    probe.write_text("{}", encoding="utf-8")
    verdicts = _classify([
        {"name": "segfault", "exitCode": 2, "resultPath": "",
         "errorText": "renderer crashed: SIGSEGV in compositor", "requiresResultFile": False,
         "envEvidencePath": str(probe)},
    ], tmp_path)
    assert verdicts[0]["status"] == "FAIL", verdicts[0]
    assert verdicts[0]["errorCode"] == "E_ENV_UNRECOGNIZED", verdicts[0]


def test_missing_and_invalid_result_files_are_fail(tmp_path):
    """结果文件缺失/无效：FAIL，不能当成「没证据所以不失败」。"""
    bad = tmp_path / "broken.json"
    bad.write_text("{not json", encoding="utf-8")
    verdicts = _classify([
        {"name": "missing", "exitCode": 0, "resultPath": str(tmp_path / "nope.json"),
         "errorText": "", "requiresResultFile": True, "envEvidencePath": ""},
        {"name": "invalid", "exitCode": 0, "resultPath": str(bad),
         "errorText": "", "requiresResultFile": True, "envEvidencePath": ""},
    ], tmp_path)
    by_name = {v["name"]: v for v in verdicts}
    assert by_name["missing"]["status"] == "FAIL"
    assert by_name["missing"]["errorCode"] == "E_RESULT_MISSING"
    assert by_name["invalid"]["status"] == "FAIL"
    assert by_name["invalid"]["errorCode"] == "E_RESULT_INVALID"


@pytest.mark.parametrize("payload", [{}, {"passed": 0, "failed": 0},
                                      {"passed": "12", "failed": 0},
                                      {"passed": 12, "failed": -1}])
def test_success_requires_valid_nonempty_result_counts(tmp_path, payload):
    result = tmp_path / "result.json"
    result.write_text(json.dumps(payload), encoding="utf-8")
    verdict = _classify([{"name": "bad-counts", "exitCode": 0,
                         "resultPath": str(result), "errorText": "",
                         "requiresResultFile": True, "envEvidencePath": ""}], tmp_path)[0]
    assert verdict["status"] == "FAIL"
    assert verdict["errorCode"] == "E_RESULT_INVALID"


def test_valid_counts_pass_under_pwsh_int64(tmp_path):
    """PowerShell 7 把 JSON 整数解析成 Int64：14/14 的合法表不能被判无效。

    这条只在 pwsh 7 下才有区分度；PowerShell 5.1 解析成 Int32，之前全靠它跑绿，
    所以 r48 候选包在 pwsh 7 里被误判 E_RESULT_INVALID。
    """
    exe = shutil_which("pwsh")
    if not exe:
        pytest.skip("本机没有 pwsh")
    good = tmp_path / "r48-table.json"
    good.write_text(json.dumps({"passed": 14, "failed": 0}), encoding="utf-8")
    verdict = _classify([{"name": "r48", "exitCode": 0, "resultPath": str(good),
                         "errorText": "", "requiresResultFile": True,
                         "envEvidencePath": ""}], tmp_path, exe=exe)[0]
    assert verdict["status"] == "PASS", verdict


def test_valid_counts_still_rejected_when_wrong_types(tmp_path):
    """放宽整数类型不等于放宽语义：字符串计数在 pwsh 7 下仍须判无效。"""
    exe = shutil_which("pwsh")
    if not exe:
        pytest.skip("本机没有 pwsh")
    bad = tmp_path / "string-counts.json"
    bad.write_text(json.dumps({"passed": "14", "failed": 0}), encoding="utf-8")
    verdict = _classify([{"name": "string-counts", "exitCode": 0, "resultPath": str(bad),
                         "errorText": "", "requiresResultFile": True,
                         "envEvidencePath": ""}], tmp_path, exe=exe)[0]
    assert verdict["status"] == "FAIL"
    assert verdict["errorCode"] == "E_RESULT_INVALID"


def test_unknown_exit_code_defaults_to_fail_and_blocked_is_separate(tmp_path):
    """未知退出码 → FAIL；退出码 3 → BLOCKED（工具/依赖受阻，不是产品结论）。"""
    verdicts = _classify([
        {"name": "exit9", "exitCode": 9, "resultPath": "",
         "errorText": "bad option: --smoke", "requiresResultFile": False, "envEvidencePath": ""},
        {"name": "blocked", "exitCode": 3, "resultPath": "",
         "errorText": "playwright module missing", "requiresResultFile": False, "envEvidencePath": ""},
        {"name": "pass", "exitCode": 0, "resultPath": "",
         "errorText": "", "requiresResultFile": False, "envEvidencePath": ""},
    ], tmp_path)
    by_name = {v["name"]: v for v in verdicts}
    assert by_name["exit9"]["status"] == "FAIL"
    assert by_name["exit9"]["errorCode"] == "E_UNKNOWN_EXIT"
    assert by_name["blocked"]["status"] == "BLOCKED"
    assert by_name["pass"]["status"] == "PASS"


def test_compat_pass_does_not_cover_normal_fail(tmp_path):
    """compat 成功 + normal 失败：父门禁必须不通过，且两者分开记录。"""
    good = tmp_path / "compat.json"
    good.write_text(json.dumps({"passed": 9, "failed": 0}), encoding="utf-8")
    bad = tmp_path / "normal.json"
    bad.write_text(json.dumps({"passed": 0, "failed": 1, "error": "boom"}), encoding="utf-8")

    verdicts = _classify([
        {"name": "compat", "exitCode": 0, "resultPath": str(good),
         "errorText": "", "requiresResultFile": True, "envEvidencePath": ""},
        {"name": "normal", "exitCode": 1, "resultPath": str(bad),
         "errorText": "boom", "requiresResultFile": True, "envEvidencePath": ""},
    ], tmp_path)
    by_name = {v["name"]: v for v in verdicts}
    assert by_name["compat"]["status"] == "PASS"
    assert by_name["normal"]["status"] == "FAIL"
    assert by_name["normal"]["errorCode"] == "E_ASSERTION_FAILED"


# ---------------------------------------------------------------- 脚本级回归


def _read_result(path: Path) -> dict:
    assert path.is_file(), f"缺少结果文件 {path}"
    return json.loads(path.read_text(encoding="utf-8"))


def _check_by_id(result: dict, check_id: str) -> dict:
    for item in result["checks"]:
        if item["id"] == check_id:
            return item
    raise AssertionError(f"结果里没有 check id={check_id}：{result['checks']}")


def test_candidate_script_missing_candidate_is_fail(tmp_path):
    """候选目录缺失：结构检查 FAIL，结果文件必须落盘且带 error_code。"""
    evidence = tmp_path / "evidence"
    empty_candidate = tmp_path / "empty-candidate"
    empty_candidate.mkdir()

    completed = _run(["-File", str(CANDIDATE_SCRIPT),
                      "-RunId", "regression-candidate",
                      "-EvidenceRoot", str(evidence),
                      "-CandidateRoot", str(empty_candidate),
                      "-SkipGui"])
    result = _read_result(evidence / "regression-candidate" / "candidate-verify-result.json")

    check = _check_by_id(result, "candidate-dir")
    assert check["status"] == "FAIL"
    assert check["errorCode"] == "E_MISSING"
    assert result["gate"] == "FAIL"
    assert completed.returncode == 1, completed.stdout[-2000:]
    # 聚合退出码与子进程退出码分开：本用例没起子进程，字典应为空
    assert result["subprocessExitCodes"] == {}


def test_candidate_script_reports_not_run_for_skipped_gui(tmp_path):
    """-SkipGui：GUI 记 NOT_RUN 且不阻断门禁（可选项），结构检查照常跑。"""
    evidence = tmp_path / "evidence"
    empty_candidate = tmp_path / "empty-candidate"
    empty_candidate.mkdir()
    completed = _run(["-File", str(CANDIDATE_SCRIPT),
                      "-RunId", "regression-notrun",
                      "-EvidenceRoot", str(evidence),
                      "-CandidateRoot", str(empty_candidate),
                      "-SkipGui"])
    assert completed.returncode == 1
    result = _read_result(evidence / "regression-notrun" / "candidate-verify-result.json")
    gui = _check_by_id(result, "gui")
    assert gui["status"] == "NOT_RUN"
    assert gui["required"] is False
    # NOT_RUN 不计入阻塞：阻塞项里不应出现 gui
    blocking_ids = [b["id"] for b in result["blocking"]]
    assert "gui" not in blocking_ids


def test_installer_script_missing_artifact_is_blocked_not_fail(tmp_path):
    """安装器产物缺失属「依赖缺失」→ BLOCKED（不是 FAIL，也不是 ENV_CONFLICT）。"""
    evidence = tmp_path / "evidence"
    empty_candidate = tmp_path / "cand"
    empty_candidate.mkdir()
    completed = _run(["-File", str(INSTALLER_SCRIPT),
                      "-RunId", "regression-blocked",
                      "-EvidenceRoot", str(evidence),
                      "-CandidateRoot", str(empty_candidate)])
    result = _read_result(evidence / "regression-blocked" / "installer-verify-result.json")
    check = _check_by_id(result, "setup-exists")
    assert check["status"] == "BLOCKED"
    assert check["errorCode"] == "E_SETUP_NOT_FOUND"
    assert result["gate"] == "BLOCKED"
    assert completed.returncode == 2, completed.stdout[-2000:]


def test_installer_script_never_recursively_deletes_existing_target(tmp_path):
    """旧行为回归：目标已存在时不得递归删除，必须 BLOCKED 并原样保留内容。"""
    evidence = tmp_path / "evidence"
    target = tmp_path / "occupied-target"
    target.mkdir()
    keep = target / "user-data-must-survive.txt"
    keep.write_text("不要删我", encoding="utf-8")

    # 造一个「体积像安装器」的假 setup：只为走到目标占用判定，不真装
    fake_setup = tmp_path / "fake_setup_electron.exe"
    with open(fake_setup, "wb") as fh:
        fh.write(b"MZ" + b"\0" * 1024)
        fh.seek(120 * 1024 * 1024 - 1)
        fh.write(b"\0")

    completed = _run(["-File", str(INSTALLER_SCRIPT),
                      "-RunId", "regression-target",
                      "-EvidenceRoot", str(evidence),
                      "-SetupPath", str(fake_setup),
                      "-InstallDir", str(target),
                      "-SkipGui"], timeout=600)

    result_path = evidence / "regression-target" / "installer-verify-result.json"
    result = _read_result(result_path)
    check = _check_by_id(result, "install-target-free")
    assert check["status"] == "BLOCKED"
    assert check["errorCode"] == "E_TARGET_EXISTS"
    # 关键安全性质：预存在的用户内容必须原样还在
    assert keep.is_file(), "目标目录里的既有文件被删了"
    assert keep.read_text(encoding="utf-8") == "不要删我"
    assert completed.returncode != 0


def test_evidence_root_owned_by_other_run_is_refused(tmp_path):
    """证据根独占：别的 RunId 已经写过，必须拒绝写入而不是覆盖。"""
    evidence = tmp_path / "evidence"
    owned = evidence / "same-runid"
    owned.mkdir(parents=True)
    (owned / "RUNID.txt").write_text("an-earlier-runid", encoding="utf-8")
    (owned / "old-result.json").write_text("{}", encoding="utf-8")

    empty_candidate = tmp_path / "cand"
    empty_candidate.mkdir()
    completed = _run(["-File", str(CANDIDATE_SCRIPT),
                      "-RunId", "same-runid",
                      "-EvidenceRoot", str(evidence),
                      "-CandidateRoot", str(empty_candidate),
                      "-SkipGui"])
    combined = completed.stdout + completed.stderr
    assert "E_EVIDENCE_OWNED" in combined, combined[-2000:]
    # 旧记录未被覆盖
    assert (owned / "RUNID.txt").read_text(encoding="utf-8") == "an-earlier-runid"


def test_installer_identity_and_uninstall_guards_are_present():
    """静态回归：不运行真实安装器；行为仍需隔离环境复验。"""
    script = INSTALLER_SCRIPT.read_text(encoding="utf-8-sig")
    assert "installer-copy-identity.json" in script
    assert "sourceBefore = $before.Hash" in script
    assert "sourceAfter = $after.Hash" in script
    assert "if (-not $copyReady)" in script
    assert "startup-file-identity.json" in script
    assert "not full payload" in script
    assert "if ($null -eq $proc.ExitCode -or $proc.ExitCode -ne 0)" in script
    assert "E_UNINSTALL_RESIDUE: legacy" in script
    # 残留枚举已改为手动栈遍历（避开 legacy 二进制树）：守卫语义不变，
    # 断言对齐当前实现——逐目录枚举、归属标记与 legacy 根单独排除。
    assert "Get-ChildItem -LiteralPath $currentDirectory -Force -ErrorAction Stop" in script
    assert "$entry.FullName -eq $markerPath -or $entry.FullName -eq $legacyRoot" in script


def test_ps1_scripts_and_module_all_have_utf8_bom():
    """PowerShell 5.1 按 ANSI 解析无 BOM 的 UTF-8 中文，会直接语法错（GATE-04 的教训）。"""
    files = [MODULE, CANDIDATE_SCRIPT, INSTALLER_SCRIPT,
             SCRIPTS / "capture_repair2_baseline.ps1"]
    problems = []
    for path in files:
        if not path.is_file():
            problems.append(f"{path.name}: 不存在")
            continue
        raw = path.read_bytes()
        if not raw.startswith(b"\xef\xbb\xbf"):
            problems.append(f"{path.name}: 缺 UTF-8 BOM")
    assert not problems, problems


def test_ps1_scripts_parse_cleanly():
    """解析自检：改了脚本先保证 PowerShell 读得懂。"""
    files = [MODULE, CANDIDATE_SCRIPT, INSTALLER_SCRIPT,
             SCRIPTS / "capture_repair2_baseline.ps1"]
    for path in files:
        quoted = str(path).replace("'", "''")
        command = (
            "$err=$null; "
            f"$null=[System.Management.Automation.PSParser]::Tokenize("
            f"[System.IO.File]::ReadAllText('{quoted}'),[ref]$err); "
            "if($err -and $err.Count -gt 0){ $err | ForEach-Object { $_.Message }; exit 1 } exit 0"
        )
        completed = _run(["-Command", command])
        assert completed.returncode == 0, f"{path.name} 解析失败：{completed.stdout[-1500:]}"
