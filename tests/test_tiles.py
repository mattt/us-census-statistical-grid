import json

import pytest
from conftest import FIXTURES, crs, load_cells_fixture

from census_grid.counts import load_counts
from census_grid.grid import GridOrigin
from census_grid.parquet import CellLayer, write_region
from census_grid.regions import REGIONS, region_for_alias
from census_grid.release import Release
from census_grid.tiles import RegionFile, features_sql, read_region_file, tiles_name, zoom_ranges


def _region_file(con, tmp_path, alias, cells, counts_name) -> RegionFile:
    region = region_for_alias(alias)
    load_cells_fixture(con, cells)
    counts = load_counts(con, FIXTURES / counts_name)
    output = tmp_path / f"{alias}.parquet"
    write_region(
        con,
        region,
        Release(2026, 11),
        CellLayer("cells", 0, crs(alias.lower())),
        counts,
        output,
        sources={},
    )
    return read_region_file(region, output)


def _features(con, source, size, keep_empty=False):
    rows = con.sql(
        f"SELECT properties, geometry FROM ({features_sql(source, size, 0, 0, keep_empty)})"
    )
    return [(props, json.loads(geometry)) for props, geometry in rows.fetchall()]


def test_zoom_ranges():
    assert zoom_ranges(0, 9, 10)[:3] == [(1, 9, 10), (2, 8, 8), (4, 7, 7)]
    assert zoom_ranges(0, 9, 10)[-1] == (512, 0, 0)
    assert len(zoom_ranges(0, 9, 10)) == 10


def test_tiles_name():
    assert tiles_name(Release(2026, 11), list(REGIONS)) == "grid_2026-11.pmtiles"
    assert tiles_name(Release(2026, 11), [region_for_alias("PRUSVI")]) == (
        "grid_2026-11_prusvi.pmtiles"
    )


@pytest.mark.parametrize("size", [1, 2, 4, 8])
def test_block_sums_equal_cell_sums(con, tmp_path, size):
    source = _region_file(
        con, tmp_path, "PRUSVI", "prusvi_cells.psv", "PRUSVI_Grid_ACLF_sample.txt"
    )
    assert source.origin == GridOrigin(-201620, 121880)
    features = _features(con, source, size, keep_empty=True)
    assert len(features) == 16 // min(size, 4) ** 2
    assert sum(p["housing_unit_addresses"] for p, _ in features) == 34839
    assert sum(p["group_quarters_addresses"] for p, _ in features) == 42
    assert {p["block_size"] for p, _ in features} == {size}


def test_block_ids_and_shapes(con, tmp_path):
    source = _region_file(
        con, tmp_path, "PRUSVI", "prusvi_cells.psv", "PRUSVI_Grid_ACLF_sample.txt"
    )
    ((props, geometry),) = _features(con, source, 4)
    # The 4 by 4 block of rows 33-36, columns 221-224 is named for its northwest cell.
    assert props["grid_id"] == "PV_0033_0221"
    ring = geometry["coordinates"][0]
    assert len(ring) == 5 and ring[0] == ring[-1]
    lons = [p[0] for p in ring]
    lats = [p[1] for p in ring]
    # The Census centroids of the corner cells lie inside the block.
    assert min(lons) < -66.077001 and max(lons) > -66.048
    assert min(lats) < 18.40 < 18.430929 < max(lats)
    # A block of 8 holds the same cells; its rectangle spans only the grid's cells.
    ((props8, geometry8),) = _features(con, source, 8)
    assert props8["grid_id"] == "PV_0033_0217"
    assert geometry8 == geometry


def test_empty_cells_are_omitted_unless_kept(con, tmp_path):
    source = _region_file(
        con, tmp_path, "PRUSVI", "prusvi_cells.psv", "PRUSVI_Grid_ACLF_sample.txt"
    )
    kept = {p["grid_id"] for p, _ in _features(con, source, 1, keep_empty=True)}
    omitted = {p["grid_id"] for p, _ in _features(con, source, 1)}
    # PV_0033_0221 has no addresses; PV_0036_0224 has no count row.
    assert kept - omitted == {"PV_0033_0221", "PV_0036_0224"}


def test_block_across_the_antimeridian(con, tmp_path):
    source = _region_file(
        con, tmp_path, "AK", "ak_antimeridian_cells.psv", "AK_Grid_ACLF_antimeridian.txt"
    )
    cells = _features(con, source, 1, keep_empty=True)
    for _, geometry in cells:
        lons = [p[0] for p in geometry["coordinates"][0]]
        assert max(lons) - min(lons) < 1
    ((props, geometry),) = _features(con, source, 512, keep_empty=True)
    assert props["grid_id"] == "AK_1537_0001"
    lons = [p[0] for p in geometry["coordinates"][0]]
    # The block's corners stay within a short span, past 180 degrees east.
    assert max(lons) > 180
    assert max(lons) - min(lons) < 10
