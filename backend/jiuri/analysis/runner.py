# -*- coding: utf-8 -*-
"""分析器进程隔离层：用子进程跑 `rea-video decompose`，不把它的依赖并进九日。

为什么是子进程而不是 import
1. **依赖隔离**：上游要 numpy/opencv/onnxruntime（打包体积与 ABI 风险都实打实）。
   进程隔离让"九日出片"完全不依赖分析器是否装好；分析器崩了也压不垮任务 worker。
2. **升级隔离**：上游是外部代码，改字段是常态。子进程 + 标准结果适配层，让上游变化
   止步于 `adapter.py`。
3. **取消干净**：分析可能跑几分钟，取消要能杀掉整棵进程树（ffmpeg 子进程也在里面）。

P0 实测出来的三个硬约束，这里都有对应处理：

- **中文输出路径需要图像桥**。工作目录位于应用数据目录，避免随包 Python 写入
  系统临时目录时被拦截；子进程通过 Python 字节读写与 OpenCV 编解码处理中文图像路径。
- **首次运行可能下载人脸模型**（`face_detection_yunet_2023mar.onnx`，232 KB）。
  离线模式通过子进程审计钩子阻止网络请求，模型缺失时报告本地检测降级。
- **ffmpeg 必须能被上游找到**。上游 `require_tools()` 用 `shutil.which`，不认九日
  的 `tools/ffmpeg`。这里把 ffmpeg 目录前置进子进程 PATH。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..engine.ffmpeg import _kill_tree  # 复用它：Windows 上杀整棵进程树的既有实现
from ..engine.ffmpeg import find_tools

IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if IS_WIN else 0

#: 上游入口模块。走 `python -m rea_video`，不依赖 console_scripts 装没装。
#: 上游 `requires-python >=3.10`。低于这个版本的解释器一律不接（语法都不兼容）。
MIN_PYTHON = (3, 10)
UPSTREAM_MODULE = "rea_video"
#: 必需依赖：缺一个就不该假装能分析。
REQUIRED_MODULES = ("numpy", "cv2", "PIL", "yaml", "onnxruntime")
#: OCR 是可选能力（缺了只是没有字幕时间轴）。
OPTIONAL_MODULES = ("rapidocr_onnxruntime",)
#: 人脸模型（上游会自己下载到模型目录）。
FACE_MODEL_NAME = "face_detection_yunet_2023mar.onnx"
FACE_MODEL_BYTES = 232_589

_DOWNLOAD_RE = re.compile(r"downloading face model\s+(\S+)\s+->\s+(.+)")
_SHOT_RE = re.compile(r"INFO\s+(shot_\d+)\s+([\d.]+)-([\d.]+)")
_DETECTED_RE = re.compile(r"detected\s+(\d+)\s+shot")
_NETWORK_GUARD = """import sys
def deny_network(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname',
                 'socket.gethostbyaddr', 'socket.sendto'):
        raise OSError('Offline analysis: network access disabled')
sys.addaudithook(deny_network)
"""
_UNICODE_IMAGES = """from pathlib import Path
import cv2, numpy as np
original_imread = cv2.imread
original_imwrite = cv2.imwrite
def unicode_imread(filename, *args):
    name = str(filename)
    if name.isascii():
        return original_imread(filename, *args)
    try:
        return cv2.imdecode(np.frombuffer(Path(name).read_bytes(), dtype=np.uint8),
                            args[0] if args else cv2.IMREAD_COLOR)
    except (OSError, cv2.error):
        return None
def unicode_imwrite(filename, image, *args):
    name = str(filename)
    if name.isascii():
        return original_imwrite(filename, image, *args)
    try:
        ok, encoded = cv2.imencode(Path(name).suffix, image, *args)
        if ok:
            Path(name).write_bytes(encoded.tobytes())
        return bool(ok)
    except (OSError, cv2.error):
        return False
cv2.imread = unicode_imread
cv2.imwrite = unicode_imwrite
"""
_MODULE_BOOTSTRAP = """import runpy, sys
runpy.run_module(sys.argv.pop(1), run_name='__main__', alter_sys=True)
"""


class RunnerError(RuntimeError):
    def __init__(self, code: str, message: str, detail: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail


def _as_bool(value, default: bool) -> bool:
    """把表单/JSON 传来的各种写法收敛成布尔。

    不能直接用 `bool()`：`"0"`、`"false"`、`"no"` 在 Python 里都是**真**值，
    前端或 CLI 传字符串 "0" 会被理解成"开启"，属于最难查的那类错。
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("", "0", "false", "no", "off", "none", "null"):
        return False
    if text in ("1", "true", "yes", "on"):
        return True
    return default


@dataclass
class AnalysisMode:
    """本次分析开了哪些步骤。**默认全开能跑的（确定性分析），默认关需要联网/大模型的。**"""

    vlm: bool = False
    ocr: bool = True
    packaging: bool = True
    stems: bool = False
    workers: int = 3
    engine: str = "seedance2.0"
    offline_only: bool = False

    def to_dict(self) -> dict:
        return {"vlm": self.vlm, "ocr": self.ocr, "packaging": self.packaging,
                "stems": self.stems, "workers": self.workers, "engine": self.engine,
                "offline_only": self.offline_only}

    @classmethod
    def from_dict(cls, raw: dict | None) -> "AnalysisMode":
        raw = raw or {}
        vlm = _as_bool(raw.get("vlm"), False)
        offline_only = _as_bool(raw.get("offline_only"), not vlm)
        return cls(
            vlm=vlm and not offline_only,
            ocr=_as_bool(raw.get("ocr"), True),
            packaging=_as_bool(raw.get("packaging"), True),
            stems=_as_bool(raw.get("stems"), False),
            workers=max(1, min(8, int(raw.get("workers") or 3))),
            engine=str(raw.get("engine") or "seedance2.0")[:32],
            offline_only=offline_only,
        )


@dataclass
class RunnerConfig:
    """分析器运行时。所有路径都在这里显式给出，不靠"当前工作目录里刚好有"。"""

    python: str
    source_root: Path
    ffmpeg_dir: str = ""
    ffmpeg_bin: str = ""
    #: ffmpeg 能不能真的把文件写出来。None = 没测过。
    #: 这不是洁癖：本机实测项目自带的 `tools/ffmpeg/ffmpeg.exe` 在写"仓库外目录"时
    #: 被系统策略拒成 `Permission denied`（同一二进制复制到别处就正常），而上游抽帧
    #: 用的是 `-frames:v 1 <out>.jpg` —— ffmpeg 写不出图，整个分析必然崩在第一步。
    #: 与其让用户看到"分析器退出码 1"，不如在选 ffmpeg 时就测一次并把结论如实上报。
    ffmpeg_write_ok: bool | None = None
    models_dir: str = ""
    timeout: float = 1800.0
    env_extra: dict[str, str] = field(default_factory=dict)

    def env(self) -> dict[str, str]:
        env = dict(os.environ)
        # 上游用 PYTHONPATH 里的 rea_video；不装进九日环境。
        parts = [str(self.source_root)]
        if env.get("PYTHONPATH"):
            parts.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(parts)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        # 上游 require_tools() 只认 PATH。`ffmpeg_dir` 只在"选中的 ffmpeg 不在 PATH 里"
        # 时才非空 —— 系统 ffmpeg 优先，别拿随包那份去顶替一个能用的。
        if self.ffmpeg_dir:
            env["PATH"] = self.ffmpeg_dir + os.pathsep + env.get("PATH", "")
        if self.models_dir:
            env["REA_VIDEO_MODELS"] = self.models_dir
        env.update(self.env_extra)
        return env


def default_source_root() -> Path:
    """上游代码位置（按优先级）：
    1. `JIURI_REA_VIDEO_ROOT` 环境变量；
    2. 随包资源 `vendor/rea-video`（绿色包内置时）；
    3. 源码树里 development 用的 `vendor/rea-video`。
    找不到就明确不可用 —— 不做"import 试试看"的隐式回退。
    """
    env = (os.environ.get("JIURI_REA_VIDEO_ROOT") or "").strip()
    if env:
        return Path(env).expanduser()
    try:
        from .. import paths as jiuri_paths
        return jiuri_paths.resource("vendor", "rea-video")
    except Exception:
        return Path(__file__).resolve().parents[3] / "vendor" / "rea-video"


def default_models_dir(source_root: Path) -> str:
    """模型目录：随包优先（离线自足），其次用户缓存目录。"""
    env = (os.environ.get("REA_VIDEO_MODELS") or "").strip()
    if env:
        return env
    bundled = source_root / "models"
    if bundled.is_dir():
        return str(bundled)
    try:
        from .. import paths as jiuri_paths
        cache = jiuri_paths.user_data_dir() / "analysis-models"
        cache.mkdir(parents=True, exist_ok=True)
        return str(cache)
    except Exception:
        return str(Path.home() / ".cache" / "rea-video" / "models")


def _ffmpeg_write_probe(executable: str, directory: Path) -> bool:
    """跑一发最小抽帧，确认这个 ffmpeg 真能把文件写出来。

    用 jpg 而不是空跑 `-version`：上游抽帧正是 `-frames:v 1 xxx.jpg`，
    只有真写一次才能暴露"能启动但写不了盘"这种情况（本机自带 ffmpeg 就是这样）。
    """
    target = directory / "ffmpeg_probe.jpg"
    try:
        if target.exists():
            target.unlink()
    except OSError:
        pass
    try:
        subprocess.run([executable, "-v", "error", "-y", "-f", "lavfi",
                        "-i", "color=c=black:s=64x64:d=0.1", "-frames:v", "1",
                        str(target)],
                       stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
        return target.is_file() and target.stat().st_size > 0
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        try:
            target.unlink()
        except OSError:
            pass


def _probe_dir() -> Path:
    """抽帧自检用的目录：优先应用自己的数据目录，其次系统临时目录。

    两个坑都在安装版上踩过：

    1. **不能走 `_ascii_dir()`**。那条路每次调用都 `mkdtemp` 新建随机目录，它是给上游
       分析工作目录用的（必须全新）。自检只是丢一个 jpg 再删掉，复用固定目录就够。
       安装版里 `/api/v1/analyses/capability` 挂死的调用栈正是
       `pick_ffmpeg → _probe_dir → _ascii_dir → mkdtemp`。
    2. **`%TEMP%` 不一定可写**。本机实测 worker 在 `%TEMP%` 下建目录会 WinError 5
       （系统安全策略），于是 ffmpeg 写盘自检一律失败，界面就显示"分析器不可用"——
       而数据目录（`<数据目录>/tmp`）一定是可写的，分析产物本来就写在那儿。
    """
    bases: list[Path] = []
    try:
        from .. import paths as jiuri_paths
        bases.append(jiuri_paths.temp_dir())
    except Exception:  # noqa: BLE001 - 拿不到数据目录就退回系统临时目录
        pass
    bases.append(Path(tempfile.gettempdir()))
    for base in bases:
        candidate = base / "jiuri_ffmpeg_probe"
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            marker = candidate / "write_probe.txt"
            marker.write_bytes(b"ok")
            marker.unlink()
        except OSError:
            continue
        if candidate.is_dir():
            return candidate
    return Path(tempfile.gettempdir()) / "jiuri_ffmpeg_probe"


def pick_ffmpeg() -> tuple[str, bool]:
    """挑一个"能用"的 ffmpeg，返回 `(路径, 能否写文件)`。

    顺序刻意是 **系统 PATH 优先**：
    - 系统装的是完整构建（本机 9.0.1-full），随包那份是 7.1.1-essentials，功能够用；
    - 更要紧的是随包那份可能被运行环境的写入策略限制（见 `RunnerConfig.ffmpeg_write_ok`），
      系统那份在同样环境里是好的。选错会让人以为是"分析器坏了"。
    两个都不可写时返回第一个候选并标 `False`：上层据此给出明确原因，而不是硬跑到底再报退出码。
    """
    candidates: list[str] = []
    for cand in (shutil.which("ffmpeg"), find_tools()[0]):
        if cand and Path(cand).is_file():
            resolved = str(Path(cand))
            if resolved not in candidates:
                candidates.append(resolved)
    if not candidates:
        return "", False
    directory = _probe_dir()
    for cand in candidates:
        if _ffmpeg_write_probe(cand, directory):
            return cand, True
    return candidates[0], False


def bundled_python() -> Path | None:
    """随包内置的解释器：`vendor/rea-video-python/python.exe`。

    上游要 numpy / opencv / onnxruntime，这些依赖不该指望用户自己装。所以绿色包里
    带一份嵌入式 Python + 依赖，路径固定在这里；找不到就是没有（不猜）。
    """
    try:
        from .. import paths as jiuri_paths
        candidate = jiuri_paths.resource("vendor", "rea-video-python", "python.exe")
    except Exception:
        candidate = (Path(__file__).resolve().parents[3]
                     / "vendor" / "rea-video-python" / "python.exe")
    return candidate if candidate.is_file() else None


def resolve_python() -> str:
    """找出**用来跑分析器的** Python 解释器。找不到返回空串（= 分析器不可用）。

    这里有个只在打包后才暴露的坑：PyInstaller 打成 onedir 之后，`sys.executable`
    是 `jiuri-backend.exe`，不是 python。拿它去 `exe -m rea_video decompose` 必然失败，
    而且错误信息会是"分析器退出码 1"——看不出根因。所以：

    1. `JIURI_ANALYSIS_PYTHON` 显式指定优先（用户自备便携 Python 时用这个）；
    2. 随包内置的 `vendor/rea-video-python`（绿色包自足，不依赖用户环境）；
    3. 开发态（未冻结）直接用当前解释器；
    4. 打包态：找系统 PATH 里的 python / python3 / py；
    5. 都找不到 → 明确不可用，不要让调用方拿到一个假路径。
    """
    explicit = (os.environ.get("JIURI_ANALYSIS_PYTHON") or "").strip()
    if explicit and Path(explicit).is_file():
        return explicit
    bundled = bundled_python()
    if bundled is not None:
        return str(bundled)
    if not getattr(sys, "frozen", False):
        return sys.executable or "python"
    for name in ("python", "python3", "py"):
        found = shutil.which(name)
        if found:
            return found
    return ""


#: 上一次解释器探测失败的原因（给 probe_environment 用，让"用不了"能说清楚为什么）。
_last_python_error = ""


def last_python_error() -> str:
    return _last_python_error


def python_version(executable: str, timeout: float = 60.0) -> tuple[int, int] | None:
    """问子进程要它的版本。失败给 None（不猜、不用主进程版本顶替）。

    两个坑，都是打包后才暴露的：

    1. **stdin 必须切断**。冻结后的 backend 由 guardian 拉起，stdin 是 JSONL 协议管道。
       用 `capture_output=True` 时 stdin 会**被继承**，在冻结进程里 `communicate()`
       永远等不到 EOF，于是卡满 20 秒超时——实测安装版能力探测就是这么假阴性的
       （`/analyses/capability` 报"无法启动解释器"，可同一台机器上真分析跑得好好的）。
       所以照搬真分析那条路：`stdin=DEVNULL`、`stderr` 并进 `stdout`。
    2. **首次执行要容忍慢**。刚装好的 300 MB 解释器目录首次落盘执行会被杀毒软件扫，
       几秒到几十秒都有可能，所以超时给 60 秒而不是 20 秒。
    """
    global _last_python_error
    if not executable:
        _last_python_error = "没有可用的解释器路径"
        return None
    _last_python_error = ""
    try:
        out = subprocess.run([executable, "-c",
                              "import sys;print('%d.%d' % sys.version_info[:2])"],
                             stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             timeout=timeout, creationflags=CREATE_NO_WINDOW)
        text = (out.stdout or b"").decode("utf-8", "replace").strip()
        if out.returncode != 0:
            _last_python_error = "解释器退出码 %d：%s" % (out.returncode, text[:200])
            return None
        major, minor = text.split(".")
        return int(major), int(minor)
    except subprocess.TimeoutExpired:
        _last_python_error = "解释器在 %.0f 秒内没有响应" % timeout
        return None
    except OSError as exc:
        _last_python_error = "无法启动解释器：%s" % exc
        return None
    except ValueError:
        _last_python_error = "解释器返回了非预期内容"
        return None


def resolve_config(timeout: float = 1800.0, source_root: str | Path | None = None
                   ) -> RunnerConfig | None:
    """组装运行配置。返回 None = 本机没有分析器（调用方据此显示"不可用"，而不是报错）。"""
    root = Path(source_root).expanduser() if source_root else default_source_root()
    if not (root / UPSTREAM_MODULE / "__init__.py").is_file():
        return None
    interpreter = resolve_python()
    if not interpreter:
        return None
    ffmpeg_bin, writable = pick_ffmpeg()
    # 只有当选中的 ffmpeg 不在 PATH 里时才需要前置目录，否则别动用户的 PATH。
    path_ffmpeg = shutil.which("ffmpeg")
    same_as_path = bool(ffmpeg_bin and path_ffmpeg
                        and Path(ffmpeg_bin) == Path(path_ffmpeg))
    return RunnerConfig(
        python=interpreter,
        source_root=root,
        ffmpeg_dir="" if (same_as_path or not ffmpeg_bin) else str(Path(ffmpeg_bin).parent),
        ffmpeg_bin=ffmpeg_bin,
        ffmpeg_write_ok=writable,
        models_dir=default_models_dir(root),
        timeout=timeout,
    )


_UNSET = object()


def probe_environment(config=_UNSET) -> dict:
    """能力探测：给 `/api/health` 与前端"深度拆解"按钮用。

    这里不 import 上游（避免把 numpy/cv2 拉进主进程内存），只是子进程问一句
    "你能不能 import"，以及看 ffmpeg 在不在。

    `config` 用哨兵而不是 `None` 当默认值：调用方**明确**传 None 时表示"就是没有
    分析器"，此时必须如实报不可用；若默认值写成 None，再补一次 resolve_config()
    就会把"显式没有"变成"其实有"，让探测结论和调用方意图相反。
    """
    config = resolve_config() if config is _UNSET else config
    report: dict = {
        "available": False,
        "ready": False,
        # 这里的版本必须是**子进程**的版本：主进程版本跟能不能跑分析器无关，
        # 拿主进程版本充数会让人以为"Python 都没问题"，而真正的原因在别处。
        "python": "",
        # 不返回任何真实磁盘路径：前端只需要知道"配没配、从哪来"。
        # 路径是内部实现，返回出去只会增加泄漏面（日志里另有脱敏后的痕迹可查）。
        "source": "",
        "models_prepared": False,
        "missing_modules": [],
        "optional_missing": [],
        # 解释器探测失败的具体原因（超时/退出码/OSError），避免只报"用不了"查不到根因。
        "python_error": "",
        # ffmpeg 同上：给枚举（system/bundled），不给路径。
        "ffmpeg": "",
        "ffmpeg_write_ok": None,
        # 视觉模型（视频大模型）配没配：设置页填的或系统环境变量，两者取其一。
        "vlm_configured": False,
        "version": "",
        "reason": "",
    }
    if config is None:
        root = default_source_root()
        if not (root / UPSTREAM_MODULE / "__init__.py").is_file():
            report["reason"] = "未找到 rea-video 分析器（vendor/rea-video 不存在）"
        elif not resolve_python():
            report["reason"] = ("找不到可用的 Python 解释器：分析器需要独立的 Python 3.10+，"
                                "绿色包本身不带 Python")
        else:
            report["reason"] = "分析器配置不完整"
        return report
    py_version = python_version(config.python)
    report["python"] = ("%d.%d" % py_version) if py_version else ""
    if py_version is None:
        detail = last_python_error()
        report["python_error"] = detail
        report["reason"] = ("无法启动分析器用的 Python 解释器" if not detail
                            else "无法启动分析器用的 Python 解释器：" + detail)
        return report
    if py_version < MIN_PYTHON:
        report["reason"] = ("Python 版本过低：分析器需要 %d.%d+，当前 %d.%d"
                            % (MIN_PYTHON + py_version))
        return report
    report["source"] = ("env" if (os.environ.get("JIURI_REA_VIDEO_ROOT") or "").strip()
                        else "bundled")
    ffmpeg_bin = config.ffmpeg_bin or (find_tools()[0] or "")
    ffprobe_bin = shutil.which("ffprobe") or find_tools()[1]
    path_ffmpeg = shutil.which("ffmpeg")
    report["ffmpeg"] = ("system" if (ffmpeg_bin and path_ffmpeg
                                    and Path(ffmpeg_bin) == Path(path_ffmpeg))
                        else "bundled" if ffmpeg_bin else "")
    report["ffmpeg_write_ok"] = config.ffmpeg_write_ok
    # 视觉模型配没配：设置页填的（env_extra）或系统环境变量，都算配了。
    env = config.env()
    report["vlm_configured"] = bool(
        (env.get("REA_VLM_BASE_URL") or "").strip()
        and (env.get("REA_VLM_API_KEY") or "").strip()
        and (env.get("REA_VLM_MODEL") or "").strip())
    if not ffmpeg_bin or not ffprobe_bin:
        report["reason"] = "缺少 ffmpeg/ffprobe"
        return report
    if config.ffmpeg_write_ok is False:
        report["reason"] = ("ffmpeg 无法写入工作目录（被系统安全策略拦截）："
                            "分析需要先修好这一点")
        return report

    modules = list(REQUIRED_MODULES) + list(OPTIONAL_MODULES)
    # 注意是 `import importlib.util`：只写 `import importlib` 时干净子进程里
    # `importlib.util` 尚未加载，`find_spec` 会抛 AttributeError 被兜底成"全部缺失"。
    code = (
        "import importlib.util,json;"
        "missing=[m for m in %r if importlib.util.find_spec(m) is None];"
        "print(json.dumps({'missing':missing}))" % (modules,)
    )
    try:
        out = subprocess.run([config.python, "-c", code],
                             stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             timeout=30, env=config.env(), creationflags=CREATE_NO_WINDOW)
        text = (out.stdout or b"").decode("utf-8", "replace").strip()
        import json as _json
        missing = _json.loads(text)["missing"] if text else list(modules)
    except Exception as exc:
        report["reason"] = "依赖探测失败: %s" % type(exc).__name__
        return report
    report["missing_modules"] = [m for m in missing if m in REQUIRED_MODULES]
    report["optional_missing"] = [m for m in missing if m in OPTIONAL_MODULES]
    if report["missing_modules"]:
        # 缺必需依赖 = 根本跑不起来。这里**绝不能**先设 available=True：
        # 前端门禁是 `available && ffmpeg_write_ok !== false`，设成 True 会让
        # "深度拆解"按钮可点，用户点下去必然失败，而真正的原因（缺 numpy/cv2）
        # 只出现在 reason 里。available 的语义是"这台机器能跑"，不是"目录存在"。
        report["reason"] = "缺少依赖：" + "、".join(report["missing_modules"])
        return report
    report["available"] = True

    # 版本 + 模型是否已就位
    probe = (
        "import rea_video,json;"
        "print(json.dumps({'version': getattr(rea_video,'__version__','')}))"
    )
    try:
        out = subprocess.run([config.python, "-c", probe],
                             stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             timeout=40, env=config.env(), creationflags=CREATE_NO_WINDOW)
        text = (out.stdout or b"").decode("utf-8", "replace").strip()
        import json as _json
        report["version"] = _json.loads(text).get("version", "") if text else ""
    except Exception:
        report["reason"] = "无法导入 rea_video"
        return report
    if not report["version"]:
        report["reason"] = "无法导入 rea_video"
        return report

    model = Path(config.models_dir) / FACE_MODEL_NAME
    report["models_prepared"] = model.is_file() and model.stat().st_size == FACE_MODEL_BYTES
    report["ready"] = True
    if not report["models_prepared"]:
        report["reason"] = "人脸模型未预置：首次分析会联网下载（约 232 KB）"
    return report


def _ascii_dir(base: str | None = None) -> Path:
    """显式工作目录优先；默认使用 ASCII 临时目录。中文路径由子进程图像桥处理。"""
    if base:
        directory = Path(base)
        directory.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="jiuri_ana_", dir=str(directory)))
    candidates = []
    candidates.append(Path(tempfile.gettempdir()))
    candidates.append(Path(os.environ.get("SystemDrive", "C:") + "\\"))
    for cand in candidates:
        try:
            if not cand.is_dir():
                continue
            if str(cand).isascii():
                probe = Path(tempfile.mkdtemp(prefix="jiuri_ana_", dir=str(cand)))
                if str(probe).isascii():
                    return probe
                shutil.rmtree(probe, ignore_errors=True)
        except OSError:
            continue
    # 实在没有 ASCII 目录：仍然返回临时目录，由上层记降级（不能因此拒绝分析）。
    return Path(tempfile.mkdtemp(prefix="jiuri_ana_"))


@dataclass
class RunOutcome:
    exit_code: int
    elapsed: float
    breakdown: dict | None = None
    stdout_tail: str = ""
    stderr_tail: str = ""
    downloads: list[str] = field(default_factory=list)
    failed_downloads: list[str] = field(default_factory=list)
    unavailable_components: list[str] = field(default_factory=list)
    cancelled: bool = False
    timed_out: bool = False
    work_dir: Path | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and self.breakdown is not None and not self.cancelled


def build_argv(config: RunnerConfig, video_path: str, out_dir: Path,
               mode: AnalysisMode) -> list[str]:
    """构造命令行。参数是显式数组，绝不经 shell（路径里的空格/中文/引号不参与解析）。"""
    bootstrap = _NETWORK_GUARD if mode.offline_only else ""
    if not str(out_dir).isascii():
        bootstrap += _UNICODE_IMAGES
    entry = (["-c", bootstrap + _MODULE_BOOTSTRAP, UPSTREAM_MODULE] if bootstrap
             else ["-m", UPSTREAM_MODULE])
    argv = [config.python, *entry, "decompose", str(video_path), "-o", str(out_dir)]
    use_vlm = mode.vlm and not mode.offline_only
    argv += ["--vlm"] if use_vlm else ["--no-vlm"]
    if use_vlm:
        argv += ["--workers", str(mode.workers)]
    argv += ["--no-ocr"] if not mode.ocr else []
    argv += [] if mode.packaging else ["--no-packaging"]
    argv += [] if mode.stems else ["--no-stems"]
    argv += ["--engine", mode.engine]
    return argv


def run(config: RunnerConfig, video_path: str, mode: AnalysisMode,
        cancel_event: threading.Event | None = None,
        on_line=None, on_progress=None,
        timeout: float | None = None,
        work_base: str | None = None) -> RunOutcome:
    """执行一次上游分解。**不抛业务异常**：所有失败都变成 `RunOutcome` 的字段，
    让调用方决定这是"分析失败"还是"部分可用"。

    on_line(line): 每行 stdout/stderr（写入分析日志）
    on_progress(percent, message): 粗粒度进度（上游没有 progress 协议，只能按日志推断）
    """
    if not Path(video_path).is_file():
        raise RunnerError("E_ASSET_MISSING", "参考视频文件不存在", Path(video_path).name)

    if work_base is None:
        from .. import paths as jiuri_paths
        work_base = str(jiuri_paths.temp_dir() / "analysis")
    work = _ascii_dir(work_base)
    out_dir = work / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    argv = build_argv(config, str(video_path), out_dir, mode)
    limit = float(timeout or config.timeout)
    started = time.time()
    outcome = RunOutcome(exit_code=-1, elapsed=0.0, work_dir=work)

    cancel = cancel_event or threading.Event()
    _log = on_line or (lambda _m: None)
    _prog = on_progress or (lambda _p, _m: None)

    display_argv = ([config.python, "-m", UPSTREAM_MODULE, *argv[4:]]
                    if argv[1] == "-c" else argv)
    _log("[analysis] " + " ".join(display_argv))
    if mode.offline_only:
        _log("[analysis] 离线模式：分析子进程已禁用网络访问")
    try:
        proc = subprocess.Popen(
            argv, cwd=str(work), env=config.env(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, text=False,
            creationflags=(CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP) if IS_WIN else 0,
        )
    except OSError as exc:
        cleanup(work)
        raise RunnerError("E_ANALYZER_START_FAILED", "无法启动分析器进程", str(exc))

    lines: list[str] = []
    download_attempts: dict[str, Path] = {}
    state = {"shots_total": 0, "shots_done": 0}

    def pump() -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            if cancel.is_set():
                break
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not line.strip():
                continue
            if len(lines) < 4000:
                lines.append(line)
            _log(line)
            for marker, code in (("no face detector available", "FACE_MODEL_UNAVAILABLE"),
                                 ("OCR disabled", "OCR_UNAVAILABLE")):
                if marker in line and code not in outcome.unavailable_components:
                    outcome.unavailable_components.append(code)
            dl = _DOWNLOAD_RE.search(line)
            if dl:
                download_attempts[dl.group(1)] = Path(dl.group(2).strip())
            det = _DETECTED_RE.search(line)
            if det:
                state["shots_total"] = int(det.group(1))
                _prog(15.0, "已拆出 %d 个镜头" % state["shots_total"])
                continue
            shot = _SHOT_RE.search(line)
            if shot:
                state["shots_done"] += 1
                total = state["shots_total"] or 1
                pct = 15.0 + 75.0 * min(1.0, state["shots_done"] / total)
                _prog(pct, "逐镜分析 %d/%d" % (state["shots_done"], state["shots_total"] or 1))
                continue
            if "video " in line and "fps" in line:
                _prog(8.0, "读取视频信息")
            elif "packaging layer" in line:
                _prog(12.0, "分析剪辑包装层")
            elif "PROGRESS" in line or "analysis" in line:
                pass

    reader = threading.Thread(target=pump, name="rea-video-reader", daemon=True)
    reader.start()

    # 主循环：等进程、看取消、看超时
    while proc.poll() is None:
        if cancel.is_set():
            outcome.cancelled = True
            _kill_tree(proc)
            break
        if (time.time() - started) > limit:
            outcome.timed_out = True
            _kill_tree(proc)
            break
        time.sleep(0.2)

    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
    reader.join(timeout=5)

    outcome.elapsed = round(time.time() - started, 1)
    for name, downloaded in download_attempts.items():
        if not downloaded.is_absolute():
            downloaded = work / downloaded
        try:
            size = downloaded.stat().st_size
            complete = downloaded.is_file() and size > 0
            if name == FACE_MODEL_NAME:
                complete = complete and size == FACE_MODEL_BYTES
        except OSError:
            complete = False
        (outcome.downloads if complete else outcome.failed_downloads).append(name)
    outcome.exit_code = int(proc.returncode if proc.returncode is not None else -1)
    tail = lines[-60:]
    outcome.stdout_tail = "\n".join(tail)[-8000:]
    outcome.stderr_tail = ""      # 已合并进 stdout

    def _fail(exc: BaseException):
        """失败路径必须自己收拾临时目录。

        调用方（`AnalysisService`）只有在 `run()` **正常返回**时才能拿到
        `outcome.work_dir`；一旦这里抛异常，它手上的目录是 None，清理会空转。
        结果就是每次取消/超时都在 `%TEMP%` 留几十 MB 的抽帧和切片，谁也发现不了。
        """
        cleanup(work)
        raise exc

    if outcome.cancelled:
        _fail(_Cancelled())
    if outcome.timed_out:
        _fail(RunnerError("E_TIMEOUT", "分析超时（%.0f 秒）" % limit,
                          "已终止分析进程"))

    breakdown_path = out_dir / "breakdown.json"
    if breakdown_path.is_file():
        import json as _json
        try:
            with breakdown_path.open("r", encoding="utf-8") as fh:
                outcome.breakdown = _json.load(fh)
        except (OSError, ValueError) as exc:
            _fail(RunnerError("E_ANALYSIS_INVALID", "分析结果无法解析",
                              "%s: %s" % (type(exc).__name__, exc)))
    elif outcome.exit_code == 0:
        _fail(RunnerError("E_ANALYSIS_INVALID", "分析器正常退出但没有产出结果文件",
                          "breakdown.json 缺失"))
    if outcome.exit_code != 0 and outcome.breakdown is None:
        _fail(RunnerError("E_ANALYZER_FAILED",
                          "分析器退出码 %d" % outcome.exit_code,
                          outcome.stdout_tail[-1500:]))
    _prog(95.0, "整理分析结果")
    return outcome


class _Cancelled(RuntimeError):
    """内部控制流：取消不是错误，是取消。调用方转成 E_CANCELLED。"""


def cleanup(work_dir: Path | None) -> None:
    if not work_dir:
        return
    try:
        shutil.rmtree(work_dir, ignore_errors=True)
    except OSError:
        pass


def harvest(work_dir: Path, target_raw: Path) -> dict:
    """把上游产物从 ASCII 临时目录搬进正式分析目录的 `raw/`。

    只搬诊断需要的东西：`breakdown.json`、预览图、报告、包装时间轴。
    视频分片（`clips/`）与人声分离的 wav 不搬（体积大且不参与任何展示）。
    返回 `{"files": n, "bytes": n, "skipped": [...]}`。
    """
    target_raw.mkdir(parents=True, exist_ok=True)
    src = Path(work_dir) / "out"
    copied = 0
    total = 0
    skipped: list[str] = []
    if not src.is_dir():
        return {"files": 0, "bytes": 0, "skipped": ["out/ 不存在"]}
    skip_dirs = {"clips", "stems", "vlm_cache"}
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        rel = Path(root).relative_to(src)
        for name in files:
            if name.endswith((".part", ".tmp")):
                continue
            source = Path(root) / name
            dest = target_raw / rel / name
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest)
                copied += 1
                total += source.stat().st_size
            except OSError as exc:
                skipped.append("%s: %s" % (name, type(exc).__name__))
    return {"files": copied, "bytes": total, "skipped": skipped[:10]}
