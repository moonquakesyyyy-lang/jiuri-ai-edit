# 第三方组件与许可说明

本程序随包分发以下第三方组件。分发前请核对各自许可条款；本文件不替代原始许可文本。

| 组件 | 版本 | 许可 | 用途 | 备注 |
|---|---|---|---|---|
| FFmpeg / ffprobe | 7.1.1 essentials_build (gyan.dev) | GPL-3.0-or-later | 视频解码、剪辑、编码 | 随包附 `FFMPEG-LICENSE.txt` 与 `SOURCE.txt`（含来源与 SHA256） |
| Python | 3.12.x | PSF License | 运行时 | PyInstaller 打包 |
| FastAPI | 0.141.1 | MIT | 本地 HTTP 接口 | |
| Uvicorn | 0.53.0 | BSD-3-Clause | ASGI 服务器 | |
| Pydantic | 2.13.5 | MIT | 请求校验 | |
| smolagents | 1.26.0 | Apache-2.0 | Agent 工具调用循环 | 原文见 `smolagents-LICENSE` |
| ddgs | 9.16.1 | MIT | 公共网页搜索 | 原文见 `ddgs-LICENSE.md` |
| srt | 3.5.3 | MIT | 字幕解析与 SRT 导出 | 原文见 `srt-LICENSE` |
| primp | 2.0.1 | MIT | ddgs HTTP 客户端 | 原文见 `primp-LICENSE` |
| RapidOCR ONNXRuntime | 1.4.4 | Apache-2.0 | 本地中文 OCR | `RapidOCR-LICENSE`；固定版本见 `scripts/requirements-rea-ocr.txt` |
| PaddleOCR ONNX 模型 | PP-OCRv4 det/rec、mobile v2 cls | Apache-2.0 | 检测、识别、方向分类 | 百度模型，经 RapidOCR 转换；`PaddleOCR-LICENSE` |
| pyclipper | 1.4.0 | MIT | OCR 文本框计算 | 随包保留 wheel 许可 |
| Shapely / GEOS | 2.1.2 | BSD-3-Clause / LGPL-2.1-or-later | OCR 几何计算 | 随包保留 wheel 的完整许可及 GEOS 说明 |
| six / tqdm | 1.17.0 / 4.67.1 | MIT / MPL-2.0、MIT | OCR 兼容层与进度 | 随包保留 wheel 许可 |
| pywebview | 6.2.1 | BSD-3-Clause | 桌面窗口宿主 | 依赖系统 WebView2 运行时 |
| pythonnet | 3.2.1 | MIT | .NET 互操作 | |
| clr-loader | 0.3.1 | MIT | .NET 运行时加载 | |
| Microsoft Edge WebView2 Runtime | 系统组件 | Microsoft 许可 | 渲染界面 | 不随包分发，需系统安装（安装包会检测并提示） |
| @vue-flow/core | 1.48.2 | MIT | 无限画布节点与连线引擎 | 前端独立 `vue-flow` chunk 懒加载，源码仓库 `bcakmakoglu/vue-flow` |

## FFmpeg 分发注意

- essentials_build 含 GPL 组件（如 libx264）。以 GPL 方式分发时，须同时提供对应源码获取方式：
  构建来源已在 `tools/ffmpeg/SOURCE.txt` 记录，源码见 https://ffmpeg.org/download.html 与
  https://github.com/GyanD/codexffmpeg 。
- 若产品需要闭源分发，请替换为 LGPL 构建并重新评估所用编码器。

## 图标与字体

JS 协议插件使用 Acorn 8.19.0 静态解析及 quickjs-emscripten 0.32.0 的 QuickJS/Wasm 运行时。
随包许可见 `acorn-LICENSE` 与 `quickjs-emscripten-LICENSE`（MIT）。

- 应用图标由本项目生成（Pillow 绘制），不含第三方素材。
- 界面字体使用系统字体（Microsoft YaHei 等），不随包分发字体文件。
