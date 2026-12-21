# -*- coding: utf-8 -*-
"""导出 OpenAPI：contracts/openapi-v1.json

契约文档 contracts/api-v1.json 是人读基线；这个文件给前端工具链/类型生成用，
从真实 FastAPI 应用导出，保证「文档与实现同源」。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from jiuri.api import AppContext, create_app  # noqa: E402
from jiuri.assets import AssetStore  # noqa: E402
from jiuri.config import Settings  # noqa: E402
from jiuri.db import Database  # noqa: E402
from jiuri.tasks.manager import TaskManager  # noqa: E402


def build() -> dict:
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="jiuri-openapi-"))
    settings = Settings(tmp / "config.json")
    db = Database(tmp / "tasks.db")
    assets = AssetStore(db, settings)
    manager = TaskManager(db, settings, assets)
    app = create_app(AppContext(settings, db, assets, manager, "export-token"))
    schema = app.openapi()
    db.close()
    return schema


def main() -> int:
    schema = build()
    out = ROOT / "contracts" / "openapi-v1.json"
    out.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"exported {out} ({out.stat().st_size} bytes, {len(schema.get('paths', {}))} paths)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
