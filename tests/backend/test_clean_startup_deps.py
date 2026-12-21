from __future__ import annotations

import io
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from jiuri.server import JiuriService


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _png_bytes() -> bytes:
    image = Image.new("RGB", (1, 1), color=(20, 120, 220))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_runtime_dependencies_declare_python_multipart():
    requirements = (PROJECT_ROOT / "backend" / "requirements.txt").read_text(encoding="utf-8")
    assert "python-multipart==0.0.32" in requirements


def test_clean_service_startup_registers_and_serves_image_upload(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    service = JiuriService(token="clean-startup-upload-test", start_worker=False)
    try:
        with TestClient(service.app) as client:
            response = client.post(
                "/api/v1/generation-stream/references/upload",
                headers={"Authorization": "Bearer clean-startup-upload-test"},
                files={"file": ("smoke.png", _png_bytes(), "image/png")},
            )
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["media_type"] == "image"
        assert result["file_name"] == "smoke.png"
        assert result["size_bytes"] > 0
    finally:
        service.stop()
