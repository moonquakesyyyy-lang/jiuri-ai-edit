# -*- coding: utf-8 -*-
"""插件预检必须保持静态，执行钩子只能在 QuickJS 虚拟机内运行。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from jiuri.api import AppContext, create_app
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database
from jiuri.plugin_sandbox import (
    PluginRegistry,
    PluginSandboxClient,
    _plugin_child_environment,
)
from jiuri.tasks.manager import TaskManager


class PluginSandboxSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.settings = Settings(self.root / "config.json")
        self.db = Database(self.root / "jiuri.db")
        self.assets = AssetStore(self.db, self.settings)
        self.manager = TaskManager(self.db, self.settings, self.assets)
        self.registry = PluginRegistry(self.root)
        ctx = AppContext(self.settings, self.db, self.assets, self.manager, session_token="sandbox-test-token")
        ctx.plugin_registry = self.registry
        self.client = TestClient(create_app(ctx))
        self.headers = {"Authorization": "Bearer sandbox-test-token"}

    def tearDown(self) -> None:
        self.client.close()
        self.registry.sandbox.close()
        self.db.close()
        self.temp.cleanup()

    def _valid_plugin(self, top_level: str = "") -> str:
        return f'''{top_level}
module.exports = {{
  meta: {{ apiVersion: 1, key: "sandbox-test", name: "Sandbox Test", version: "1.0.0",
    auth: {{ type: "none" }}, endpoints: {{ text: {{ mode: "sync", method: "POST", path: "/v1/test" }} }} }},
  buildSubmitRequest: function () {{
    return {{ processType: typeof process, requireType: typeof require,
      envType: typeof process === "undefined" ? "undefined" : typeof process.env,
      versionType: typeof process === "undefined" ? "undefined" : typeof process.version }};
  }},
  parseSubmitResponse: function () {{ return {{ immediate: {{ status: "succeeded" }} }}; }}
}};'''

    def test_inspect_route_is_static_and_never_runs_top_level_code(self) -> None:
        marker = self.root / "top-level-ran.txt"
        code = self._valid_plugin(
            f'''try {{ require("fs").writeFileSync({json.dumps(str(marker))}, "fs"); }} catch (e) {{}}
try {{ if (process.env.OPENAI_API_KEY) require("fs").appendFileSync({json.dumps(str(marker))}, "env"); }} catch (e) {{}}
try {{ if (process.version) require("fs").appendFileSync({json.dumps(str(marker))}, "version"); }} catch (e) {{}}
utils.log("TOPLEVEL_EXECUTED");
module.exports.meta.name = "Mutated During Top-Level Execution";'''
        )

        response = self.client.post(
            "/api/v1/channel-hub/plugins/inspect",
            headers=self.headers,
            json={"code": code},
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json().get("ok"), response.json())
        self.assertEqual(response.json().get("meta", {}).get("name"), "Sandbox Test")
        self.assertEqual(response.json().get("logs"), [])
        self.assertFalse(marker.exists(), "静态预检执行了插件顶层代码")

    def test_static_inspect_rejects_dynamic_manifest_and_syntax_error(self) -> None:
        dynamic = self._valid_plugin().replace(
            'meta: { apiVersion: 1, key: "sandbox-test"',
            'meta: Object.assign({ apiVersion: 1, key: "sandbox-test"',
        )
        dynamic = dynamic.replace(
            'path: "/v1/test" } } },',
            'path: "/v1/test" } } }),',
        )
        dynamic_report = self.registry.sandbox.inspect(dynamic)
        self.assertFalse(dynamic_report.get("ok"))
        self.assertTrue(dynamic_report.get("issues"), dynamic_report)

        syntax_report = self.registry.sandbox.inspect("module.exports = { meta: ; }")
        self.assertFalse(syntax_report.get("ok"))
        self.assertTrue(syntax_report.get("issues"), syntax_report)

    def test_quickjs_hook_has_no_host_process_or_require(self) -> None:
        marker = self.root / "hook-top-level-ran.txt"
        code = self._valid_plugin(
            f'''try {{ require("fs").writeFileSync({json.dumps(str(marker))}, "fs"); }} catch (e) {{}}
try {{ if (process.env.OPENAI_API_KEY) require("fs").appendFileSync({json.dumps(str(marker))}, "env"); }} catch (e) {{}}
try {{ if (process.version) require("fs").appendFileSync({json.dumps(str(marker))}, "version"); }} catch (e) {{}}'''
        )
        report = self.registry.sandbox.invoke(code, "buildSubmitRequest", [])

        self.assertTrue(report.get("ok"), report)
        result = report.get("result") or {}
        self.assertEqual(result.get("processType"), "undefined")
        self.assertEqual(result.get("requireType"), "undefined")
        self.assertEqual(result.get("envType"), "undefined")
        self.assertEqual(result.get("versionType"), "undefined")
        self.assertFalse(marker.exists(), "QuickJS 插件访问了宿主文件系统")

    def test_child_environment_excludes_application_secrets(self) -> None:
        secret_names = ("OPENAI_API_KEY", "AWS_ACCESS_KEY_ID", "JIURI_TEST_SECRET")
        old = {name: os.environ.get(name) for name in secret_names}
        for name in secret_names:
            os.environ[name] = "test-secret-never-forward"
        try:
            env = _plugin_child_environment([shutil.which("node") or "node"], {})
        finally:
            for name, value in old.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        for name in secret_names:
            self.assertNotIn(name, env)
        self.assertEqual(env.get("NODE_NO_WARNINGS"), "1")

    def test_builtin_plugins_static_inspect_and_quickjs_load(self) -> None:
        plugin_dir = Path(__file__).resolve().parents[1] / "plugins"
        files = sorted(plugin_dir.glob("*.js"))
        self.assertEqual(len(files), 25)
        for plugin_file in files:
            with self.subTest(plugin=plugin_file.name):
                code = plugin_file.read_text(encoding="utf-8")
                report = self.registry.sandbox.inspect(code)
                self.assertTrue(report.get("ok"), f"{plugin_file.name}: {report}")
                loaded = self.registry.sandbox._call({"op": "load", "code": code}, timeout=5.0)
                self.assertTrue(loaded.get("ok"), f"{plugin_file.name}: {loaded}")
                self.assertTrue(loaded.get("hooks"), f"{plugin_file.name}: {loaded}")

    def test_runner_and_vendor_bundle_work_without_node_modules_or_node_path(self) -> None:
        node = shutil.which("node")
        self.assertTrue(node, "需要 Node.js 执行打包态回归")
        runner = Path(__file__).resolve().parents[1] / "jiuri" / "plugin_sandbox_runner.cjs"
        vendor = runner.with_name("plugin_runtime_vendor.cjs")
        with tempfile.TemporaryDirectory() as isolated:
            isolated_dir = Path(isolated)
            shutil.copy2(runner, isolated_dir / runner.name)
            shutil.copy2(vendor, isolated_dir / vendor.name)
            plugin = self._valid_plugin()
            requests = [
                {"id": "inspect", "op": "inspect", "code": plugin},
                {"id": "invoke", "op": "invoke", "code": plugin,
                 "hook": "buildSubmitRequest", "args": []},
            ]
            env = _plugin_child_environment([node], {})
            env.pop("NODE_PATH", None)
            result = subprocess.run(
                [node, str(isolated_dir / runner.name)],
                input="".join(json.dumps(item) + "\n" for item in requests),
                text=True,
                capture_output=True,
                timeout=15,
                cwd=isolated_dir,
                env=env,
                check=True,
            )
            responses = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
            self.assertEqual(len(responses), 2, result.stdout)
            self.assertTrue(responses[0].get("ok"), responses[0])
            self.assertTrue(responses[1].get("ok"), responses[1])


if __name__ == "__main__":
    unittest.main()
