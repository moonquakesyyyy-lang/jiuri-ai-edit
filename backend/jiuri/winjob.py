# -*- coding: utf-8 -*-
"""Windows Job Object：进程一死，整棵子进程树一起被内核回收。

为什么需要：窗口关闭/进程被强杀时，Python 的 atexit 与 terminate 都可能不执行；
FFmpeg 会继续占着 CPU、显存和输出文件。把当前进程挂进 KILL_ON_JOB_CLOSE 作业对象后，
内核在最后一个句柄关闭时直接杀掉作业内所有进程，不依赖任何一方配合。

只在桌面启动器里调用（测试进程不挂），非 Windows 或 API 失败返回 False，不影响启动。
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

_handle = None


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64)]


class _BASIC_LIMIT(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BASIC_LIMIT),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def install_kill_on_close_job() -> bool:
    """把当前进程挂进「句柄关闭即杀」的作业对象。成功返回 True。"""
    global _handle
    if os.name != "nt":
        return False
    if _handle is not None:
        return True
    try:
        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.GetCurrentProcess.restype = wintypes.HANDLE

        handle = k32.CreateJobObjectW(None, None)
        if not handle:
            return False
        info = _EXTENDED_LIMIT()
        info.BasicLimitInformation.LimitFlags = KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                           ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(handle)
            return False
        if not k32.AssignProcessToJobObject(handle, k32.GetCurrentProcess()):
            # 已在别的作业里且不允许嵌套时，这里会失败——回收退化为常规清理，不阻断启动
            k32.CloseHandle(handle)
            return False
        _handle = handle
        return True
    except Exception:
        return False


def job_active() -> bool:
    return _handle is not None
