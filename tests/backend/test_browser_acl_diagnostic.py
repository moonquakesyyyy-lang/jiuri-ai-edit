# -*- coding: utf-8 -*-
"""scripts/diagnose_browser_acl.py 的快测：全部 mock 或只读 ACL。

不真正改 ACL，不启动浏览器、Node 或任何 capture 子进程。覆盖：
work 必须全新且在包外、owned 标记与 B 路径限域、ACE 过滤只认精确 Everyone Deny 64、
其它 ACE 必须保留、失败也写报告、rc=0 无 PNG 不算通过、禁止 --no-sandbox。

唯一会起 PowerShell 的用例都是 ACL 语义回归：
- 纯内存 SDDL（带 Inherited 标记）跑真实生成的 apply 片段，Set-Acl 被同名函数遮蔽；
- 真实夹具目录只做 Get-Acl/read 的 dry_run，断言磁盘 SDDL 一位都没变。
两个用例都断言「无新增 ACE、恰好少一条目标 deny、S-1-4-* 与 generic rights 保留」。
"""
import ast
import importlib.util
import json
import os
import struct
import subprocess
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "diagnose_browser_acl", ROOT / "scripts" / "diagnose_browser_acl.py")
D = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(D)
REAL_PROTECT = D.protect_b

S14 = "S-1-4-629203792-799447383"
FIXTURE_B = ROOT / ".browser-acl-r4a" / "temp-protected"

# 与 acl-pre 记录一致的 11 条真实继承 ACE（AI + 每条带 ID；含 generic 位 0xE0010000/0xA0000000）。
INHERITED_SDDL = (
    "D:AI(D;CIID;DT;;;WD)(A;OICIID;0x110156;;;S-1-4-629203792-799447383)"
    "(A;OICIID;WO;;;S-1-5-21-3329127730-4245639368-4274586040-1001)"
    "(A;ID;FA;;;BA)(A;OICIIOID;GA;;;BA)(A;ID;FA;;;SY)(A;OICIIOID;GA;;;SY)"
    "(A;ID;0x1301bf;;;AU)(A;OICIIOID;SDGXGWGR;;;AU)(A;ID;0x1200a9;;;BU)"
    "(A;OICIIOID;GXGR;;;BU)")
INHERITED_RIGHTS = Counter({0x110156: 1, 0x80000: 1, 0x1F01FF: 2, 0x10000000: 2,
                            0x1301BF: 1, -536805376: 1, 0x1200A9: 1, -1610612736: 1})


def ace(sid="S-1-1-0", type="Deny", rights=64, inh="ContainerInherit", prop="None"):
    return {"sid": sid, "type": type, "rights": rights, "inherited": True,
            "inheritance": inh, "propagation": prop}


def snap(aces=(), sddl="O:SYG:SYD:AI", protected=False):
    return {"path": "x", "sddl": sddl, "protected": protected, "owner": "O", "aces": list(aces)}


def png_bytes(width=320, height=240):
    return (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
            + struct.pack(">II", width, height) + b"\x08\x06\x00\x00\x00")


def bundle(tmp_path):
    return {"root": tmp_path / "app", "node": tmp_path / "node.exe",
            "cli": tmp_path / "hypit.mjs", "chrome": tmp_path / "chrome.exe",
            "ffmpeg": tmp_path / "ffmpeg.exe", "kino_python": tmp_path / "kpython.exe"}


def rc0(**kw):
    record = {"label": "x", "argv": [], "returncode": 0, "timed_out": False,
              "stdout": "", "stderr": "", "seconds": 0.1}
    record.update(kw)
    return record


# ------------------------------------------------------------------ work / owned
def test_work_must_be_fresh_and_outside_package(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    with pytest.raises(D.V.VerifyError, match="包外"):
        D.prepare_work(app / "w", app)
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(D.V.VerifyError, match="全新"):
        D.prepare_work(existing, app)
    work = D.prepare_work(tmp_path / "fresh", app)
    owned = json.loads((work / "owned.json").read_text(encoding="utf-8"))
    assert owned["work"] == str(work) and owned["acl_change_allowed"] == D.CASE_B


def test_assert_owned_rejects_paths_outside_new_work(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    work = D.prepare_work(tmp_path / "work", app)
    b_dir = work / D.CASE_B
    b_dir.mkdir()
    assert D.assert_owned(work, b_dir) == b_dir.resolve()
    other = work / "temp-other"
    other.mkdir()
    with pytest.raises(D.DiagError, match="直接子目录"):
        D.assert_owned(work, other)
    outside = tmp_path / D.CASE_B
    outside.mkdir()
    with pytest.raises(D.DiagError, match="直接子目录"):
        D.assert_owned(work, outside)
    (b_dir / "leftover.txt").write_text("x", encoding="utf-8")
    with pytest.raises(D.DiagError, match="为空"):
        D.assert_owned(work, b_dir)


def test_assert_owned_rejects_tampered_marker(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    work = D.prepare_work(tmp_path / "work", app)
    b_dir = work / D.CASE_B
    b_dir.mkdir()
    (work / "owned.json").write_text(json.dumps({"work": str(tmp_path / "elsewhere")}),
                                     encoding="utf-8")
    with pytest.raises(D.DiagError, match="不符"):
        D.assert_owned(work, b_dir)


# ------------------------------------------------------------------ ACE 精确过滤
@pytest.mark.parametrize("rule, expected", [
    (ace(), True),
    (ace(rights=65), False),
    (ace(rights=64 | 1), False),
    (ace(type="Allow"), False),
    (ace(sid="S-1-5-32-545"), False),
    (ace(rights=2032127), False),
])
def test_target_deny_predicate_is_exact(rule, expected):
    assert D.is_target_deny(rule) is expected


def test_verify_transition_allows_only_single_exact_deny_removal():
    deny, s14, users = ace(), ace(S14, "Allow", 0x110156), ace("S-1-5-32-545", "Allow", 0x1200A9)
    assert D.verify_transition([deny, s14, users], [s14, users])[1] == D.DENY_SID
    with pytest.raises(D.DiagError, match="新增"):
        D.verify_transition([deny, s14], [s14, users])
    with pytest.raises(D.DiagError, match="移除 ACE 数"):
        D.verify_transition([deny, s14, users], [users])
    with pytest.raises(D.DiagError, match="精确"):
        D.verify_transition([deny, ace(rights=1), s14], [deny, s14])


def test_protect_b_refuses_ambiguous_deny_without_acl_write(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(D, "apply_acl_b", lambda *a, **k: calls.append(a))
    for aces, hint in (([ace(S14, "Allow", 0x110156)], "匹配数=0"), ([ace(), ace()], "匹配数=2")):
        with pytest.raises(D.DiagError, match=hint):
            D.protect_b(tmp_path / "b", snap(aces), tmp_path, 30)
    assert calls == []


def test_protect_b_applies_only_to_given_dir_and_requires_exact_diff(monkeypatch, tmp_path):
    deny, s14 = ace(), ace(S14, "Allow", 0x110156)
    after = snap([s14], protected=True)
    seen = {}

    def fake_apply(path, out_dir, timeout):
        seen["path"] = Path(path)
        return {"status": "applied", "in_memory_verified": True, "set_acl_called": True,
                "after": after}

    monkeypatch.setattr(D, "apply_acl_b", fake_apply)
    target = tmp_path / D.CASE_B
    assert D.protect_b(target, snap([deny, s14]), tmp_path, 30) is after
    assert seen["path"] == target

    monkeypatch.setattr(D, "apply_acl_b",
                        lambda *a: {"status": "applied", "in_memory_verified": True,
                                    "set_acl_called": True,
                                    "after": snap([deny, s14], protected=True)})
    with pytest.raises(D.DiagError, match="移除 ACE 数"):
        D.protect_b(target, snap([deny, s14]), tmp_path, 30)
    monkeypatch.setattr(D, "apply_acl_b", lambda *a: {"status": "refused", "reason": "boom"})
    with pytest.raises(D.DiagError, match="未应用"):
        D.protect_b(target, snap([deny, s14]), tmp_path, 30)
    monkeypatch.setattr(D, "apply_acl_b",
                        lambda *a: {"status": "applied", "after": after})   # 缺少内存差分证据
    with pytest.raises(D.DiagError, match="内存多重集差分"):
        D.protect_b(target, snap([deny, s14]), tmp_path, 30)


# ------------------------------------------------- ACL 移除语义（真实继承 ACE 回归）
def test_apply_acl_body_has_no_file_system_access_rule_rebuild():
    """必须走 RawSecurityDescriptor：FileSystemAccessRule 重建会丢 GenericRights/合并 ACE。"""
    body = D.APPLY_BODY
    code = "\n".join(line for line in body.splitlines()
                     if line.strip() and not line.strip().startswith("#"))
    assert "FileSystemAccessRule" not in code
    assert "RemoveAccessRule" not in code and "SetAccessRuleProtection" not in code
    assert "RawSecurityDescriptor" in code and "CreateFromBinaryForm" in code
    assert "-band 0x%02X" % (0xFF ^ D.INHERITED_FLAG) in code   # 只清 INHERITED 位
    assert "0x1000" in code                      # DaclProtected
    assert "SetSecurityDescriptorSddlForm" in code
    assert "sections_written = 'Access'" in code


def test_apply_acl_body_verifies_before_set_acl():
    """多重集差分、target=0、protected、owner/group 全部在 Set-Acl 之前判定。"""
    body = D.APPLY_BODY
    i_mutate = body.index("CreateFromBinaryForm")
    i_added = body.index("$__res.added_count =")
    i_removed = body.index("$__res.removed_count =")
    i_added_gate = body.index("ace_added")
    i_target_gate = body.index("target_deny_still_present")
    i_count_gate = body.index("ace_count_drift")
    i_s14_gate = body.index("special_sid_ace_drift")
    i_prot_gate = body.index("not_protected")
    i_owner_gate = body.index("owner_group_changed")
    i_dry = body.index("if (-not $__dry)")
    i_set = body.index("Set-Acl")
    assert i_mutate < i_added < i_removed < i_added_gate
    assert i_added_gate < i_target_gate < i_count_gate < i_s14_gate < i_prot_gate < i_owner_gate
    assert i_owner_gate < i_dry < i_set              # 只有全部门槛通过才可能落盘
    assert body.count("Set-Acl") == 1
    assert "Set-Acl -LiteralPath $__target -AclObject $__acl" in body
    assert "pre_match_count_" in body                # 匹配数 != 1 时提前拒绝


def ps_run(script, timeout=120):
    exe = D.resolve_powershell()
    rec = subprocess.run(
        [str(exe), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-Command", script],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return rec


def test_powershell_in_memory_removes_exact_deny64_and_keeps_allow(tmp_path):
    """纯内存（不碰任何目录）：真实 Inherited SDDL 克隆 -> 删唯一 deny64，其它 ACE 全保留。"""
    try:
        D.resolve_powershell()
    except D.DiagError:
        pytest.skip("本机没有可用的 powershell/pwsh 绝对路径")
    target = tmp_path / "not-a-real-path"
    data = D.apply_acl_b(target, tmp_path, 60, dry_run=True, sddl=INHERITED_SDDL)
    assert data["status"] == "applied", data.get("reason")
    assert data["in_memory_verified"] is True
    assert data["before_count"] == 11 and data["after_count"] == 10
    assert data["added_count"] == 0 and data["removed_count"] == 1
    assert data["target_before"] == 1 and data["target_after"] == 0
    assert data["s14_before"] == 1 and data["s14_after"] == 1
    assert data["protected"] is True
    assert data["owner_preserved"] is True and data["group_preserved"] is True
    assert data["set_acl_called"] is False
    assert data["set_acl_shadowed"] is True and data["set_acl_shadow_calls"] == 0
    after = (data.get("after") or {}).get("aces") or []
    assert len(after) == 10
    assert Counter(a["rights"] for a in after) == INHERITED_RIGHTS   # generic 0xE0000000 保留
    assert all(a["inherited"] is False for a in after)               # 全部转 explicit
    assert D.count_target_deny(after) == 0
    s14 = [a for a in after if a["sid"] == S14]
    assert len(s14) == 1 and s14[0]["rights"] == 0x110156
    assert s14[0]["inheritance"] == "ContainerInherit, ObjectInherit"
    # 把目标 deny 按原签名加回 before：多重集差分必须恰好只认这一条
    assert D.verify_transition([ace()] + after, after)[2] == 64


def test_dry_run_on_real_inherited_fixture_writes_nothing(tmp_path):
    """真实夹具只 Get-Acl 读：dry_run 必须给出 applied，且磁盘 SDDL 一位不改。"""
    if not FIXTURE_B.is_dir():
        pytest.skip("缺少真实夹具目录 %s" % FIXTURE_B)
    try:
        D.resolve_powershell()
    except D.DiagError:
        pytest.skip("本机没有可用的 powershell/pwsh 绝对路径")
    before = D.read_acls([FIXTURE_B], tmp_path, 60, "pre")[D.norm(FIXTURE_B)]
    if D.count_target_deny(before["aces"]) != 1:
        pytest.skip("本机夹具不含唯一 Everyone Deny 64（%s 条）"
                    % D.count_target_deny(before["aces"]))
    data = D.apply_acl_b(FIXTURE_B, tmp_path, 60, dry_run=True)
    assert data["status"] == "applied", data.get("reason")
    assert data["reason"] == "" and data["removed"] == 1
    assert data["added_count"] == 0 and data["removed_count"] == 1
    assert data["target_after"] == 0
    assert data["after_count"] == data["before_count"] - 1
    assert data["s14_after"] == data["s14_before"] >= 1
    assert data["protected"] is True
    assert data["owner_preserved"] is True
    assert data["set_acl_called"] is False
    assert data["set_acl_shadowed"] is True and data["set_acl_shadow_calls"] == 0
    after = D.read_acls([FIXTURE_B], tmp_path, 60, "post")[D.norm(FIXTURE_B)]
    assert after["sddl"] == before["sddl"]                      # 磁盘未被写
    assert after["aces"] == before["aces"]
    assert after["protected"] is before["protected"]
    # 内存结果：其它 ACE 的 rights 多重集 = 原样 - 一条 64
    want = Counter(a["rights"] for a in before["aces"])
    want[0x40] -= 1
    assert Counter(a["rights"] for a in (data.get("after") or {}).get("aces") or []) == want


def test_production_fragment_with_shadowed_set_acl_is_correct(tmp_path):
    """跑非 dry_run 的生产片段，但 Set-Acl 被同名函数遮蔽（只记录）：验证不误报且只尝试写一次。"""
    if not FIXTURE_B.is_dir():
        pytest.skip("缺少真实夹具目录 %s" % FIXTURE_B)
    try:
        D.resolve_powershell()
    except D.DiagError:
        pytest.skip("本机没有可用的 powershell/pwsh 绝对路径")
    before = D.read_acls([FIXTURE_B], tmp_path, 60, "pre")[D.norm(FIXTURE_B)]
    if D.count_target_deny(before["aces"]) != 1:
        pytest.skip("本机夹具不含唯一 Everyone Deny 64")
    shadow = ("function Set-Acl { param($LiteralPath, $AclObject) "
              "$global:__setacl_shadow_calls = 1 + [int]$global:__setacl_shadow_calls }\n")
    body = shadow + D.apply_acl_body(FIXTURE_B, dry_run=False)        # 生产片段
    assert "$__dry = $false" in body
    data = D.ps_call(body, tmp_path / "apply-prod.json", 60, label="prod fragment shadowed")
    assert data["status"] == "applied", data.get("reason")
    assert data["in_memory_verified"] is True
    assert data["added_count"] == 0 and data["removed_count"] == 1
    assert data["target_after"] == 0 and data["after_count"] == data["before_count"] - 1
    assert data["protected"] is True and data["s14_after"] == data["s14_before"] >= 1
    assert data["owner_preserved"] is True and data["group_preserved"] is True
    assert data["set_acl_called"] is True
    assert data["set_acl_shadow_calls"] == 1          # 恰好尝试写一次
    assert data["after_source"] == "disk"
    after = D.read_acls([FIXTURE_B], tmp_path, 60, "post")[D.norm(FIXTURE_B)]
    assert after["sddl"] == before["sddl"]            # 遮蔽生效：磁盘一位未改


def test_dry_run_is_forced_for_sddl_mode(tmp_path):
    with pytest.raises(D.DiagError, match="dry_run"):
        D.apply_acl_b(tmp_path / "b", tmp_path, 30, dry_run=False, sddl=INHERITED_SDDL)
    # 失败闭锁：匹配数不是恰好 1 时在改内存前就拒绝，不落盘
    zero = D.apply_acl_b(tmp_path / "z", tmp_path, 60, dry_run=True,
                         sddl="D:P(A;;FA;;;BA)(A;ID;0x1301bf;;;AU)")
    assert zero["status"] == "refused" and zero["reason"] == "pre_match_count_0"
    two = D.apply_acl_b(tmp_path / "t", tmp_path, 60, dry_run=True,
                        sddl="D:P(D;CIID;DT;;;WD)(D;CIID;DT;;;WD)(A;ID;FA;;;BA)")
    assert two["status"] == "refused" and two["reason"] == "pre_match_count_2"
    assert two["set_acl_called"] is False and two["after"] is None


# ------------------------------------------------------------------ capture
def test_forbidden_sandbox_flags_rejected():
    for argv in (["node", "cli", "capture", "run", "s.mjs", "--no-sandbox"],
                 ["x", "--disable-sandbox"], ["x", "--disable-setuid-sandbox"]):
        with pytest.raises(D.DiagError, match="特权"):
            D.assert_no_sandbox_disable(argv)
    assert D.assert_no_sandbox_disable(["node", "cli", "capture", "run", "s.mjs"]) is True


def test_capture_argv_has_no_sandbox_disable_and_explicit_browser(tmp_path):
    argv = D.capture_argv(bundle(tmp_path), 45000)
    assert "--browser" in argv and str(tmp_path / "chrome.exe") in argv
    assert "--viewport" in argv and D.VIEWPORT in argv
    assert not [a for a in argv if a.lower() in D.FORBIDDEN]


def test_capture_returning_zero_without_png_is_not_passed(monkeypatch, tmp_path):
    monkeypatch.setattr(D, "run_cmd", lambda *a, **k: rc0())
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    case = D.run_case(bundle(tmp_path), "temp-inherited", case_dir, 30)
    assert case["status"] == "failed"
    assert "缺失" in case["error"] and case["png"] is None
    assert case["sandbox_enabled"] is True


def test_capture_with_real_png_passes(monkeypatch, tmp_path):
    def fake_run(argv, **kwargs):
        (Path(kwargs["cwd"]) / "capture.png").write_bytes(png_bytes())
        return rc0()

    monkeypatch.setattr(D, "run_cmd", fake_run)
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    case = D.run_case(bundle(tmp_path), "temp-protected", case_dir, 30)
    assert case["status"] == "passed" and case["png"]["width"] == 320
    assert case["png"]["height"] == 240 and case["png"]["bytes"] > 0
    assert case["png"]["sha256"]
    assert case["launch_privileged_args"] == []
    assert Path(case["env"]["TEMP"]).name == "tmp"


def test_capture_with_wrong_size_png_fails(monkeypatch, tmp_path):
    def fake_run(argv, **kwargs):
        (Path(kwargs["cwd"]) / "capture.png").write_bytes(png_bytes(160, 120))
        return rc0()

    monkeypatch.setattr(D, "run_cmd", fake_run)
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    case = D.run_case(bundle(tmp_path), "temp-inherited", case_dir, 30)
    assert case["status"] == "failed" and "尺寸" in case["error"]


# ------------------------------------------------------------------ PowerShell 定位
def test_powershell_resolution_uses_absolute_system_paths_first():
    cands = D.ps_candidates(r"C:\Windows")
    assert str(cands[0]).endswith(r"Sysnative\WindowsPowerShell\v1.0\powershell.exe")
    assert str(cands[1]).endswith(r"System32\WindowsPowerShell\v1.0\powershell.exe")
    assert D.resolve_powershell(r"C:\Windows", isfile=lambda p: p == cands[1],
                                which=lambda n: None) == cands[1]
    assert D.resolve_powershell(r"C:\Windows", isfile=lambda p: False,
                                which=lambda n: r"C:\pwsh\pwsh.exe") == Path(r"C:\pwsh\pwsh.exe")
    with pytest.raises(D.DiagError, match="PATH"):
        D.resolve_powershell(r"C:\Windows", isfile=lambda p: False, which=lambda n: None)


# ------------------------------------------------------------------ 结论与主流程
@pytest.mark.parametrize("a_ok, b_ok, ready, hint", [
    (False, True, True, "支持"),
    (False, False, True, "根因尚未定位"),
    (True, True, True, "未复现"),
    (True, False, True, "需复核"),
    (False, True, False, "需重跑"),
])
def test_conclusion_rules(a_ok, b_ok, ready, hint):
    assert hint in D.conclusion(a_ok, b_ok, ready)


@pytest.fixture
def mocked_flow(monkeypatch, tmp_path):
    """把子进程/ACL 全部替换为确定性假实现，并记录 protect_b 的目标路径。"""
    app = tmp_path / "app"
    app.mkdir()
    calls = {"protect": [], "cases": [], "kill_active": 0}

    def fake_read(paths, out_dir, timeout, tag):
        return {D.norm(p): snap([ace(), ace(S14, "Allow", 0x110156)], sddl="S-" + tag)
                for p in paths}

    monkeypatch.setattr(D, "resolve_bundle", lambda root: bundle(tmp_path))
    monkeypatch.setattr(D, "read_acls", fake_read)
    monkeypatch.setattr(D, "snapshot", lambda paths, out_dir, timeout, tag: {"paths": [str(p) for p in paths]})
    monkeypatch.setattr(D.V, "kill_active",
                        lambda: calls.__setitem__("kill_active", calls["kill_active"] + 1))

    def fake_protect(b_dir, before, out_dir, timeout):
        calls["protect"].append(Path(b_dir))
        return snap([ace(S14, "Allow", 0x110156)], sddl="S-protected", protected=True)

    monkeypatch.setattr(D, "protect_b", fake_protect)
    return app, calls


def test_both_cases_failing_still_writes_report(monkeypatch, tmp_path, mocked_flow):
    app, calls = mocked_flow

    def fake_case(bundle_, name, case_dir, timeout):
        calls["cases"].append(name)
        return {"status": "failed", "error": "退出码 1", "sandbox_enabled": True}

    monkeypatch.setattr(D, "run_case", fake_case)
    work = tmp_path / "work"
    assert D.main(["--app-root", str(app), "--work", str(work)]) == 1
    report = json.loads((work / "result.json").read_text(encoding="utf-8"))
    assert report["diagnostic_completed"] is True
    assert report["normal_capture_passed_for_cases"] == []
    assert "根因尚未定位" in report["conclusion"]
    assert report["checks"]["temp_inherited_capture_passed"] is False
    assert report["product_default_changed"] is False
    assert report["cleanup_strategy"] == "tracked_children_only"
    assert report["cleanup"]["global_commandline_match"] is False
    assert report["cleanup"]["kill_active_called"] is True
    assert "processes" not in report
    assert calls["protect"] == [work / D.CASE_B]
    assert set(calls["cases"]) == {D.CASE_A, D.CASE_B}
    assert (work / D.CASE_A).is_dir() and (work / D.CASE_B).is_dir()
    assert calls["kill_active"] == 1


def test_protected_only_pass_is_reported(monkeypatch, tmp_path, mocked_flow):
    app, calls = mocked_flow

    def fake_case(bundle_, name, case_dir, timeout):
        status = "passed" if name == D.CASE_B else "failed"
        return {"status": status, "error": None, "sandbox_enabled": True,
                "argv": ["node"], "returncode": 0 if status == "passed" else -1073740791}

    monkeypatch.setattr(D, "run_case", fake_case)
    work = tmp_path / "work"
    assert D.main(["--app-root", str(app), "--work", str(work)]) == 0
    report = json.loads((work / "result.json").read_text(encoding="utf-8"))
    assert report["normal_capture_passed_for_cases"] == [D.CASE_B]
    assert "支持" in report["conclusion"]
    assert report["diagnostic_completed"] is True


def test_missing_inherited_deny_records_setup_failure_and_writes_report(
        monkeypatch, tmp_path, mocked_flow):
    app, calls = mocked_flow
    monkeypatch.setattr(D, "read_acls", lambda paths, out_dir, timeout, tag: {
        D.norm(p): snap([ace(S14, "Allow", 0x110156)]) for p in paths})
    monkeypatch.setattr(D, "protect_b", REAL_PROTECT)
    monkeypatch.setattr(D, "apply_acl_b",
                        lambda *a, **k: pytest.fail("匹配数!=1 时禁止调用 Set-Acl"))
    monkeypatch.setattr(D, "run_case", lambda *a, **k: {"status": "failed", "error": "退出码 1"})
    work = tmp_path / "work"
    assert D.main(["--app-root", str(app), "--work", str(work)]) == 1
    report = json.loads((work / "result.json").read_text(encoding="utf-8"))
    assert report["diagnostic_completed"] is False
    assert "匹配数=0" in report["setup_error"]
    assert report["cases"][D.CASE_B]["status"] == "setup_failed"
    assert calls["protect"] == []


def test_report_falls_back_when_work_inside_package(monkeypatch, tmp_path, mocked_flow):
    app, _ = mocked_flow
    report = {"diagnostic_completed": False, "work": str(app / "w")}
    path = D.write_report(app / "w", app, report)
    assert path.is_file() and not str(path).startswith(str(app))


def test_refused_b_and_failed_a_still_write_report(monkeypatch, tmp_path, mocked_flow):
    """B 拒绝 + A 失败：退出码正常、report 完整、cleanup 只针对已追踪子进程。"""
    app, calls = mocked_flow
    monkeypatch.setattr(D, "read_acls", lambda paths, out_dir, timeout, tag: {
        D.norm(p): snap([ace(), ace(S14, "Allow", 0x110156)]) for p in paths})
    monkeypatch.setattr(D, "protect_b", REAL_PROTECT)
    monkeypatch.setattr(D, "apply_acl_b", lambda *a, **k: {
        "status": "refused", "reason": "target_deny_still_present",
        "in_memory_verified": True, "set_acl_called": False, "dry_run": False})
    monkeypatch.setattr(D, "run_case",
                        lambda *a, **k: {"status": "failed", "error": "退出码 1"})
    work = tmp_path / "work"
    assert D.main(["--app-root", str(app), "--work", str(work)]) == 1
    report = json.loads((work / "result.json").read_text(encoding="utf-8"))
    assert report["diagnostic_completed"] is False
    assert "target_deny_still_present" in report["setup_error"]
    assert report["cases"][D.CASE_B]["status"] == "setup_failed"
    assert report["cases"][D.CASE_A]["status"] == "failed"
    assert report["normal_capture_passed_for_cases"] == []
    assert report["cleanup_strategy"] == "tracked_children_only"
    assert report["cleanup"]["unknown_pid_stop_process"] is False
    assert report["finished_at"]


def test_main_failure_still_writes_report_and_only_kills_tracked(monkeypatch, tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    seen = {"kill_active": 0}

    def boom(*args, **kwargs):
        raise RuntimeError("run_diagnostic 内部炸了")

    monkeypatch.setattr(D, "run_diagnostic", boom)
    monkeypatch.setattr(D.V, "kill_active",
                        lambda: seen.__setitem__("kill_active", seen["kill_active"] + 1))
    pid_before, ppid = os.getpid(), os.getppid()
    work = tmp_path / "work"
    assert D.main(["--app-root", str(app), "--work", str(work)]) == 1
    report = json.loads((work / "result.json").read_text(encoding="utf-8"))
    assert "run_diagnostic 内部炸了" in report["error"]
    assert report["conclusion"]
    assert report["cleanup_strategy"] == "tracked_children_only"
    assert report["cleanup"] == {"strategy": "tracked_children_only", "kill_active_called": True,
                                 "kill_active_error": None, "global_commandline_match": False,
                                 "unknown_pid_stop_process": False,
                                 "residual_check": "not_performed",
                                 "scope": "只结束 V.run_cmd 追踪的 Popen 进程树；不匹配命令行、"
                                          "不对不确定 PID 执行强制结束"}
    assert seen["kill_active"] == 1
    assert os.getpid() == pid_before and os.getppid() == ppid     # 没杀掉自己/父进程
    assert not list(work.glob("reap-*.json"))


def test_kill_active_failure_still_writes_report(monkeypatch, tmp_path):
    app = tmp_path / "app"
    app.mkdir()

    def boom(*args, **kwargs):
        raise RuntimeError("诊断炸了")

    monkeypatch.setattr(D, "run_diagnostic", boom)
    monkeypatch.setattr(D.V, "kill_active", lambda: (_ for _ in ()).throw(OSError("kill 失败")))
    work = tmp_path / "work"
    assert D.main(["--app-root", str(app), "--work", str(work)]) == 1
    report = json.loads((work / "result.json").read_text(encoding="utf-8"))
    assert report["cleanup"]["kill_active_called"] is False
    assert "kill 失败" in report["cleanup"]["kill_active_error"]
    assert report["finished_at"] and report["report_path"].endswith("result.json")


# ------------------------------------------------------------------ 静态约束
def test_no_global_process_reaper_and_tracked_cleanup_only():
    """删除按命令行猜 PID 的 reaper：不得 Stop-Process，也不得换成别的全系统匹配。"""
    source = (ROOT / "scripts" / "diagnose_browser_acl.py").read_text(encoding="utf-8")
    for banned in ("Stop-Process", "Get-CimInstance", "Win32_Process", "CommandLine",
                   "reap_work_processes", "taskkill"):
        assert banned not in source, banned
    assert "V.kill_active()" in source
    assert "CLEANUP_STRATEGY = \"tracked_children_only\"" in source
    tree = ast.parse(source)
    bad = [n for n in ast.walk(tree)
           if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
           and n.func.attr in {"kill", "terminate", "killpg", "send_signal"}]
    assert bad == []


def test_ast_acl_write_confined_and_no_shell():
    source = (ROOT / "scripts" / "diagnose_browser_acl.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    lines = source.splitlines()
    body_node = next(n for n in tree.body if isinstance(n, ast.Assign)
                     and getattr(n.targets[0], "id", "") == "APPLY_BODY")
    lo, hi = body_node.lineno, body_node.end_lineno
    cmd = [(i + 1, line.strip()) for i, line in enumerate(lines)
           if line.strip().startswith("Set-Acl ")]
    assert len(cmd) == 1, cmd                       # 唯一真正的写 ACL 命令
    assert lo <= cmd[0][0] <= hi                    # 且在 APPLY_BODY 模板里
    assert cmd[0][1] == "Set-Acl -LiteralPath $__target -AclObject $__acl"
    assert "shell=True" not in source
    dangerous = [n for n in ast.walk(tree)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr in {"system", "popen"}]
    assert dangerous == []
    assert "Get-Acl" in source and "RawSecurityDescriptor" in source
    assert "SetAccessRuleProtection" not in source
