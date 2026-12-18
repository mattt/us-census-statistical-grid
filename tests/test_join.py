import json

import pyarrow.parquet as pq
from conftest import FIXTURES, crs, load_cells_fixture

from census_grid.counts import load_counts
from census_grid.parquet import (
    METADATA_KEY,
    REGION_SCHEMA,
    CellLayer,
    join_report,
    joined_cells_sql,
    write_region,
)
from census_grid.regions import region_for_alias
from census_grid.release import Release

PRUSVI = region_for_alias("PRUSVI")


def test_join_report_lists_ids_on_one_side(con):
    load_cells_fixture(con, "prusvi_cells.psv")
    load_counts(con, FIXTURES / "PRUSVI_Grid_ACLF_sample.txt")
    report = join_report(con, "cells", "counts")
    assert report.cells_without_counts == ["PV_0036_0224"]
    assert report.counts_without_cells == ["PV_0018_0109"]
    assert not report.ok


def test_joined_rows(con):
    load_cells_fixture(con, "prusvi_cells.psv")
    load_counts(con, FIXTURES / "PRUSVI_Grid_ACLF_sample.txt")
    rows = con.sql(joined_cells_sql("cells", "counts", PRUSVI)).fetchall()
    columns = [c for c in REGION_SCHEMA.names]
    by_id = {row[0]: dict(zip(columns, row, strict=True)) for row in rows}
    # One row per cell; the count row without a cell is left out.
    assert sorted(by_id) == sorted(
        f"PV_{r:04d}_{c:04d}" for r in range(33, 37) for c in range(221, 225)
    )
    cell = by_id["PV_0033_0222"]
    assert cell["region"] == "PRUSVI"
    assert (cell["grid_row"], cell["grid_col"]) == (33, 222)
    assert (cell["housing_unit_addresses"], cell["group_quarters_addresses"]) == (2762, 0)
    assert (cell["land_area_m2"], cell["water_area_m2"]) == (941427, 58573)
    assert cell["state_usps"] == ["PR"]
    assert (cell["centroid_lon"], cell["centroid_lat"]) == (-66.067535, 18.43092)
    assert cell["bbox"] == {"xmin": 19380, "ymin": 88880, "xmax": 20380, "ymax": 89880}
    # A cell without a count row keeps null counts.
    assert by_id["PV_0036_0224"]["housing_unit_addresses"] is None


def test_write_region(con, tmp_path):
    load_cells_fixture(con, "prusvi_cells.psv")
    counts = load_counts(con, FIXTURES / "PRUSVI_Grid_ACLF_sample.txt")
    cells = CellLayer("cells", 16, crs("prusvi"))
    output = tmp_path / "region.parquet"
    rows, _ = write_region(
        con, PRUSVI, Release(2026, 11), cells, counts, output, sources={}, row_group_size=5
    )
    assert rows == 16
    file = pq.ParquetFile(output)
    metadata = file.metadata
    assert [metadata.row_group(i).num_rows for i in range(metadata.num_row_groups)] == [5, 5, 5, 1]
    assert metadata.row_group(0).column(0).compression == "ZSTD"
    geo = json.loads(file.schema_arrow.metadata[b"geo"])
    assert geo["version"] == "1.1.0"
    column = geo["columns"]["geometry"]
    assert column["crs"] == crs("prusvi")
    assert column["bbox"] == [18380, 85880, 22380, 89880]
    assert column["covering"]["bbox"]["xmin"] == ["bbox", "xmin"]
    ours = json.loads(file.schema_arrow.metadata[METADATA_KEY])
    assert ours["grid_origin"] == [-201620, 121880]
    assert ours["release"] == "2026-11"
    table = file.read()
    assert table.schema.remove_metadata() == REGION_SCHEMA
    # Hilbert order keeps the 16 cells, in some order.
    assert len(set(table["grid_id"].to_pylist())) == 16
