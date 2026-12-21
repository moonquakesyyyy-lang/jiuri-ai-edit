# -*- coding: utf-8 -*-
"""九日AI剪辑 v2 后端包。

对外只暴露三件事：JiuriService（进程内服务）、create_app（ASGI 应用）、版本常量。
"""
from .version import API_VERSION, APP_NAME, APP_VERSION, SCHEMA_VERSION  # noqa: F401

__all__ = ["JiuriService", "create_app", "APP_NAME", "APP_VERSION", "API_VERSION",
           "SCHEMA_VERSION"]


def __getattr__(name):
    # 懒加载：import jiuri 不该顺带拉起 fastapi/uvicorn（测试与打包更轻）
    if name == "JiuriService":
        from .server import JiuriService
        return JiuriService
    if name == "create_app":
        from .api import create_app
        return create_app
    raise AttributeError(name)
