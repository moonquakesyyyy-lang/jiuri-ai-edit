# -*- coding: utf-8 -*-
"""版本与契约常量。改版本号只改这里，打包脚本/健康接口/安装包都读它。

单一版本源：`APP_VERSION` 是**唯一**的对外版本号，`BUILD_ID` 是同版本内的构建标识
（同日多次构建用序号区分）。禁止在 `TitleBar.vue`、`installer.iss`、打包脚本里
再写死版本字符串——那条老路已经让窗口标题停在 `v2.0.0 Pro` 而报告写 `v2.2.1`。
"""

APP_NAME = "九日AI剪辑"
APP_ID = "JiuriAIEdit"
APP_VERSION = "2.6.1"
#: 构建标识：日期 + 当日序号（r17 = 第 17 轮修复构建，Electron 整改轮）。发布时随产物一起登记。
#: r18 = 独立验收回修轮（确认原子性/执行快照/未知提交恢复/事件同步/凭据脱敏，含数据库 schema v2）。
#: r19 = 自动更新（从 GitHub Releases 拉新版安装包）+ 爆款复刻自动拆分镜头。
#: r20 = Hypit 主力化收尾（模板/授权/门禁打包）。
#: r21 = 第一份真正发到 GitHub Releases 的更新包（此前仓库零 Release，检查更新必 404）。
#: r22 = 修好 r21 的两个更新缺陷：404 文案会说「仓库没发过 Release」；下载按多跳重定向跟到底
#:       （r21 及更早用 redirect:'error' 只跟一跳，第二跳就报「重定向已取消」）。
#: r23 = 参考片深度拆解的上游分析器随包内置：vendor/rea-video（源码+权重）+
#:       vendor/rea-video-python（嵌入式 CPython 3.12 + numpy/opencv/onnxruntime），
#:       出厂零配置可用，不再依赖 JIURI_REA_VIDEO_ROOT 和用户自备 Python。
#: r24 = 修 r23 能力探测的假阴性：安装版里 /analyses/capability 报"无法启动解释器"，
#:       而同机真分析（同一个随包解释器）跑得好好的。探测子进程改 stdin=DEVNULL、
#:       超时 20→60 秒、失败原因写进报告；"不可用"结论只缓存 3 秒。
#: r25 = 「模型设置」补齐两类没有入口的模型：视频（视觉）大模型与配音（TTS）大模型。
#:       视觉配置直接翻译成 REA_VLM_* 灌进分析器子进程（此前只能靠系统环境变量）；
#:       配音配置写进原引擎的配音档案（domain=tts），出片时真的用它合成。
#: r26 = 「模型设置」再补第三块：视频生成大模型（出片）。这是与 r25 视觉模型**完全不同**的
#:       东西（看 vs 出），此前只能在原引擎语音参数页配。新增 Crun 聚合站协议
#:       （CreateTask + TaskInfo 轮询 + x-api-key），本地首帧图自动传 Crun 图床换公网地址
#:       （该家不收 base64）；三条角色各写一条 video 域档案。
#: r27 = 修 r26 装机实测抓到的启动窗口缺陷：原引擎启动后约 9 秒才就绪，这期间保存
#:       配音/视频设置会回 422「档案写入原引擎失败」，用户输入白填还弹错误框。
#:       档案写入改为对「尚未就绪」这类瞬态退避重试（上限 30 秒），真拒收仍当场报。
#: r28 = 修「检查视频档案」里服务商名恒为空：原引擎把显示名放在 `provider` 字段，
#:       我们只读了 `provider_name`。配音那条同款，一并改成两者都认。
#: r29 = 2.4.0：模型配置中心（自建服务商 + 显式协议 + 用途分配，浅色两栏），原引擎按用户
#:       选的协议走、私有配音腿用档案地址；流畅性（health 不再起子进程、切走页面停轮询）；
#:       原引擎冷启动（随包字节码预编译、依赖探测并行、NVENC/Agents SDK 后台预热）。
#: r56 = 2.5.1：超级剪辑工作区、生成历史、冲突恢复与升级保护。
#: r57 = 2.5.2：正式无限画布（@vue-flow/core 懒加载 + SQLite schema v24 CAS 持久化）、
#:       画布不可变运行快照执行服务（P5）与本地 AI 运维台（P6）。
#: r58 = 2.5.3：纯白冷中性极简界面重塑、首屏与切页流畅度提速、方案 2「晨曦日冕」矢量标识与高清图标、
#:       以及 4 项轻量微交互（重画箭头、横向惯性滚轮、叠帧翻书、视频原位展开与细线菜单）。
#: r59 = 2.5.4：接入自建 HTTPS 更新源与断流自动续传重试，
#:       合并按钮零样式污染修复与 Apple Liquid Glass 毛玻璃下拉面板。
#: r60 = 2.6.0：全插件化 JS 协议沙箱（25 款内置协议）与渠道/模型主从管理台、首页快速生成持久化对话流、
#:       真媒体无限画布（多结果归并/角色卡/分镜电子表格/3s-30s 自动保存/FFmpeg 截尾帧续镜）、
#:       爆款复刻商品事实锚点闸（含 6 大视频模型格式化器）以及本地成本账本与 11 类 Agent 失败复盘台。
#: r61 = 2.6.1：F1–F12 审计整改（Acorn 静态预检 + QuickJS/Wasm 沙箱、python-multipart 声明、
#:       schema v27 原子幂等认领与重启自动接管、混剪 51+ 素材排镜、SSRF 逐跳隔离与 >200MiB 流式校验、
#:       未来库版本只读拒绝、对话切换防竞态、统一测试收集与 Electron CI 打包链及 Agent 回归清零）。
BUILD_ID = "r61.audit-remediation.20261211"
#: 可选的自建 HTTPS 更新源（优先于 GitHub Releases，免令牌直连；留空则使用 UPDATE_REPO）。
UPDATE_BASE_URL = ""
#: 默认更新源：GitHub Releases 仓库（仅当 UPDATE_BASE_URL 为空时生效）。
UPDATE_REPO = "moonquakesyyyy-lang/jiuri-ai-edit"
API_VERSION = 1
SCHEMA_VERSION = 1
#: 直连模型服务商时带的 User-Agent（拉模型列表、规划调用共用）。
#: Python urllib 默认的 "Python-urllib/x.y" 会被不少网关当爬虫拒掉（initapi 直接 403）。
HTTP_USER_AGENT = "JiuriAIEdit/2 (compatible; OpenAI-API-client)"
