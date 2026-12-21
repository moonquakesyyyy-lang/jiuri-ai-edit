九日AI剪辑 v2.2.1 · 首次运行说明（原功能完整随包版）
=====================================================

一、这个包里有什
  九日AI剪辑.exe                        v2 桌面外壳（PyInstaller onedir）
  legacy\runtime\python\python.exe      原引擎运行时（Python 3.12.10 + 全量依赖）
  legacy\app\src\                       原引擎源码（web_server 3.2.19 + bch_* 全链路 + 原 Web 工作台）
  legacy\app\desktop\                   原桌面源码
  legacy\vendor\hypit\                  Hypit Node 引擎（node.exe v22.18.0 + CLI 0.3.1 + node_modules）
  legacy\vendor\hypit\browser\          Chrome for Testing 156 无头浏览器（Hypit 渲染用，随包，不查本机 Chrome）
  legacy\runtime\kino\                  Kino 混剪声运行时（kinocut 1.15.3）
  legacy\tools\ffmpeg\                  FFmpeg / ffprobe（含同目录 DLL，随包）
  legacy\config.ini                     包内只读配置（node/cli/candidate_catalog 全部指向包内）
  redist\WebView2\                      微软官方 WebView2 离线运行时安装器（约 205 MB，界面依赖，随包）

  全部依赖都在本目录内。不需要安装旧版九日AI剪辑，不需要本机 Node/Python/FFmpeg/Chrome，
  也不会读 D:\新\ 之类的开发目录（源码内相关默认值已在构建时清除）。

  界面依赖 WebView2：Win11 与多数 Win10 自带；没有时安装器会用上面那份随包离线运行时自动装好，
  全程不联网。绿色版用户若系统缺它，双击目录里的“安装WebView2运行时.cmd”即可（同样不联网）。
  本包不含 250 MB+ 的 Fixed Version 运行时，也不要求你手工去微软网站下载。

二、安装和长路径（重要）
  · 优先使用采用完整 payload 策略的新安装器：自动用随包 Node 解包全部 Hypit/Kino，
    默认放在当前用户目录的短目录 J2（优先使用已有短路径别名），不要求修改注册表。
  · 安装前会校验目录可写、文件/目录长度与剩余空间；路径不合适时请选择更短的专用目录。
  · 不要覆盖已有的非空非托管目录。关闭程序后再升级；旧目录以 .rollback-随机值 保留。
  · 解包时逐文件验证 SHA256，并再次从磁盘读取验证文件数和哈希；不删除依赖来缩包。
  · 卸载保留用户数据、修改过的文件、未知文件及回滚目录，不代表磁盘上所有内容都会清空。
  · 绿色 ZIP 仍受解压工具和目标目录长度影响；不要用资源管理器解到深层文件夹。
    7-Zip/Bandizip 的长路径支持也不等于全部运行时都支持长路径。
  · 当前包 Hypit 最深相对路径实测 225 字符，程序根目录需保持很短；安装器按实际清单预检。
  · 构建期已做“搬移到其它目录后仍能导入”的门禁（Python 与 Kino 各自验证），
    但换目录可用不等于每台机器的杀软/权限都相同。
  · 检查环境.cmd 只是组件版本探测，不等价于逐文件完整性或完整功能验收。

三、启动
  1) 双击 检查环境.cmd（可选，但建议首次执行）
  2) 双击 九日AI剪辑.exe
  3) 原引擎在后台自动拉起（首次约 20 秒，包含 NVENC 实探），就绪后左侧 12 个入口全部可用
  4) 用户数据在 %LOCALAPPDATA%\JiuriAIEdit\legacy，卸载不会删除素材与输出
     受管 Hypit 项目与素材/输出默认落在用户数据目录下，不写安装目录

  界面（v2 原生，正常业务流程不经过 iframe）：
    完整工作台      21 个业务模块的统一入口，参数表单由后端 schema 自动生成
    基础批量混剪    批量混剪专用流程
    逐镜复刻        参考视频 + 分镜映射
    Agent 智能规划  自然语言 → 出片方案
    Agent 工作台    规划 / 运行时 / 技能 / 编排工具
    音视频工具      素材库、图像生成、语音转写、视频生成、技能（5 个页签）
    引擎任务        原引擎任务列表、日志、取消
    混剪任务        v2 任务监控
    素材中心        素材登记与预览
    配置存储        4 个 store 的读写、版本历史、冲突二选一
    Hypit 工程      五步门禁：preflight → approve → submit → observe → sync-local
    模型与系统设置  AI 供应商、密钥、系统项

  原版 Web UI 仅作兜底，入口在设置页深处，不在主导航。
  详细用法见随包 docs/使用说明.md（仓库内 docs/使用说明.md）。

四、还需要你自己准备的东西（不是包的问题）
  · AI 供应商密钥/额度：AI 聊天、Agent 规划、TTS/ASR、AI 生图、Hypit 成片都需要
  · Hypit 首次使用需在界面里初始化一次受管项目（[Hypit] project/runtime 由服务端派生）
  · 外部云模型调用未随包内置，本包只保证本地引擎与依赖自足

五、出问题看哪里
  %LOCALAPPDATA%\JiuriAIEdit\logs\desktop.log                 v2 外壳日志
  %LOCALAPPDATA%\JiuriAIEdit\legacy\logs\legacy-service.log   原引擎日志
  %LOCALAPPDATA%\JiuriAIEdit\legacy\engine-config.ini         实际生效配置（包内 config.ini 每次启动派生）
