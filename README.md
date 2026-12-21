# 九日AI剪辑（Jiuri AI Edit）

> Windows 本地 AI 视频批量混剪、逐镜复刻与无限画布创作桌面客户端（当前版本：`v2.6.1`）。

基于 **Python / FastAPI** 本地引擎 + **Vue 3 / TypeScript** 前端 + **Electron / pywebview** 桌面壳构建，聚焦本地优先的视频剪辑与多模型 Agent 协作流程。

---

## 核心特性

- **批量混剪**：导入素材 → 配置剪辑策略 → 提交任务 → 实时进度追踪 → 生成成片 → 打开输出目录（支持多素材排镜）。
- **逐镜复刻**：导入参考视频与素材 → 自动/手动编辑分镜映射 → 商品事实锚点校验 → 提交任务生成视频。
- **无限画布与多节点任务流**：基于 `@vue-flow/core` 的真媒体无限画布，支持角色卡、分镜表格、多结果归并、FFmpeg 截尾帧续镜、SQLite CAS 持久化及不可变运行快照。
- **插件化多模型协议与渠道管理**：内置 JS 协议沙箱（Acorn 静态预检 + QuickJS/Wasm 沙箱），支持自定义服务商、显式协议与按用途分配（对话 / 视觉 / 配音 / 视频生成）。
- **本地优先与安全通信**：
  - 后端仅监听 `127.0.0.1` 动态端口，统一前缀 `/api/v1`。
  - 所有 `/api/*` 请求均携带 `Authorization: Bearer <sessionToken>` 会话令牌。
  - SSE 实时事件流支持 `after_seq` 断点续订与缺口 `resync`。
  - SSRF 逐跳隔离、大文件流式校验、凭据脱敏与数据库未来版本只读保护。

---

## 目录结构

| 目录 | 说明 |
|---|---|
| `backend/` | Python 剪辑引擎（`jiuri` 包）、本地 FastAPI + SSE 服务、任务控制器、SQLite 持久化与协议沙箱 |
| `frontend/` | Vue 3 + TypeScript + Vite + Pinia 前端界面与组件单测 |
| `desktop/` | Electron 薄壳（`desktop/electron/`）与 pywebview 启动器及原生桥 |
| `contracts/` | `api-v1.json` 通信契约与导出的 `openapi-v1.json` |
| `packaging/` | PyInstaller spec、Inno Setup 安装脚本、`WebView2` 元信息与第三方开源许可声明（`packaging/LICENSES/`） |
| `scripts/` | 开发运行、FFmpeg / WebView2 获取、打包构建、契约导出与发布校验脚本 |
| `tests/` | 后端单元与集成测试 |
| `.github/workflows/` | Windows 自动构建与 Release 发布流水线 |

---

## 环境要求

- **操作系统**：Windows 10 / 11（x64）
- **Python**：3.12+
- **Node.js**：20+（推荐配合 pnpm 9+ 或 npm）
- **FFmpeg**：运行测试和视频剪辑必需；可通过脚本下载并校验固定版本，或自行加入系统 `PATH`。

---

## 快速开始

### 1. 安装依赖

```powershell
# Python 后端与测试依赖
python -m pip install -r requirements-dev.txt

# 前端依赖
cd frontend
npm install   # 或 pnpm install
cd ..

# Electron 桌面壳依赖（如使用 Electron 模式）
cd desktop/electron
npm install
cd ..\..
```

### 2. 获取 FFmpeg（推荐）

```powershell
# 固定版本并执行 SHA-256 校验，输出至 tools/ffmpeg
pwsh -File scripts/fetch_ffmpeg.ps1
```

### 3. 运行方式

```powershell
# 方式一：仅启动后端服务 + 浏览器调试
$env:PYTHONPATH = "backend"
python -m jiuri --port 8760 --no-auth --print-bootstrap
# 浏览器打开 http://127.0.0.1:8760/

# 方式二：启动 pywebview 桌面壳
python desktop/main.py

# 方式三：启动 Electron 桌面壳（先构建 frontend/dist）
cd desktop/electron
npm start

# 方式四：一体化开发脚本（后端 + 前端 dev server + 桌面壳）
pwsh -File scripts/run_dev.ps1
```

---

## 测试

```powershell
# 后端与集成测试（需要可用 FFmpeg）
python -m pytest tests -q

# 前端单元测试与构建
cd frontend
npm test -- --run
npm run build
cd ..

# Electron 壳测试
cd desktop/electron
npm test
cd ..\..

# 冒烟检查（健康检查 / 鉴权 / 启动链路）
pwsh -File scripts/smoke_test.ps1
```

---

## 打包与离线依赖说明

```powershell
# 如需构建带离线 WebView2 运行时的安装包，请先按需拉取（不随源码仓库分发）：
python scripts/fetch_webview2_runtime.py

# 构建 Electron 候选包与安装器（详见 .github/workflows/build-release.yml）
pwsh -File scripts/build_electron_candidate.ps1 -Python python
```

> 说明：由于 GitHub 单文件大小限制，约 205 MB 的 `MicrosoftEdgeWebView2RuntimeInstallerX64.exe` 未包含在本仓库中；请运行 `scripts/fetch_webview2_runtime.py` 按 `packaging/redist/WebView2/webview2.json` 校验下载。

---

## 数据存储位置

| 内容 | 默认路径 |
|---|---|
| 用户配置 | `%LOCALAPPDATA%\JiuriAIEdit\config.json` |
| 任务数据库 | `%LOCALAPPDATA%\JiuriAIEdit\tasks.db` |
| 日志目录 | `%LOCALAPPDATA%\JiuriAIEdit\logs\` |
| 临时工作目录 | `%LOCALAPPDATA%\JiuriAIEdit\work\` |
| 绿色版数据 | 程序目录旁 `data\`（存在 `portable.flag` 时） |
| 默认成片输出 | `%USERPROFILE%\Videos\九日AI剪辑输出` |

安装或卸载应用不会删除用户素材与已导出的视频文件。

---

## 开源协议

本项目基于 [Apache License 2.0](LICENSE) 开源。

第三方依赖与组件的许可声明详见 [packaging/LICENSES/](packaging/LICENSES/)。
