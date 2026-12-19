import json
import urllib.request
from io import BytesIO
from pathlib import Path

import pytest

from census_grid.regions import region_for_alias
from census_grid.sources import ensure_downloaded, spatial_source

PRUSVI = region_for_alias("PRUSVI")


class _Response(BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}


def test_unreadable_manifest_downloads_again(tmp_path, monkeypatch, capsys):
    source = spatial_source(tmp_path, PRUSVI, 2026)
    source.path.parent.mkdir(parents=True)
    source.path.write_bytes(b"old")
    source.manifest.write_text("{not json")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Response(b"new data"))
    assert ensure_downloaded(source) == source.path
    assert source.path.read_bytes() == b"new data"
    assert json.loads(source.manifest.read_text())["size"] == len(b"new data")
    assert f"saved {source.path} (8 B)" in capsys.readouterr().err
    # The manifest is valid now, so the next run uses the cache.
    monkeypatch.setattr(urllib.request, "urlopen", None)
    assert ensure_downloaded(source).read_bytes() == b"new data"
    assert sorted(p.name for p in source.path.parent.iterdir()) == [
        source.path.name,
        source.manifest.name,
    ]


@pytest.mark.parametrize("failing", [".part", ".tmp"], ids=["download", "manifest"])
def test_failed_rename_leaves_no_partial_files(tmp_path, monkeypatch, failing):
    """A failed rename of the download (`.part`) or of the manifest (`.tmp`)
    leaves neither a staged file nor a manifest, and the next run downloads again."""
    source = spatial_source(tmp_path, PRUSVI, 2026)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Response(b"new data"))
    replace = Path.replace

    def fail_for_staged(self, target):
        if self.name.endswith(failing):
            raise OSError("rename failed")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_for_staged)
    with pytest.raises(OSError, match="rename failed"):
        ensure_downloaded(source)
    names = sorted(p.name for p in source.path.parent.iterdir())
    assert not source.manifest.exists()
    assert not [n for n in names if n.endswith((".part", ".tmp"))], names

    monkeypatch.setattr(Path, "replace", replace)
    assert ensure_downloaded(source).read_bytes() == b"new data"
    assert json.loads(source.manifest.read_text())["size"] == len(b"new data")
