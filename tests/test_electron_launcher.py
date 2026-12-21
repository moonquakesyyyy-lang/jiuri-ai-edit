# -*- coding: utf-8 -*-
"""R1：用户入口 launcher 的真实编译 + 真实启动测试。

不用字符串拼接的单元测试冒充通过：这里真的用 csc 编译 launcher 和假壳，
真的启动 launcher，再由假壳把**它实际收到的 argv**写回来比对。

覆盖方案 §3.2：
- Main(string[] args) 保留参数边界（中文空格 / 引号 / 尾反斜杠 / 空参数 / 重复 / 未知）；
- --compat-mode 只被 launcher 消费，正常入口不追加 --no-sandbox；
- 缺壳 → 非零退出 + 脱敏诊断；
- 版本资源来自版本单源。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "scripts", ROOT / "backend"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import electron_launcher_build as launcher_build  # noqa: E402
from app_version import read_app_version, read_build_id  # noqa: E402

pytestmark = pytest.mark.skipif(os.name != "nt", reason="launcher 是 Windows 可执行文件")

CSC = launcher_build.DEFAULT_CSC

FAKE_SHELL = r"""
using System;
using System.IO;
using System.Text;

internal static class FakeShell
{
    private static int Main(string[] args)
    {
        string argvOut = Environment.GetEnvironmentVariable("JIURI_FAKE_ARGV_OUT");
        if (!string.IsNullOrEmpty(argvOut))
        {
            var builder = new StringBuilder();
            foreach (string arg in args)
            {
                builder.Append(arg).Append('\u0000');
            }
            File.WriteAllText(argvOut, builder.ToString(), new UTF8Encoding(false));
        }

        string envOut = Environment.GetEnvironmentVariable("JIURI_FAKE_ENV_OUT");
        if (!string.IsNullOrEmpty(envOut))
        {
            string mode = Environment.GetEnvironmentVariable("JIURI_LAUNCH_MODE") ?? "";
            string dir = Environment.GetEnvironmentVariable("JIURI_LAUNCHER_DIR") ?? "";
            File.WriteAllText(envOut, mode + "\n" + dir, new UTF8Encoding(false));
        }

        int code = 0;
        int.TryParse(Environment.GetEnvironmentVariable("JIURI_FAKE_EXIT"), out code);
        return code;
    }
}
"""


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """编译一次 launcher + 假壳，供本模块所有用例复用。"""
    if not CSC.is_file():
        pytest.skip(f"缺少 csc: {CSC}")
    work = tmp_path_factory.mktemp("launcher-build")
    app_version = read_app_version()
    build_id = read_build_id()
    record = launcher_build.compile_launcher(work, app_version, build_id)

    fake_src = work / "fake-shell.cs"
    fake_src.write_text(FAKE_SHELL, encoding="utf-8")
    fake_exe = work / launcher_build.SHELL_EXE_NAME
    proc = subprocess.run(
        [str(CSC), "/nologo", "/target:exe", "/platform:anycpu", "/codepage:65001",
         f"/out:{fake_exe}", str(fake_src)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert fake_exe.is_file()

    return {
        "dir": work,
        "launcher": Path(record["output"]),
        "record": record,
        "appVersion": app_version,
        "buildId": build_id,
    }


def run_launcher(built, args, *, env_extra=None, launcher_dir=None, timeout=60):
    """启动 launcher，返回 (exitCode, argv列表, env记录, 诊断日志文本)。"""
    work = Path(built["dir"])
    argv_out = work / f"argv-{os.getpid()}-{len(list(work.glob('argv-*')))}.bin"
    env_out = work / (argv_out.stem + ".env.txt")
    local = work / "localappdata"
    local.mkdir(exist_ok=True)

    env = dict(os.environ)
    env.pop("JIURI_DATA_DIR", None)
    env.update({
        "LOCALAPPDATA": str(local),
        "JIURI_FAKE_ARGV_OUT": str(argv_out),
        "JIURI_FAKE_ENV_OUT": str(env_out),
    })
    env.update(env_extra or {})

    launcher = Path(launcher_dir) / built["launcher"].name if launcher_dir else built["launcher"]
    proc = subprocess.run([str(launcher), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=timeout,
                          cwd=str(work))

    received = []
    if argv_out.is_file():
        raw = argv_out.read_text(encoding="utf-8")
        received = raw.split("\x00")[:-1] if raw else []
    env_record = env_out.read_text(encoding="utf-8").splitlines() if env_out.is_file() else []

    log_path = local / "JiuriAIEdit" / "logs" / "launcher.log"
    log_text = log_path.read_text(encoding="utf-8") if log_path.is_file() else ""
    return proc.returncode, received, env_record, log_text


@pytest.mark.parametrize("args", [
    ["--data-dir=C:\\中文 目录\\data"],
    ["--data-dir", "C:\\另一个 目录\\data"],
    ["a b", "c\"d", "e\\"],
    ["尾部反斜杠\\", "双反斜杠\\\\", "带引号\"的\"值"],
    [""],
    ["--unknown-flag", "--unknown=1", "--data-dir=x", "--data-dir=y"],
    ["--no-legacy", "--parent-pid=1234"],
    ["空格 里 的 中文", "--flag=值 带空格"],
])
def test_launcher_forwards_arguments_verbatim(built, args):
    code, received, _env, _log = run_launcher(built, args)
    assert code == 0
    assert received == args, f"参数边界被破坏: 期望 {args!r} 实际 {received!r}"


def test_compat_mode_is_consumed_and_flags_appended(built):
    code, received, env_record, _log = run_launcher(
        built, ["--compat-mode", "--data-dir=C:\\x y"])
    assert code == 0
    assert received == ["--data-dir=C:\\x y", "--no-sandbox", "--disable-gpu"]
    assert env_record[0] == "compat"


def test_compat_mode_flag_itself_not_forwarded(built):
    code, received, _env, _log = run_launcher(built, ["--compat-mode"])
    assert code == 0
    assert "--compat-mode" not in received
    assert received == ["--no-sandbox", "--disable-gpu"]


def test_normal_mode_never_adds_no_sandbox(built):
    code, received, env_record, _log = run_launcher(built, ["--data-dir=C:\\plain"])
    assert code == 0
    assert received == ["--data-dir=C:\\plain"]
    assert "--no-sandbox" not in received
    assert env_record[0] == "normal"


def test_launcher_dir_env_points_at_launcher_directory(built):
    _code, _received, env_record, _log = run_launcher(built, [])
    assert Path(env_record[1]).resolve() == Path(built["dir"]).resolve()


def test_child_exit_code_propagates(built):
    code, _received, _env, _log = run_launcher(built, [], env_extra={"JIURI_FAKE_EXIT": "7"})
    assert code == 7


def test_missing_shell_exits_nonzero_with_redacted_diagnostic(built, tmp_path):
    lonely = tmp_path / "lonely"
    lonely.mkdir()
    launcher = lonely / built["launcher"].name
    launcher.write_bytes(built["launcher"].read_bytes())

    code, received, _env, log_text = run_launcher(built, ["--data-dir=C:\\secret\\path"],
                                                  launcher_dir=lonely)
    assert code == 2
    assert received == []
    assert "缺少 Electron 壳" in log_text
    # 脱敏：诊断里不得出现原始 argv 内容
    assert "C:\\secret\\path" not in log_text
    assert "argCount=1" in log_text


def test_version_resource_comes_from_single_source(built):
    info = launcher_build.read_version_info(built["launcher"])
    assert info["present"] and info["readable"], info
    assert info.get("ProductVersion") == f"{built['appVersion']}+{built['buildId']}"
    assert info.get("FileVersion", "").startswith(built["appVersion"])
    assert info.get("ProductName") == "九日AI剪辑"


def test_build_record_carries_identity(built):
    record = built["record"]
    assert record["sourceSha256"]
    assert record["versionSourceSha256"]
    assert record["outputSha256"]
    assert record["outputBytes"] > 0
    assert Path(record["source"]).as_posix() == "packaging/launcher.cs"
    assert "/codepage:65001" in record["cscFlags"]


def test_version_source_is_deterministic(built):
    first = launcher_build.version_source(built["appVersion"], built["buildId"])
    second = launcher_build.version_source(built["appVersion"], built["buildId"])
    assert first == second
    assert built["buildId"] in first
    assert json.dumps(first)  # 可序列化，无隐藏字符
