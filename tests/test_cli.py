import json

import pytest
from conftest import FIXTURES, GRID_YEAR, RELEASE

from census_grid.cli import EXIT_ERROR, EXIT_USAGE, main
from census_grid.regions import region_for_alias
from census_grid.sources import counts_source, spatial_source

PRUSVI = region_for_alias("PRUSVI")


def test_max_zoom_below_the_cell_zoom_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exit:
        main(["build", "tiles", "--max-zoom", "8", "AS"])
    assert exit.value.code == EXIT_USAGE
    assert "--max-zoom must be at least 9" in capsys.readouterr().err


def _cache(tmp_path, gpkg_zip: bytes):
    """A cache with a PRUSVI GeoPackage archive and count file, and their manifests."""
    cache = tmp_path / "cache"
    files = {
        spatial_source(cache, PRUSVI, GRID_YEAR): gpkg_zip,
        counts_source(cache, PRUSVI, RELEASE): (
            FIXTURES / "PRUSVI_Grid_ACLF_matched.txt"
        ).read_bytes(),
    }
    for source, data in files.items():
        source.path.parent.mkdir(parents=True, exist_ok=True)
        source.path.write_bytes(data)
        source.manifest.write_text(json.dumps({"url": source.url, "size": len(data)}))
    return cache


def test_bad_zip_is_an_error_without_a_traceback(tmp_path, capsys):
    cache = _cache(tmp_path, b"not a zip archive")
    args = ["build", "parquet", "--cache-dir", str(cache), "-o", str(tmp_path / "out"), "PRUSVI"]
    assert main(args) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "error: PRUSVI: not a valid ZIP archive" in err
    assert "Traceback" not in err
