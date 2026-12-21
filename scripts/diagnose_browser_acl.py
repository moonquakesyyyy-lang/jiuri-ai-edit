#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""默认 sandbox 下包内 Chrome 截图失败的限域 ACL 对照夹具（只定位，不是产品通过）。

A = work/temp-inherited：完全不改权限（继承 D:\\新 的 Everyone Deny DeleteSubdirectoriesAndFiles）。
B = work/temp-protected：只对本脚本刚建的空目录读 ACL，在内存里用 RawSecurityDescriptor
    精确定位唯一 CommonAce(AccessDenied, S-1-1-0, mask 0x40)：其余 ACE 按二进制原样克隆、
    只清 ACE_HEADER 的 INHERITED 位转为 explicit，删掉这一条 deny、置 DaclProtected，
    再只把 Access 段写回原 DirectorySecurity 对象（owner/group 不动）；「无新增 ACE、
    恰好少一条目标 deny、S-1-4-* 保留、protected=true」的多重集差分必须在 Set-Acl 之前
    全部通过，否则拒绝落盘。不用 FileSystemAccessRule 重建（会丢 GenericRights/合并 ACE），
    也不依赖 RemoveAccessRule*（对真实继承 ACE 无效，且返回 void 无法判成功）。
两者结构相同、各自隔离 HOME/TEMP/AppData，都用包内 Node + 原 Hypit CLI `capture run`
+ 包内 Chrome（--browser 显式路径），不带任何 sandbox 特权参数。

清理：只结束 V.run_cmd 自己追踪的 Popen 进程树（cleanup_strategy=tracked_children_only）；
不做全系统命令行匹配，也不对不确定 PID 执行强制结束，避免误杀父 agent/工具进程。

禁止：改已有目录/包/产品 ACL、Everyone FullControl、--no-sandbox、装依赖、联网、删夹具。
失败也写 work/result.json；报告区分 diagnostic_completed 与 normal_capture_passed_for_cases。

用法:
  python scripts/diagnose_browser_acl.py --app-root dist/九日AI剪辑 --work .acl-diag-r1
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import verify_local_media_business as V  # noqa: E402  只用其入口解析/环境/命令/PNG 核验

CASE_A, CASE_B = "temp-inherited", "temp-protected"
DENY_SID, DENY_RIGHTS = "S-1-1-0", 64
INHERITED_FLAG = 0x10            # ACE_HEADER.AceFlags 的 INHERITED 位
CLEANUP_STRATEGY = "tracked_children_only"   # 只清理 V.run_cmd 追踪的子进程
FORBIDDEN = ("--no-sandbox", "--disable-sandbox", "--disable-setuid-sandbox")
VIEWPORT, SIZE = "320x240", (320, 240)


class DiagError(RuntimeError):
    pass


def log(message):
    print("[acl-diag] %s" % message, file=sys.stderr, flush=True)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


_STAMP = [0]


def stamp():
    _STAMP[0] += 1
    return "%d-%d-%d" % (os.getpid(), int(time.time() * 1000) % 10 ** 7, _STAMP[0])


# ---------------------------------------------------------------- PowerShell 定位
def ps_candidates(root=None):
    root = Path(root or os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows")
    shell = Path("WindowsPowerShell") / "v1.0" / "powershell.exe"
    return [root / "Sysnative" / shell, root / "System32" / shell]


def resolve_powershell(root=None, isfile=None, which=None):
    """绝对路径优先（Sysnative/System32），最后才用 Get-Command 等价物，不假设 PATH。"""
    isfile = Path.is_file if isfile is None else isfile
    which = shutil.which if which is None else which
    for candidate in ps_candidates(root):
        if isfile(candidate):
            return Path(candidate)
    for name in ("powershell.exe", "pwsh.exe"):
        found = which(name)
        if found:
            return Path(found)
    raise DiagError("找不到 powershell/pwsh 绝对路径（不假设 PATH 可用）")


def run_cmd(*args, **kwargs):
    return V.run_cmd(*args, **kwargs)


def resolve_bundle(app_root):
    return V.resolve_bundle(app_root)


def q(value):
    return "'" + str(value).replace("'", "''") + "'"


PS_PRELUDE = r'''
$ErrorActionPreference = 'Stop'
function Get-Sid($r) { try { $r.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value } catch { [string]$r.IdentityReference } }
function Get-SnapAcl($d, $p) {
  $aces = @()
  foreach ($r in $d.Access) {
    $aces += [pscustomobject]@{ sid = (Get-Sid $r); type = [string]$r.AccessControlType; rights = [int]$r.FileSystemRights; inherited = [bool]$r.IsInherited; inheritance = [string]$r.InheritanceFlags; propagation = [string]$r.PropagationFlags }
  }
  [pscustomobject]@{ path = [string]$p; sddl = [string]$d.Sddl; protected = [bool]$d.AreAccessRulesProtected; owner = [string]$d.Owner; aces = $aces }
}
function Get-Snap($p) { Get-SnapAcl (Get-Acl -LiteralPath $p) $p }
function Get-AceKey($a) {
  $b = New-Object byte[] ($a.BinaryLength)
  $a.GetBinaryForm($b, 0)
  $b[1] = $b[1] -band 0xEF
  [Convert]::ToBase64String($b)
}
function Write-Json($path, $value) { [System.IO.File]::WriteAllText($path, ($value | ConvertTo-Json -Depth 8 -Compress), [System.Text.UTF8Encoding]::new($false)) }
'''


def ps_call(body, out_path, timeout, label="powershell acl"):
    out_path = Path(out_path)
    script = PS_PRELUDE + "\n$__out = %s\n" % q(out_path) + body
    rec = run_cmd([str(resolve_powershell()), "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                   "Bypass", "-Command", script], env=dict(os.environ),
                  cwd=str(out_path.parent), timeout=timeout, label=label)
    if rec["timed_out"]:
        raise DiagError("%s 超时" % label)
    if rec["returncode"] != 0:
        raise DiagError("%s 失败 rc=%s: %s" % (label, rec["returncode"],
                                              (rec["stderr"] or rec["stdout"])[-600:]))
    try:
        return json.loads(out_path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise DiagError("%s 结果不可解析：%s" % (label, exc))


# ---------------------------------------------------------------- ACL 快照 / 精确过滤
def read_acls(paths, out_dir, timeout, tag):
    body = ("$__j = @()\nforeach ($__p in @(%s)) { $__j += Get-Snap $__p }\nWrite-Json $__out $__j\n"
            % ",".join(q(p) for p in paths))
    data = ps_call(body, Path(out_dir) / ("acl-%s-%s.json" % (tag, stamp())), timeout)
    items = data if isinstance(data, list) else [data]
    if len(items) != len(paths):
        raise DiagError("ACL 快照数量不符：%s != %s" % (len(items), len(paths)))
    return {norm(p): item for p, item in zip(paths, items)}


def snapshot(paths, out_dir, timeout, tag):
    return {"paths": [str(p) for p in paths], "acls": read_acls(paths, out_dir, timeout, tag)}


def is_target_deny(ace):
    """唯一允许被移除的 ACE：Everyone(S-1-1-0) Deny、FileSystemRights 恰好 64。"""
    return (ace.get("type") == "Deny" and str(ace.get("sid", "")).upper() == DENY_SID
            and int(ace.get("rights", -1)) == DENY_RIGHTS)


def count_target_deny(aces):
    return sum(1 for ace in aces or [] if is_target_deny(ace))


def everyone_full_control(aces):
    return any(ace.get("type") == "Allow" and str(ace.get("sid", "")).upper() == DENY_SID
               and int(ace.get("rights", 0)) & 0x1F01FF == 0x1F01FF for ace in aces or [])


def ace_signature(ace):
    return (ace.get("type"), str(ace.get("sid", "")).upper(), int(ace.get("rights", -1)),
            ace.get("inheritance"), ace.get("propagation"))


def verify_transition(before, after):
    """B 只允许「少一条精确 Everyone Deny 64」：无新增、其它 ACE 一条不少。"""
    removed = Counter(map(ace_signature, before or [])) - Counter(map(ace_signature, after or []))
    added = Counter(map(ace_signature, after or [])) - Counter(map(ace_signature, before or []))
    if added:
        raise DiagError("B ACL 出现新增 ACE：%s" % dict(added))
    if sum(removed.values()) != 1:
        raise DiagError("B ACL 移除 ACE 数=%s（要求恰好 1）" % sum(removed.values()))
    signature = next(iter(removed))
    if signature[0] != "Deny" or signature[1] != DENY_SID or signature[2] != DENY_RIGHTS:
        raise DiagError("B ACL 移除的不是精确 Everyone Deny 64：%s" % (signature,))
    return signature


APPLY_BODY = r'''
$__target = @@TARGET@@
$__dry = @@DRY@@
$__res = [ordered]@{
  status = 'refused'; reason = ''; removed = 0; protected = $false; after = $null
  attempts = @('raw_security_descriptor'); before_count = 0; after_count = 0
  added_count = 0; removed_count = 0; target_before = 0; target_after = 0
  s14_before = 0; s14_after = 0; owner_before = ''; owner_after = ''
  group_before = ''; group_after = ''; owner_preserved = $false; group_preserved = $false
  sections_written = 'Access'; set_acl_called = $false; set_acl_shadowed = @@SHADOW@@
  set_acl_shadow_calls = 0; dry_run = $__dry
  in_memory_verified = $false; after_source = ''
}
@@LOAD@@
$__res.owner_before = [string]$__acl.Owner
$__res.group_before = [string]$__acl.Group
$__sdBefore = $__acl.GetSecurityDescriptorSddlForm([System.Security.AccessControl.AccessControlSections]::Access)
$__raw = [System.Security.AccessControl.RawSecurityDescriptor]::new($__sdBefore)
$__old = @($__raw.DiscretionaryAcl)
$__res.before_count = $__old.Count
foreach ($__a in $__old) {
  if (($__a.AceType -eq [System.Security.AccessControl.AceType]::AccessDenied) -and ($__a.SecurityIdentifier.Value -eq @@SID@@) -and ([int]$__a.AccessMask -eq @@MASK@@)) { $__res.target_before++ }
  if ($__a.SecurityIdentifier.Value -like 'S-1-4-*') { $__res.s14_before++ }
}
if ($__res.target_before -ne 1) {
  $__res.reason = 'pre_match_count_' + $__res.target_before
} else {
  # 真实继承 ACE 不能用 FileSystemAccessRule 重建（丢 GenericRights/合并 ACE），
  # 也不能靠 RemoveAccessRule*（对继承 ACE 无效且 void）。这里按 ACE 二进制原样克隆，
  # 只清 ACE_HEADER 的 INHERITED 位转 explicit，其余字节/掩码/GUID 全部保持。
  $__new = New-Object System.Collections.ArrayList
  $__taken = $false
  foreach ($__a in $__old) {
    $__isTarget = ($__a.AceType -eq [System.Security.AccessControl.AceType]::AccessDenied) -and ($__a.SecurityIdentifier.Value -eq @@SID@@) -and ([int]$__a.AccessMask -eq @@MASK@@)
    if ($__isTarget -and -not $__taken) { $__taken = $true; continue }
    $__bin = New-Object byte[] ($__a.BinaryLength)
    $__a.GetBinaryForm($__bin, 0)
    $__bin[1] = $__bin[1] -band 0xEF
    [void]$__new.Add([System.Security.AccessControl.GenericAce]::CreateFromBinaryForm($__bin, 0))
  }
  $__dacl = [System.Security.AccessControl.RawAcl]::new($__raw.DiscretionaryAcl.Revision, $__new.Count)
  for ($__i = 0; $__i -lt $__new.Count; $__i++) { $__dacl.InsertAce($__i, $__new[$__i]) }
  $__flags = [int]$__raw.ControlFlags
  $__flags = $__flags -band (-bnot 0x400) -band (-bnot 0x200) -band (-bnot 0x8) -bor 0x4 -bor 0x1000
  $__sd = [System.Security.AccessControl.RawSecurityDescriptor]::new(
    [System.Security.AccessControl.ControlFlags]$__flags,
    [System.Security.Principal.SecurityIdentifier]$null,
    [System.Security.Principal.SecurityIdentifier]$null,
    [System.Security.AccessControl.RawAcl]$null, $__dacl)
  # 只把 Access 段写回原 DirectorySecurity 对象：owner/group 保持原值，不重建 FileSystemAccessRule
  $__acl.SetSecurityDescriptorSddlForm($__sd.GetSddlForm([System.Security.AccessControl.AccessControlSections]::Access), [System.Security.AccessControl.AccessControlSections]::Access)
  $__res.owner_after = [string]$__acl.Owner
  $__res.group_after = [string]$__acl.Group
  $__res.owner_preserved = ($__res.owner_after -eq $__res.owner_before)
  $__res.group_preserved = ($__res.group_after -eq $__res.group_before)
  $__res.protected = [bool]$__acl.AreAccessRulesProtected
  # 差分以「将落盘 SDDL」重新解析出的原始 ACE 为准：不读 .Access，避免合并/丢 generic 位
  $__written = [System.Security.AccessControl.RawSecurityDescriptor]::new($__acl.GetSecurityDescriptorSddlForm([System.Security.AccessControl.AccessControlSections]::Access))
  $__after = @($__written.DiscretionaryAcl)
  $__res.after_count = $__after.Count
  $__beforeKeys = @{}
  foreach ($__a in $__old) { $__k = Get-AceKey $__a; $__beforeKeys[$__k] = 1 + [int]$__beforeKeys[$__k] }
  $__afterKeys = @{}
  foreach ($__a in $__after) { $__k = Get-AceKey $__a; $__afterKeys[$__k] = 1 + [int]$__afterKeys[$__k] }
  $__added = @(); $__removed = @()
  foreach ($__k in $__afterKeys.Keys) { $__n = [int]$__afterKeys[$__k] - [int]$__beforeKeys[$__k]; for ($__i = 0; $__i -lt $__n; $__i++) { $__added += $__k } }
  foreach ($__k in $__beforeKeys.Keys) { $__n = [int]$__beforeKeys[$__k] - [int]$__afterKeys[$__k]; for ($__i = 0; $__i -lt $__n; $__i++) { $__removed += $__k } }
  $__res.added_count = @($__added).Count
  $__res.removed_count = @($__removed).Count
  foreach ($__a in $__after) {
    if (($__a.AceType -eq [System.Security.AccessControl.AceType]::AccessDenied) -and ($__a.SecurityIdentifier.Value -eq @@SID@@) -and ([int]$__a.AccessMask -eq @@MASK@@)) { $__res.target_after++ }
    if ($__a.SecurityIdentifier.Value -like 'S-1-4-*') { $__res.s14_after++ }
  }
  $__res.in_memory_verified = $true
  if ($__res.added_count -ne 0) { $__res.reason = 'ace_added' }
  elseif ($__res.removed_count -ne 1) { $__res.reason = 'removed_count_' + $__res.removed_count }
  elseif ($__res.target_after -ne 0) { $__res.reason = 'target_deny_still_present' }
  elseif ($__res.after_count -ne ($__res.before_count - 1)) { $__res.reason = 'ace_count_drift' }
  elseif ($__res.s14_after -ne $__res.s14_before) { $__res.reason = 'special_sid_ace_drift' }
  elseif (-not $__res.protected) { $__res.reason = 'not_protected' }
  elseif (-not ($__res.owner_preserved -and $__res.group_preserved)) { $__res.reason = 'owner_group_changed' }
  else {
    $__res.after_source = 'in-memory'
    $__res.after = Get-SnapAcl $__acl $__target
    $__res.status = 'applied'
    $__res.removed = 1
    if (-not $__dry) {
      Set-Acl -LiteralPath $__target -AclObject $__acl
      $__res.set_acl_called = $true
      $__res.after_source = 'disk'
      $__res.after = Get-Snap $__target
    }
  }
}
$__res.set_acl_shadow_calls = [int]$global:__setacl_shadow_calls
Write-Json $__out $__res
'''


def apply_acl_body(path, dry_run=False, sddl=None):
    """生成 Set-Acl 片段的 PS 正文；sddl 模式只在内存里复现（强制 dry_run）。

    dry_run 额外定义同名 `Set-Acl` 函数只做计数（遮蔽真实 cmdlet）：即使上游逻辑
    回归到未受保护的调用路径，也只会记录不会改盘；测试同时断言计数保持 0。
    """
    if sddl is not None and not dry_run:
        raise DiagError("SDDL 内存复现只允许 dry_run，不得落盘")
    if sddl is None:
        load = "$__acl = Get-Acl -LiteralPath %s" % q(path)
    else:
        load = ("$__acl = New-Object System.Security.AccessControl.DirectorySecurity\n"
                "$__acl.SetSecurityDescriptorSddlForm(%s, "
                "[System.Security.AccessControl.AccessControlSections]::Access)" % q(sddl))
    shadow = ("function Set-Acl { param($LiteralPath, $AclObject) "
              "$global:__setacl_shadow_calls = 1 + [int]$global:__setacl_shadow_calls }\n"
              if dry_run else "")
    body = (shadow + APPLY_BODY.replace("@@TARGET@@", q(path))
            .replace("@@DRY@@", "$true" if dry_run else "$false")
            .replace("@@SHADOW@@", "$true" if dry_run else "$false")
            .replace("@@SID@@", q(DENY_SID))
            .replace("@@MASK@@", str(DENY_RIGHTS))
            .replace("@@LOAD@@", load))
    return body


def apply_acl_b(path, out_dir, timeout, dry_run=False, sddl=None):
    """只在本脚本新建的 B 目录上执行；verify 全在 Set-Acl 之前，dry_run 只记录不落盘。"""
    body = apply_acl_body(path, dry_run=dry_run, sddl=sddl)
    tag = "acl-apply-dry" if dry_run else "acl-apply"
    result = ps_call(body, Path(out_dir) / ("%s-%s.json" % (tag, stamp())), timeout,
                     label="powershell raw-dacl B")
    result["dry_run"] = bool(dry_run)
    return result


def protect_b(b_dir, before, out_dir, timeout):
    aces = before.get("aces") or []
    if count_target_deny(aces) != 1:
        raise DiagError("B 继承的 Everyone Deny 64 匹配数=%s，无法精确移除" % count_target_deny(aces))
    if everyone_full_control(aces):
        raise DiagError("B 目录已含 Everyone FullControl，拒绝处理")
    result = apply_acl_b(b_dir, out_dir, timeout)
    if result.get("status") != "applied":
        raise DiagError("B 目录 ACL 未应用：%s" % result.get("reason"))
    if result.get("in_memory_verified") is not True:
        raise DiagError("B 目录 ACL 缺少 Set-Acl 之前的内存多重集差分验证")
    if result.get("set_acl_called") is not True:
        raise DiagError("B 目录 ACL 未执行 Set-Acl（调用标记缺失）")
    after = result.get("after") or {}
    verify_transition(aces, after.get("aces") or [])
    if after.get("protected") is not True:
        raise DiagError("B 目录继承未被保护")
    owner_before, owner_after = before.get("owner"), after.get("owner")
    if owner_before and owner_after and owner_before != owner_after:
        raise DiagError("B 目录 owner 被改动：%s -> %s" % (owner_before, owner_after))
    if count_target_deny(after.get("aces") or []):
        raise DiagError("B 目录仍存在 Everyone Deny 64")
    if everyone_full_control(after.get("aces") or []):
        raise DiagError("B 目录出现 Everyone FullControl")
    return after


# ---------------------------------------------------------------- work / 夹具
def prepare_work(work, app_root):
    work = V.prepare_work_dir(work, app_root)
    (work / "owned.json").write_text(json.dumps(
        {"format": "jiuri.acl-diagnostic-owned@1", "work": str(work), "pid": os.getpid(),
         "created_at": now(), "acl_change_allowed": CASE_B}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    return work


def assert_owned(work, b_dir):
    work, b_dir = Path(work).resolve(), Path(b_dir).resolve()
    marker = work / "owned.json"
    if not marker.is_file():
        raise DiagError("缺少 owned 标记：%s" % marker)
    owned = json.loads(marker.read_text(encoding="utf-8"))
    if norm(owned.get("work", "")) != norm(work):
        raise DiagError("owned 标记与 work 不符：%s" % owned.get("work"))
    if b_dir.parent != work or b_dir.name != CASE_B:
        raise DiagError("B 绝对路径不是本次 work 的直接子目录：%s" % b_dir)
    if not b_dir.is_dir() or any(b_dir.iterdir()):
        raise DiagError("B 目录必须存在且为空：%s" % b_dir)
    return b_dir


def make_layout(case_dir):
    for name in ("tmp", "home", "tmp/appdata", "tmp/localappdata"):
        (case_dir / name).mkdir(parents=True, exist_ok=True)
    return case_dir / "tmp"


def watch_paths(bundle, work):
    root, chrome_dir = Path(bundle["root"]), Path(bundle["chrome"]).parent
    chain, cur = [], chrome_dir
    while cur != root and cur.is_relative_to(root):
        chain.append(cur)
        cur = cur.parent
    return list(dict.fromkeys([Path(work), Path(work).parent, root] + chain))


# ---------------------------------------------------------------- 包内 capture run
PAGE_HTML = ("<!doctype html><html><head><meta charset='utf-8'><style>"
             "html,body{margin:0;width:100%;height:100%;background:#123456}"
             "h1{color:#fff;font:700 28px sans-serif;margin:0;padding:24px}"
             "</style></head><body><h1>acl diagnostic</h1></body></html>")

CAPTURE_SCRIPT = """export const options = { timeoutMs: %d };
export default async ({ page, screenshot, log }) => {
  const response = await page.goto(%s, { waitUntil: 'load' });
  if (response && !response.ok()) throw new Error('HTTP ' + response.status());
  await page.waitForSelector('h1', { visible: true });
  await screenshot({ path: %s });
  log('captured');
};
"""


def assert_no_sandbox_disable(argv):
    bad = [a for a in argv if str(a).lower() in FORBIDDEN]
    if bad:
        raise DiagError("capture 命令含 sandbox 特权参数：%s" % bad)
    return True


def capture_argv(bundle, timeout_ms):
    argv = [str(bundle["node"]), str(bundle["cli"]), "capture", "run", "capture.mjs",
            "--browser", str(bundle["chrome"]), "--viewport", VIEWPORT,
            "--timeout-ms", str(timeout_ms), "--json"]
    assert_no_sandbox_disable(argv)
    return argv


def run_case(bundle, name, case_dir, timeout):
    page, script, target = (case_dir / "page.html", case_dir / "capture.mjs", case_dir / "capture.png")
    for path in (page, script, target):
        if path.exists():
            raise DiagError("%s 已存在，拒绝覆盖：%s" % (name, path))
    ms = max(5000, min(45000, timeout * 1000 - 10000))
    page.write_text(PAGE_HTML, encoding="utf-8")
    script.write_text(CAPTURE_SCRIPT % (ms, json.dumps(page.as_uri()), json.dumps(str(target))),
                      encoding="utf-8")
    env, argv = V.build_env(bundle, case_dir), capture_argv(bundle, ms)
    log("%s：包内 Node + Hypit capture run（sandbox 默认，viewport %s）" % (name, VIEWPORT))
    rec = run_cmd(argv, env=env, cwd=case_dir, timeout=timeout,
                  label="bundled hypit capture run (%s)" % name)
    case = {"argv": argv, "cwd": str(case_dir), "timeout_s": timeout,
            "returncode": rec["returncode"], "timed_out": rec["timed_out"],
            "seconds": rec["seconds"], "stdout": rec["stdout"], "stderr": rec["stderr"],
            "sandbox_enabled": True, "launch_privileged_args": [], "png": None,
            "status": "failed", "error": None,
            "env": {k: env.get(k) for k in ("TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA",
                                           "LOCALAPPDATA", "PATH")}}
    if rec["timed_out"]:
        case["error"] = "超时"
    elif rec["returncode"] != 0:
        case["error"] = "退出码 %s" % rec["returncode"]
    else:
        try:
            artifact = V.require_artifact(target, case_dir)
            width, height = V.png_dimensions(artifact)
            case["png"] = {"path": str(artifact), "bytes": artifact.stat().st_size,
                           "sha256": V.sha256(artifact), "width": width, "height": height}
            if (width, height) != SIZE:
                raise V.VerifyError("PNG 尺寸 %sx%s ≠ %sx%s" % (width, height, *SIZE))
            case["status"] = "passed"
        except Exception as exc:
            case["error"] = "%s: %s" % (type(exc).__name__, exc)
    return case


def conclusion(a_ok, b_ok, acl_ready):
    if not acl_ready:
        return "未建立有效的继承 deny 对照（B 目录 ACL 未按要求处理），本试验未定位，需重跑。"
    if b_ok and not a_ok:
        return ("B(temp-protected) 通过而 A(temp-inherited) 失败：支持 temp 目录继承的 Everyone "
                "Deny DeleteSubdirectoriesAndFiles 参与默认 sandbox 下 capture 失败；"
                "不证明唯一根因，不改产品默认。")
    if b_ok and a_ok:
        return "A/B 均通过：本机未复现继承 deny 对默认 sandbox capture 的影响，未定位。"
    if a_ok and not b_ok:
        return "A 通过而 B 失败：ACL 改动自身引入失败，结果不可用于归因，需复核。"
    return "A/B 均失败：默认 sandbox 下 capture 仍不可用，根因尚未定位。"


# ---------------------------------------------------------------- 主流程
def run_diagnostic(app_root, work, timeout, report):
    bundle = resolve_bundle(app_root)
    report["bundle"] = {k: str(v) for k, v in bundle.items()}
    work = prepare_work(work, app_root)
    report["work"], report["owned_marker"] = str(work), str(work / "owned.json")
    watched = watch_paths(bundle, work)
    report["acl_watch"] = {"paths": [str(p) for p in watched],
                           "before": snapshot(watched, work, timeout, "before")}

    a_dir, b_dir = work / CASE_A, work / CASE_B
    a_dir.mkdir()
    b_dir.mkdir()
    pre = read_acls([a_dir, b_dir], work, timeout, "pre")
    report["cases"] = {name: {"dir": str(d), "acl": {
        "sddl_before": pre[norm(d)]["sddl"], "aces_before": pre[norm(d)]["aces"],
        "deny64_before": count_target_deny(pre[norm(d)]["aces"])}}
        for name, d in ((CASE_A, a_dir), (CASE_B, b_dir))}

    acl_ready = False
    try:
        assert_owned(work, b_dir)
        after_b = protect_b(b_dir, pre[norm(b_dir)], work, timeout)
        report["cases"][CASE_B]["acl"].update({
            "sddl_after": after_b.get("sddl"), "aces_after": after_b.get("aces"),
            "deny64_after": count_target_deny(after_b.get("aces") or []),
            "protected_after": after_b.get("protected"),
            "explicit_rules_only": True, "owner_preserved": True,
            "apply_verified_before_set_acl": True})
        acl_ready = True
    except DiagError as exc:
        report["setup_error"] = str(exc)
        log("B 目录 ACL 处理失败：%s" % exc)

    children = {CASE_A: make_layout(a_dir), CASE_B: make_layout(b_dir)}
    post = read_acls([a_dir, b_dir] + list(children.values()), work, timeout, "post")
    for name, case in report["cases"].items():
        acl = case["acl"]
        acl.setdefault("sddl_after", post[norm(Path(case["dir"]))]["sddl"])
        acl.setdefault("aces_after", post[norm(Path(case["dir"]))]["aces"])
        acl.setdefault("deny64_after", count_target_deny(acl["aces_after"]))
        acl["child_tmp_sddl"] = post[norm(children[name])]["sddl"]
        acl["child_deny64"] = count_target_deny(post[norm(children[name])]["aces"])
    if not acl_ready:
        report["cases"][CASE_B].update(status="setup_failed", error=report.get("setup_error"))

    for name, case_dir in ((CASE_A, a_dir), (CASE_B, b_dir)):
        if name == CASE_B and not acl_ready:
            continue
        report["cases"][name]["attempted"] = True
        try:
            case = run_case(bundle, name, case_dir, timeout)
        except Exception:
            case = {"status": "failed", "sandbox_enabled": True,
                    "error": traceback.format_exc(limit=3)}
        report["cases"][name].update(case)

    report["acl_watch"]["after"] = snapshot(watched, work, timeout, "after")
    report["package_acl_unchanged"] = report["acl_watch"]["before"] == report["acl_watch"]["after"]
    passed = [n for n, c in report["cases"].items() if c.get("status") == "passed"]
    a_ok, b_ok = CASE_A in passed, CASE_B in passed
    report["normal_capture_passed_for_cases"] = passed
    report["checks"] = {
        "acl_protected_dir_ready": acl_ready,
        "temp_inherited_capture_passed": a_ok, "temp_protected_capture_passed": b_ok,
        "package_acl_unchanged": report["package_acl_unchanged"],
        "no_sandbox_disable_flag": True, "fixtures_retained": True,
        "both_cases_attempted": all(report["cases"][n].get("attempted") for n in (CASE_A, CASE_B))}
    report["conclusion"] = conclusion(a_ok, b_ok, acl_ready)
    report["diagnostic_completed"] = acl_ready and report["checks"]["both_cases_attempted"]


def parse_args(argv):
    parser = argparse.ArgumentParser(description="包内 Chrome 默认 sandbox capture 的限域 ACL 对照诊断")
    parser.add_argument("--app-root", required=True, help="交付 onedir（含 legacy/）")
    parser.add_argument("--work", required=True, help="全新目录，必须在包外")
    parser.add_argument("--command-timeout", type=int, default=90, help="单命令超时秒数")
    args = parser.parse_args(argv)
    if args.command_timeout <= 0:
        parser.error("command-timeout 必须为正数")
    return args


def write_report(work, app_root, report):
    try:
        work, app = Path(work).resolve(), Path(app_root).resolve()
        if work.is_relative_to(app):
            raise OSError("work 在包内，拒绝写入")
        target = work / "result.json"
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        target = Path(tempfile.mkdtemp(prefix="jiuri-acl-diag-")) / "result.json"
    report["report_path"] = str(target)
    try:
        tmp = target.with_name("result.json.tmp")
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        target = Path(tempfile.mkdtemp(prefix="jiuri-acl-diag-")) / "result.json"
        report["report_path"] = str(target)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def main(argv=None):
    args = parse_args(argv)
    work, app_root = Path(args.work), Path(args.app_root)
    report = {
        "format": "jiuri.browser-acl-diagnostic@1", "started_at": now(),
        "app_root": str(app_root), "work": str(work), "command_timeout_s": args.command_timeout,
        "diagnostic_completed": False, "normal_capture_passed_for_cases": [],
        "sandbox_enabled": True, "product_default_changed": False, "hypit_full_build_verified": False,
        "cleanup_strategy": CLEANUP_STRATEGY, "cases": {}, "checks": {}, "conclusion": "",
        "scope": "包内 Chrome + 原 Hypit CLI capture run 的默认 sandbox 对照；不是产品通过，不是全盘 ACL 修复",
        "notes": ["A 不改权限；B 只改本次新建空目录：RawSecurityDescriptor 精确删一条 Everyone Deny 64，"
                  "其余 ACE 清 Inherited 位转 explicit，Set-Acl 前完成多重集差分",
                  "未使用 --no-sandbox 等特权参数；失败同样写报告", "夹具保留作为证据，不自动切换产品默认",
                  "清理只结束 V.run_cmd 追踪的子进程；不做全系统命令行匹配，不猜 PID"]}
    try:
        run_diagnostic(app_root, work, args.command_timeout, report)
    except Exception:
        report["error"] = traceback.format_exc(limit=12)
        if not report.get("conclusion"):
            report["conclusion"] = "诊断未完成，未产生可用对照（见 error）；不据此判断根因。"
    finally:
        cleanup = {"strategy": CLEANUP_STRATEGY, "kill_active_called": False,
                   "kill_active_error": None, "global_commandline_match": False,
                   "unknown_pid_stop_process": False, "residual_check": "not_performed",
                   "scope": "只结束 V.run_cmd 追踪的 Popen 进程树；不匹配命令行、不对不确定 PID 执行强制结束"}
        try:
            V.kill_active()          # 只清理自己启动并追踪的子进程
            cleanup["kill_active_called"] = True
        except Exception as exc:
            cleanup["kill_active_error"] = "%s: %s" % (type(exc).__name__, exc)
        report["cleanup"] = cleanup
        report["cleanup_strategy"] = CLEANUP_STRATEGY
        report["finished_at"] = now()
        path = write_report(work, app_root, report)
        report["report_path"] = str(path)
        print(json.dumps({"diagnostic_completed": report["diagnostic_completed"],
                          "normal_capture_passed_for_cases": report["normal_capture_passed_for_cases"],
                          "report": str(path),
                          "cleanup_strategy": CLEANUP_STRATEGY,
                          "error": (report.get("error") or "").strip().splitlines()[-1:]},
                         ensure_ascii=False))
    return 0 if report["diagnostic_completed"] and report["normal_capture_passed_for_cases"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
