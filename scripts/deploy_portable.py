"""把交付的绿色版 ZIP 解压部署到目标运行目录，并核对结果。"""
import os
import pathlib
import sys
import time
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from app_version import portable_zip_name  # noqa: E402  版本单源：产物名不写版本字面量

_ARTIFACTS = pathlib.Path(__file__).resolve().parents[1] / "dist" / "artifacts"
# 允许用 JIURI_PORTABLE_ZIP 指定别的产物（版本升级后无需改代码）
ZIP = os.environ.get("JIURI_PORTABLE_ZIP") or str(_ARTIFACTS / portable_zip_name())
DEST = r"D:\JiuriAIEdit_v2"


def main() -> int:
    if not os.path.isfile(ZIP):
        print(f"ZIP 不存在: {ZIP}")
        return 1
    os.makedirs(DEST, exist_ok=True)

    t0 = time.time()
    files = 0
    total = 0
    zip_mtime = os.path.getmtime(ZIP)
    with zipfile.ZipFile(ZIP) as z:
        infos = z.infolist()
        print(f"entries={len(infos)}")
        for i, info in enumerate(infos, 1):
            target = os.path.join(DEST, info.filename)
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(info) as src, open(target, "wb") as dst:
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    dst.write(chunk)
            files += 1
            total += info.file_size
            # 保留 ZIP 内时间戳；ZIP 未存时间时会给出 1980-01-01，这种占位值
            # 会让产物看起来像"1980 年的文件"，改用 ZIP 自身的修改时间兜底。
            try:
                stamp = info.date_time
                if stamp[0] <= 1980:
                    mtime = zip_mtime
                else:
                    mtime = time.mktime(stamp + (0, 0, -1))
                os.utime(target, (mtime, mtime))
            except (OSError, OverflowError, ValueError):
                pass
            if i % 10000 == 0:
                print(f"  {i}/{len(infos)}  files={files}  {total/1024/1024:.0f} MB  {time.time()-t0:.0f}s", flush=True)

    print(f"done: files={files} bytes={total} ({total/1024/1024:.1f} MB) elapsed={time.time()-t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
