from pathlib import Path
import hashlib

from tests.backend.conftest import make_clip


def test_reference_frame_is_local_cached_and_validated(api, tmp_path):
    source = make_clip(tmp_path / "参考片.mp4", 2, "320x256", audio=False)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    aid = api.import_assets([str(source)])["assets"][0]["asset_id"]
    endpoint = f"/api/v1/assets/{aid}/frame"
    status, frame, _ = api.post(endpoint, {"seconds": 0.5})
    assert status == 200, frame
    image = Path(frame["path"])
    assert image.read_bytes().startswith(b"\xff\xd8")
    status, preview, _ = api.get(frame["preview_url"], token="")
    assert status == 200 and preview == image.read_bytes()
    unsigned = frame["preview_url"].split("?")[0]
    assert api.get(unsigned, token="")[0] == 401
    assert api.get(frame["preview_url"].replace("sig=", "sig=bad"), token="")[0] == 401
    assert api.post(endpoint, {"seconds": 0.5})[1]["path"] == str(image)
    for value in [-1, 2, "bad", "nan", "inf"]:
        assert api.post(endpoint, {"seconds": value})[0] == 422
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
