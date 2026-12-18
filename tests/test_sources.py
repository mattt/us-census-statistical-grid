import json
import urllib.request
from io import BytesIO

from census_grid.regions import region_for_alias
from census_grid.sources import ensure_downloaded, spatial_source

PRUSVI = region_for_alias("PRUSVI")


class _Response(BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}


def test_unreadable_manifest_downloads_again(tmp_path, monkeypatch):
    source = spatial_source(tmp_path, PRUSVI, 2026)
    source.path.parent.mkdir(parents=True)
    source.path.write_bytes(b"old")
    source.manifest.write_text("{not json")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Response(b"new data"))
    assert ensure_downloaded(source) == source.path
    assert source.path.read_bytes() == b"new data"
    assert json.loads(source.manifest.read_text())["size"] == len(b"new data")
    # The manifest is valid now, so the next run uses the cache.
    monkeypatch.setattr(urllib.request, "urlopen", None)
    assert ensure_downloaded(source).read_bytes() == b"new data"
    assert sorted(p.name for p in source.path.parent.iterdir()) == [
        source.path.name,
        source.manifest.name,
    ]
