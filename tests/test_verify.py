import json
import re
import shutil

import pyarrow.parquet as pq
import pytest
from conftest import FIXTURES, GRID_YEAR, RELEASE, region_file

from census_grid import pipeline
from census_grid.parquet import METADATA_KEY, build_counts_file
from census_grid.regions import REGIONS
from census_grid.tiles import TileSettings, build_tiles, features_sql, zoom_ranges
from census_grid.verify import (
    area_filter,
    expected_bounds,
    scan_count_file,
    tile_bounds,
    verify_counts_file,
    verify_tiles,
)


def test_scan_count_file():
    raw = scan_count_file(FIXTURES / "PRUSVI_Grid_ACLF_matched.txt")
    assert (raw.rows, raw.housing_unit_addresses, raw.group_quarters_addresses) == (16, 35748, 49)
    assert raw.trailer == (35748, 49)
    assert raw.problems == []


def test_scan_count_file_reports_malformed_lines(tmp_path):
    lines = (FIXTURES / "PRUSVI_Grid_ACLF_matched.txt").read_text().splitlines()
    bad = ["ZZ_0001|1|0|PR|72|0|0", "PV_0000_0001|1|0|PR|72|0|0", "PV_0001_0001|-1|0|PR|72|0|0"]
    path = tmp_path / "bad.txt"
    path.write_text("\n".join([*lines[:-1], *bad, lines[-1]]) + "\n")
    raw = scan_count_file(path)
    assert len(raw.problems) == 3
    assert raw.rows == 16


def test_verify_counts_file_checks_metadata(con, tmp_path):
    source = region_file(con, tmp_path)
    output = tmp_path / "counts.parquet"
    build_counts_file(con, {source.region: source.path}, RELEASE, GRID_YEAR, output)
    files = {source.region: source.path}
    assert verify_counts_file(con, output, files, RELEASE, GRID_YEAR).ok

    # Another grid year in the counts file's metadata only.
    counts = tmp_path / "counts-2025.parquet"
    _rewrite_metadata(output, counts, grid_year=2025)
    assert _failed(verify_counts_file(con, counts, files, RELEASE, GRID_YEAR)) == ["metadata"]

    # Another grid year in the region file's metadata only.
    moved = tmp_path / "region-2025" / source.path.name
    moved.parent.mkdir()
    _rewrite_metadata(source.path, moved, grid_year=2025)
    files = {source.region: moved}
    assert _failed(verify_counts_file(con, output, files, RELEASE, GRID_YEAR)) == ["input metadata"]


def _rewrite_metadata(source_path, target_path, **changes):
    table = pq.read_table(source_path)
    metadata = dict(table.schema.metadata)
    metadata[METADATA_KEY] = json.dumps({**json.loads(metadata[METADATA_KEY]), **changes}).encode()
    pq.write_table(table.replace_schema_metadata(metadata), target_path, compression="zstd")


def _failed(report) -> list[str]:
    """The failed checks' messages, up to their first colon."""
    return [message.split(":")[0] for ok, message in report.checks if not ok]


def test_full_verification_requires_the_counts_file(tmp_path):
    settings = pipeline.Settings(RELEASE, GRID_YEAR, tmp_path / "cache", tmp_path / "output")
    assert not pipeline.counts_file_report(settings, list(REGIONS)).ok
    assert pipeline.counts_file_report(settings, list(REGIONS[:1])).ok


def _feature_extent(con, source, settings):
    parts = [
        features_sql(source, size, first, last, settings.keep_empty)
        for size, first, last in zoom_ranges(
            settings.min_zoom, settings.cell_zoom, settings.max_zoom
        )
    ]
    union = " UNION ALL ".join(f"SELECT geometry FROM ({p})" for p in parts)
    return con.execute(
        f"""
        WITH g AS (SELECT ST_GeomFromGeoJSON(geometry) AS geom FROM ({union}))
        SELECT min(ST_XMin(geom)), min(ST_YMin(geom)), max(ST_XMax(geom)), max(ST_YMax(geom))
        FROM g
        """
    ).fetchone()


def test_expected_bounds_match_the_features(con, tmp_path):
    source = region_file(con, tmp_path)
    settings = TileSettings(RELEASE.label, GRID_YEAR, ["PRUSVI"], keep_empty=True)
    bounds = expected_bounds(con, [source], settings)
    # The features round their coordinates to 7 decimal places.
    assert bounds == pytest.approx(_feature_extent(con, source, settings), abs=1e-7)


def test_expected_bounds_across_the_antimeridian(con, tmp_path):
    source = region_file(con, tmp_path, "AK")
    settings = TileSettings(RELEASE.label, GRID_YEAR, ["AK"], keep_empty=True)
    west, south, east, north = expected_bounds(con, [source], settings)
    assert (west, east) == (-180, 180)
    assert 51 < south < north < 53


def test_area_filter_across_the_antimeridian(con):
    # The tiles at zoom 2 on both sides of the antimeridian, in one row.
    where = area_filter([(0, 1), (3, 1)], 2)
    _, south, _, north = tile_bounds(0, 1, 2)
    lat = (south + north) / 2
    points = {"west": -170.0, "east": 170.0, "middle": 0.0}
    inside = {
        name
        for name, lon in points.items()
        if con.execute(
            f"SELECT {where} FROM (SELECT {lon} AS centroid_lon, {lat} AS centroid_lat)"
        ).fetchone()[0]
    }
    assert inside == {"west", "east"}


needs_tools = pytest.mark.skipif(
    shutil.which("tippecanoe") is None or shutil.which("pmtiles") is None,
    reason="tippecanoe and pmtiles are not installed",
)


@needs_tools
def test_verify_tiles_compares_the_settings(con, tmp_path, capsys):
    source = region_file(con, tmp_path)
    archive = tmp_path / "grid.pmtiles"
    build_tiles(con, [source], RELEASE, GRID_YEAR, archive, tmp_path / "work")
    assert re.search(r"features \(\d+(\.\d+)? (B|kB|MB)\); running", capsys.readouterr().err)
    expected = TileSettings(RELEASE.label, GRID_YEAR, ["PRUSVI"])
    report = verify_tiles(con, archive, [source], expected)
    assert report.ok, [m for ok, m in report.checks if not ok]
    for other in (
        TileSettings(RELEASE.label, GRID_YEAR, ["PRUSVI"], max_zoom=9),
        TileSettings(RELEASE.label, GRID_YEAR, ["PRUSVI"], keep_empty=True),
        TileSettings(RELEASE.label, 2025, ["PRUSVI"]),
    ):
        assert not verify_tiles(con, archive, [source], other).ok


def _rewrite_counts(source_path, target_path, reverse=False, regions=None):
    table = pq.read_table(source_path)
    metadata = dict(table.schema.metadata)
    if regions is not None:
        ours = json.loads(metadata[METADATA_KEY])
        metadata[METADATA_KEY] = json.dumps({**ours, "regions": regions}).encode()
    if reverse:
        table = table.take(list(range(table.num_rows - 1, -1, -1)))
    pq.write_table(table.replace_schema_metadata(metadata), target_path, compression="zstd")


@pytest.mark.parametrize(
    "change",
    [{"reverse": True}, {"regions": ["grid_2026-11_as.parquet"]}],
    ids=["reversed-rows", "other-inputs"],
)
def test_verify_counts_file_checks_order_and_inputs(con, tmp_path, change):
    source = region_file(con, tmp_path)
    output = tmp_path / "counts.parquet"
    build_counts_file(con, {source.region: source.path}, RELEASE, GRID_YEAR, output)
    files = {source.region: source.path}
    assert verify_counts_file(con, output, files, RELEASE, GRID_YEAR).ok
    corrupt = tmp_path / "corrupt.parquet"
    _rewrite_counts(output, corrupt, **change)
    assert not verify_counts_file(con, corrupt, files, RELEASE, GRID_YEAR).ok
