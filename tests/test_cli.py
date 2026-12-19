import io
import json
import zipfile

import pytest
from conftest import FIXTURES, GRID_YEAR, RELEASE, write_prusvi_gpkg

from census_grid import tiles
from census_grid.checksums import SUMS_NAME
from census_grid.cli import EXIT_ERROR, EXIT_OK, EXIT_USAGE, main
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


def _gpkg_zip(con, tmp_path) -> bytes:
    gpkg = tmp_path / "prusvi_2026_grid.gpkg"
    write_prusvi_gpkg(con, gpkg)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.write(gpkg, gpkg.name)
    return data.getvalue()


def test_build_steps_write_the_checksum_file(con, tmp_path, monkeypatch):
    """`build parquet` and `build tiles` each leave a list of every output file."""
    cache = _cache(tmp_path, _gpkg_zip(con, tmp_path))
    out = tmp_path / "out"
    options = ["--cache-dir", str(cache), "-o", str(out)]
    release_dir = out / RELEASE.label
    (release_dir).mkdir(parents=True)
    (release_dir / SUMS_NAME).write_text("stale\n")
    assert main(["build", "parquet", *options, "PRUSVI"]) == EXIT_OK
    assert main(["verify", "checksums", "-o", str(out)]) == EXIT_OK
    assert (release_dir / SUMS_NAME).read_text().endswith("  grid_2026-11_prusvi.parquet\n")

    def fake_build_tiles(con, sources, release, grid_year, output, work_dir, **options):
        output.write_bytes(b"tiles")
        return tiles.TilesBuild(output, 1, 0)

    # tippecanoe need not be installed; the step around it is what matters here.
    monkeypatch.setattr(tiles, "build_tiles", fake_build_tiles)
    assert main(["build", "tiles", *options, "PRUSVI"]) == EXIT_OK
    assert main(["verify", "checksums", "-o", str(out)]) == EXIT_OK
    names = [line.split("  ", 1)[1] for line in (release_dir / SUMS_NAME).read_text().splitlines()]
    assert names == ["grid_2026-11_prusvi.parquet", "grid_2026-11_prusvi.pmtiles"]
