# 中文 OCR 来源与版本

- RapidOCR 1.4.4：https://github.com/RapidAI/RapidOCR/tree/v1.4.4 。
  PyPI：https://pypi.org/project/rapidocr-onnxruntime/1.4.4/ 。
- 1.4.4 README 的 License 段说明 OCR 模型版权归百度，其余工程脚本归仓库作者；项目采用 Apache-2.0。
- 模型上游 PaddleOCR：https://github.com/PaddlePaddle/PaddleOCR/tree/v2.7.0 。
  Apache-2.0 原文随包存于 `PaddleOCR-LICENSE`。
- 模型：`ch_PP-OCRv4_det_infer.onnx`、`ch_PP-OCRv4_rec_infer.onnx`、`ch_ppocr_mobile_v2.0_cls_infer.onnx`。
  三者来自上述固定 wheel，位于独立 Python 的 `rapidocr_onnxruntime/models`，分析时直接读取本地文件。
- Shapely 2.1.2：https://github.com/shapely/shapely/tree/2.1.2 。
  GEOS：https://libgeos.org/usage/download/ 。
- 依赖固定于 `scripts/requirements-rea-ocr.txt`。
  构建保留 wheel 的许可；模型和 wheel SHA256 见 `docs/evidence/agent-ocr-20261111/ocr-dependencies.json`。
