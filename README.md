# 九日AI剪辑（Jiuri AI Edit）

> Windows 本地优先的 AI 视频批量混剪、逐镜复刻、无限画布与多模态 Agent 创作桌面客户端（当前版本：`v2.6.1`）。

基于 **Python / FastAPI** 本地引擎 + **Vue 3 / TypeScript / Pinia** 前端 + **Electron / pywebview** 双形态桌面壳构建。素材、任务库、剪辑方案、配置与成片默认全部留存在本机，通过插件化协议对接多种对话、视觉、生图、配音与视频生成模型，覆盖从「灵感与脚本 → 素材整理与拆解 → 分镜编排与生成 → 剪辑合成与质检 → 复盘运维」的完整创作闭环。

## 功能全景速览

| 模块 | 核心能力 |
|---|---|
| 首页快速生成与 Agent 工作台 | 统一创作输入台、持久化对话与生成流、六大场景入口、联网调研与知识库、方案确认机制 |
| 批量混剪（Batch Remix） | 多素材排镜（51+ 素材）、画幅/时长/节奏策略、音频后期与字幕、服务端校验、批量出片与派生 |
| 参考片拆解与逐镜复刻 | 自动拆镜与节奏分析、逐镜映射编辑、商品事实锚点闸、6 大视频模型提示词格式化器、费用确认 |
| 真媒体无限画布 | `@vue-flow/core` 节点画布、角色卡、分镜表格、多结果归并、FFmpeg 截尾帧续镜、CAS 持久化 |
| 短剧 / 口播 / 精剪套件 | 剧本分镜与 T2V/I2V、分段 TTS 试听采纳、字幕转写与停顿/重复句组按句精剪 |
| 渠道—模型—协议中心 | 渠道/模型解耦、JS 协议沙箱（Acorn + QuickJS/Wasm + Node）、内置 25 款协议插件 |
| 素材库与任务监控 | 素材指纹去重与质检、项目空间与草稿恢复、分类并发队列、实时日志、重启幂等自动接管 |
| 本地成本账本与运维台 | 单机健康与提交监控、预估成本与 Token 汇总、11 类 Agent 失败分类复盘 |
| 桌面壳、安全与更新 | Electron / pywebview、回环鉴权 + SSE 断点续订、SSRF 逐跳隔离、断流续传更新与自动回滚 |

---

## 核心功能详解

### 1. 首页快速生成与 AI Agent 创作工作台

- **统一创作输入台与持久化生成流**：支持文本、图片、视频、音频等多模态参考直出，生成记录与会话历史持久化保存；支持将满意的生成结果一键发送至无限画布继续编排。
- **六大创作场景入口**：内置「自由创作」「批量混剪」「参考片复刻」「短剧/漫剧」「口播配音」「真人精剪」场景引导，自动梳理所需素材、参数与接入条件。
- **项目知识库与联网调研**：Agent 可读取本地素材目录与项目知识资料，按需执行联网资料调研，输出可编辑的剪辑方案与运行变更记录。
- **安全确认与并发隔离**：涉及正式出片或付费生成动作前需经过显式确认；支持多会话切换防竞态、草稿自动保存与异常中断后的状态恢复。

### 2. 批量混剪（Batch Remix）

- **本地完整闭环**：导入素材目录 → 选择片段策略、画幅比例（竖屏/横屏等）、目标时长与节奏 → 配置音频后期与字幕 → 提交任务前完成服务端镜头表校验 → 实时查看 SSE 进度与日志 → 成片质检与一键打开输出目录。
- **大规模排镜与去重**：支持 51+ 素材组合排镜，避免多条输出字节完全相同或单调重复。
- **部分混剪与结果派生**：支持基于已有结果或方案进行局部派生生成，方便快速迭代多版本成片。

### 3. 参考片深度拆解与逐镜复刻（Replicate）

- **自动拆解与逐镜映射**：导入参考视频后自动拆分镜头与节奏结构，提供内置参考片播放器与逐镜映射编辑器，可将每个镜头替换为自有素材区间，或交由视频模型逐镜重生成。
- **商品事实锚点闸（Product Fact Guard）**：从商品资料中提取标准化「商品事实卡」（商品名、品牌、价格规格、卖点、背书依据、自定义禁用词），通过确定性规则自动校验脚本与提示词中的三类风险：
  - **原片第三方品牌残留**（高危）
  - **平台广告法与电商违禁极限词**（高危，附改写建议）
  - **无事实卡依据的夸大背书/数据**（如未登记依据的临床测试、专利、第三方检测、销量口径等，中危提醒）
  - 自动输出合规评分与问题定位，避免复刻时带入错误品牌或违规话术。
- **6 大视频模型提示词格式化器**：纯代码层将商品事实卡与单镜脚本按目标模型风格确定性拼装为结构化提示词、反向提示词与推荐参数，内置：
  - **豆包 Seedance**（分镜节拍 + 主体动作 + 自然中文描述）
  - **可灵 Kling**（主体锁定 + 精准运镜 + 光影质感）
  - **OpenAI Sora**（电影级连贯镜头叙事 + 物理光影与声音氛围）
  - **Google Veo**（电影构图 + 镜头运动 + 同期声场）
  - **海螺 MiniMax**（强主体表现 + 动态细节 + 情绪氛围）
  - **通义万相 Wan**（结构化主客体 + 场景光线 + 时长节奏）
- **向导式复刻与费用确认**：提供「参考片 → 模板 → 素材 → 替换 → 预览 → 成片」分步向导，并在调用付费视频生成前展示费用提示与归属核对。

### 4. 真媒体无限画布与多节点任务流（Creation Canvas）

- **懒加载节点画布**：基于 `@vue-flow/core` 构建，支持在画布上自由摆放与连接文本、图片、视频、音频等多媒体节点，并提供属性检查器（Inspector）实时编辑参数。
- **创作专用工作流组件**：支持**角色卡**管理、**分镜电子表格**（`StoryboardSheetDialog`）批量编辑、多结果归并展示，以及基于 FFmpeg 的**截尾帧续镜**，衔接长镜头一致性。
- **可靠持久化与快照执行**：支持 3s–30s 自动保存，底层采用 SQLite **CAS（Compare-And-Swap）** 并发安全持久化；每次运行生成**不可变运行快照**，避免编辑画布干扰正在执行的任务。

### 5. 短剧/漫剧、口播配音与字幕按句精剪套件

- **短剧 / 漫剧工作区**：支持剧本、角色、场景与分镜草稿管理；每个镜头可绑定原素材视频区间、文生视频（T2V）、关键帧生成与独立采纳、关键帧图生视频（I2V），并一键转为剪辑方案合成预览成片。
- **口播与配音工作区**：支持口播文稿编辑与分段、调用 TTS 模型生成与状态恢复、分段音轨在线试听与逐段采纳，最终将音频与字幕合成至视频并同步导出 MP4 与 SRT。
- **字幕与按句精剪工作区**：支持字幕导入与自动转写、停顿/口误/重复句组识别与质量区间检查，提供语义预剪与按句剪辑编辑，核对删减后同步导出成片与字幕。

### 6. 渠道—模型—协议插件化管理中心（Channel Hub & JS Sandbox）

- **渠道与模型双层解耦**：
  - **渠道（Channel）** 仅管理连接地址、鉴权凭证、自定义请求头与并发限流。
  - **模型（Model）** 归属渠道，独立声明能力类型（`text` / `image` / `video` / `audio` / `agent`）、绑定协议插件与版本、能力参数及可选计费规则。
  - 支持一键拉取上游模型列表、按用途分配（对话 / 视觉 / 配音 / 生图 / 视频生成）与带脱敏 HTTP 追踪的连接测试。
- **JS 协议插件沙箱（`apiVersion: 1`）**：支持加载内置插件及用户上传自定义 `.js` 协议插件，提供版本号管理与启停控制；执行前通过 **Acorn 静态预检**，运行时采用 **QuickJS/Wasm 与零权限 Node `vm` 沙箱**，并实施严格超时与崩溃自动重建。
- **内置 25 款协议插件**：开箱覆盖主流大模型与音视频生成生态：
  - **对话 / 多模态**：`openai`、`anthropic`、`google`、`vertex-ai`、`xai`、`incho`
  - **图像生成**：`openai-image`、`openai-chat-image`、`doubao-image`、`alibaba-image`、`agnes-image`
  - **视频生成**：`sora`、`kling`、`hailuo`、`vidu`、`jimeng`、`doubao-video`、`alibaba-video`、`agnes-video`、`crun-video`、`new-api-video`
  - **语音 / 音乐 / 歌词**：`doubao-audio`、`crun-tts`、`sunoapi-music`、`sunoapi-lyrics`
- **技能目录（Skill Catalog）**：支持版本化文本技能/提示词指导的维护、显式激活与不可变运行绑定。

### 7. 素材库、项目空间与任务监控中心

- **素材库管理**：批量导入本地视频/音频/图片，自动计算媒体指纹去重、执行素材质量检测，支持缩略图叠帧预览与签名流媒体播放。
- **项目空间与草稿恢复**：按项目组织创作上下文、历史记录与工作区草稿，支持空间迁移、冻结备份与异常退出后的草稿恢复。
- **任务队列与监控中心**：支持按任务类别控制并发、实时查看任务详情与日志、执行成片质量检查（`OutputQualityCheck`）、历史清理与失败重试；数据库采用原子幂等认领，客户端重启后自动接管未完成任务。

### 8. 本地成本账本与 AI 运维复盘台（Local Ops）

- **单机运行总览**：集中展示应用/API/数据库 Schema 版本、健康状态、各状态任务统计（含中断任务）、待确认操作与上游 `submit_unknown` 未知提交数量。
- **成本账本与用量汇总**：按模型/渠道聚合插件直出生成的预估成本账本与状态分布；Token 统计严格基于本地账本实际记录汇总，不虚构推算。
- **11 类 Agent 失败分类学**：内置标准失败标签，用于复盘 Prompt、工具描述与模型稳定性：
  `误解意图`、`过度追问`、`漏问关键信息`、`选错工具`、`参数错误`、`画布布局凌乱`、`无效循环耗费`、`虚构商品/素材事实`、`模型拒答/审核拦截`、`上游超时/状态未知`、`本地环境/依赖故障`。

### 9. 桌面体验、安全通信与自动更新架构

- **双形态桌面壳**：提供 **Electron 薄壳**（`desktop/electron/`）与 **pywebview**（`desktop/`）两种桌面运行方式，支持无边框窗口、原生文件对话框、原生拖放及安装包 / 绿色版（`portable.flag`）。
- **本地优先安全通信**：
  - 后端仅监听 `127.0.0.1` 动态端口，接口统一前缀 `/api/v1`。
  - 所有 `/api/*` 请求均校验 `Authorization: Bearer <sessionToken>` 会话令牌；成片与素材预览通过签名 URL + HTTP Range 读取通道，避免本地 `file://` 黑屏与越权访问。
  - SSE 实时事件流具备单任务严格递增 `seq`、`after_seq` 断点续订与缓存缺口 `resync`。
  - **网络与数据防线**：协议插件请求逐跳 SSRF 隔离、仅同源注入密钥与自定义请求头、>200 MiB 下载流式校验、全链路凭据脱敏、数据库未来 Schema 版本只读拒绝保护。
- **自动更新与升级保护**：支持 GitHub Releases 与可选自建 HTTPS 更新源（`UPDATE_BASE_URL`），具备多跳重定向安全校验、断流自动退避 `Range` 续传、SHA-256 哈希核验、升级前用户数据自动备份及异常回滚目录保护。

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
