# -*- coding: utf-8 -*-
"""素材导入：坏文件逐项报错、幂等复用、中文空格路径。"""
from __future__ import annotations

from tests.backend.conftest import make_clip


def test_import_mixed_batch_keeps_good_items(api, media, tmp_path):
    bad_ext = tmp_path / "说明.txt"
    bad_ext.write_text("not a video", encoding="utf-8")
    body = api.import_assets([
        str(media["a"]), str(media["corrupt"]), str(media["b"]),
        str(tmp_path / "不存在 的文件.mp4"), str(bad_ext),
    ])
    assert len(body["assets"]) == 2
    codes = sorted(e["code"] for e in body["errors"])
    assert codes == ["E_ASSET_MISSING", "E_ASSET_UNREADABLE", "E_ASSET_UNSUPPORTED"]
    names = {a["name"] for a in body["assets"]}
    assert names == {"视频 一.mp4", "视频 二.mp4"}


def test_import_metadata_is_real(api, media):
    body = api.import_assets([str(media["c"])])
    asset = body["assets"][0]
    assert asset["width"] == 720 and asset["height"] == 1280
    assert 4.8 < asset["duration"] < 5.2
    assert asset["has_audio"] is True
    assert asset["fps"] > 25
    assert asset["size_bytes"] > 1000


def test_import_is_idempotent_for_same_file(api, media):
    first = api.import_assets([str(media["a"])])["assets"][0]
    second = api.import_assets([str(media["a"])])["assets"][0]
    assert first["asset_id"] == second["asset_id"]


def test_asset_without_audio_is_flagged(api, media):
    body = api.import_assets([str(media["noaudio"])])
    assert body["assets"][0]["has_audio"] is False


def test_import_directory_expands_videos(api, media, tmp_path):
    folder = tmp_path / "批量 素材"
    folder.mkdir()
    make_clip(folder / "片段 1.mp4", 1.5, "320x240")
    make_clip(folder / "片段 2.mp4", 1.5, "320x240")
    (folder / "readme.md").write_text("x", encoding="utf-8")
    body = api.import_assets([str(folder)])
    assert len(body["assets"]) == 2
    assert not body["errors"]


def test_get_unknown_asset_404(api):
    status, body, _ = api.get("/api/v1/assets/asset_nope")
    assert status == 404
    assert body["error"]["code"] == "E_ASSET_MISSING"


def test_thumbnail_endpoint(api, media):
    asset = api.import_assets([str(media["a"])])["assets"][0]
    status, _body, headers = api.get(f"/api/v1/assets/{asset['asset_id']}/thumbnail")
    assert status == 200
    assert headers.get("content-type", "").startswith("image/")


def test_import_requires_paths(api):
    status, body, _ = api.post("/api/v1/assets/import", {"paths": []})
    assert status == 422
    assert body["error"]["code"] == "E_VALIDATION"
