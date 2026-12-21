"""离线加载校验：--python 指定 Python，--model-dir 指定已有完整模型目录。"""
import argparse
import json
import os
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", help="运行转写的 Python 可执行文件绝对路径")
    parser.add_argument("--model-dir", help="完整模型目录绝对路径；配置后使用该目录模型，覆盖模型大小选项")
    parser.add_argument("--model-size", default="base", help="本地缓存模型名；指定模型目录时不生效")
    args = parser.parse_args()
    if args.python is not None:
        os.environ["BCH_WHISPER_PYTHON"] = args.python
    if args.model_dir is not None:
        os.environ["BCH_WHISPER_MODEL_DIR"] = args.model_dir
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "legacy/app/src"))
    import bch_whisper

    result = bch_whisper.local_capability(args.model_size)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0 if result["available"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
