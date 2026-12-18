import json
import os

import pytest
from conftest import FIXTURES, GRID_YEAR, RELEASE, region_file

from census_grid.grid import GridOrigin, block_for_cell
from census_grid.parquet import InputError
from census_grid.regions import REGIONS, region_for_alias
from census_grid.release import Release
from census_grid.tiles import (
    features_sql,
    read_region_file,
    replace_file,
    tiles_name,
    zoom_ranges,
)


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
    source = region_file(con, tmp_path)
    assert source.origin == GridOrigin(-201620, 121880)
    features = _features(con, source, size, keep_empty=True)
    assert len(features) == 16 // min(size, 4) ** 2
    assert {p["block_size"] for p, _ in features} == {size}
    # Each block holds the sums of its own cells, as the fixture count file gives them.
    lines = (FIXTURES / "PRUSVI_Grid_ACLF_matched.txt").read_text().splitlines()
    expected: dict[str, list[int]] = {}
    for line in lines[1:]:
        grid_id, housing, group_quarters, *_ = line.split("|")
        if grid_id == "TOTAL":
            continue
        row, col = int(grid_id[3:7]), int(grid_id[8:12])
        block = block_for_cell(row, col, size)
        sums = expected.setdefault(f"PV_{block.first_row:04d}_{block.first_col:04d}", [0, 0])
        sums[0] += int(housing)
        sums[1] += int(group_quarters)
    got = {
        p["grid_id"]: [p["housing_unit_addresses"], p["group_quarters_addresses"]]
        for p, _ in features
    }
    assert got == expected
    assert [sum(v) for v in zip(*got.values(), strict=True)] == [35748, 49]


def test_block_ids_and_shapes(con, tmp_path):
    source = region_file(con, tmp_path)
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
    source = region_file(con, tmp_path)
    kept = {p["grid_id"] for p, _ in _features(con, source, 1, keep_empty=True)}
    omitted = {p["grid_id"] for p, _ in _features(con, source, 1)}
    # PV_0033_0221 has no addresses.
    assert kept - omitted == {"PV_0033_0221"}


def test_block_across_the_antimeridian(con, tmp_path):
    source = region_file(con, tmp_path, "AK")
    cells = _features(con, source, 1, keep_empty=True)
    assert len(cells) == 2
    for _, geometry in cells:
        lons = [p[0] for p in geometry["coordinates"][0]]
        assert max(lons) - min(lons) < 1
    ((props, geometry),) = _features(con, source, 512, keep_empty=True)
    assert props["grid_id"] == "AK_1537_0001"
    lons = [p[0] for p in geometry["coordinates"][0]]
    # The block's corners stay within a short span, past 180 degrees east.
    assert max(lons) > 180
    assert max(lons) - min(lons) < 10


def test_read_region_file_checks_metadata(con, tmp_path):
    source = region_file(con, tmp_path)
    with pytest.raises(InputError, match="release"):
        read_region_file(source.region, source.path, Release(2026, 12), GRID_YEAR)
    with pytest.raises(InputError, match="HIMOI"):
        read_region_file(region_for_alias("HIMOI"), source.path, RELEASE, GRID_YEAR)


def test_replace_file(tmp_path):
    source = tmp_path / "work" / "new.pmtiles"
    source.parent.mkdir()
    source.write_bytes(b"new")
    target = tmp_path / "out" / "grid.pmtiles"
    target.parent.mkdir()
    target.write_bytes(b"old")
    replace_file(source, target)
    assert target.read_bytes() == b"new"
    assert sorted(p.name for p in target.parent.iterdir()) == ["grid.pmtiles"]


def test_replace_file_keeps_the_target_on_failure(tmp_path):
    target = tmp_path / "grid.pmtiles"
    target.write_bytes(b"old")
    with pytest.raises(FileNotFoundError):
        replace_file(tmp_path / "missing", target)
    assert target.read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["grid.pmtiles"]


def test_replace_file_keeps_the_target_when_the_rename_fails(tmp_path, monkeypatch):
    source = tmp_path / "work" / "new.pmtiles"
    source.parent.mkdir()
    source.write_bytes(b"new")
    target = tmp_path / "out" / "grid.pmtiles"
    target.parent.mkdir()
    target.write_bytes(b"old")

    def fail(*args):
        raise OSError("rename failed")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="rename failed"):
        replace_file(source, target)
    assert target.read_bytes() == b"old"
    assert sorted(p.name for p in target.parent.iterdir()) == ["grid.pmtiles"]
