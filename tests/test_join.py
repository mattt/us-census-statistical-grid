import json
from itertools import pairwise

import pyarrow.parquet as pq
import pytest
from conftest import FIXTURES, GRID_YEAR, RELEASE, crs, load_cells_fixture

from census_grid.counts import load_counts
from census_grid.parquet import (
    METADATA_KEY,
    REGION_SCHEMA,
    CellLayer,
    InputError,
    build_counts_file,
    check_inputs,
    join_report,
    joined_cells_sql,
    write_region,
)
from census_grid.regions import region_for_alias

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


def _write(con, tmp_path, counts_name="PRUSVI_Grid_ACLF_matched.txt", **kwargs):
    load_cells_fixture(con, "prusvi_cells.psv")
    counts = load_counts(con, FIXTURES / counts_name)
    cells = CellLayer("cells", 16, crs("prusvi"))
    output = tmp_path / "region.parquet"
    rows = write_region(
        con, PRUSVI, RELEASE, GRID_YEAR, cells, counts, output, sources={}, **kwargs
    )
    return rows, output


def test_write_region(con, tmp_path):
    rows, output = _write(con, tmp_path, row_group_size=5)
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
    assert (ours["region"], ours["release"], ours["grid_year"]) == ("PRUSVI", "2026-11", 2026)
    table = file.read()
    assert table.schema.remove_metadata() == REGION_SCHEMA
    # The rows follow the Hilbert curve over the cells' centers.
    assert table["grid_id"].to_pylist() == HILBERT_ORDER
    cells = list(zip(table["grid_row"].to_pylist(), table["grid_col"].to_pylist(), strict=True))
    steps = [abs(r1 - r2) + abs(c1 - c2) for (r1, c1), (r2, c2) in pairwise(cells)]
    assert steps == [1] * 15


# The order of the 16 cells along the Hilbert curve; each cell is next to the one before.
HILBERT_ORDER = [
    "PV_0036_0221",
    "PV_0036_0222",
    "PV_0035_0222",
    "PV_0035_0221",
    "PV_0034_0221",
    "PV_0033_0221",
    "PV_0033_0222",
    "PV_0034_0222",
    "PV_0034_0223",
    "PV_0033_0223",
    "PV_0033_0224",
    "PV_0034_0224",
    "PV_0035_0224",
    "PV_0035_0223",
    "PV_0036_0223",
    "PV_0036_0224",
]


def _counts_file(tmp_path, edit):
    lines = (FIXTURES / "PRUSVI_Grid_ACLF_matched.txt").read_text().splitlines()
    path = tmp_path / "counts.txt"
    path.write_text("\n".join(edit(lines)) + "\n")
    return path


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda lines: lines[:-1], "no TOTAL row"),
        (lambda lines: [*lines[:-1], "TOTAL|35748|50||||"], "differs from the sums"),
        (lambda lines: [lines[0], *lines[2:]], "cells without a count row"),
        (
            lambda lines: [*lines[:-1], "PV_0018_0109|0|0|PR|72|0|1508", lines[-1]],
            "count rows without a cell",
        ),
    ],
)
def test_write_region_rejects_inputs_that_do_not_match(con, tmp_path, edit, message):
    counts = _counts_file(tmp_path, edit)
    with pytest.raises(InputError, match=message):
        _write(con, tmp_path, counts)
    assert not (tmp_path / "region.parquet").exists()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("UPDATE cells SET grid_id = 'ZZ_0033_0221' WHERE grid_id = 'PV_0033_0221'", "prefix"),
        ("UPDATE cells SET grid_id = 'PV_0033_221' WHERE grid_id = 'PV_0033_0221'", "malformed"),
        ("INSERT INTO cells SELECT * FROM cells WHERE grid_id = 'PV_0033_0221'", "duplicate"),
    ],
)
def test_check_inputs_rejects_bad_cells(con, change, message):
    load_cells_fixture(con, "prusvi_cells.psv")
    counts = load_counts(con, FIXTURES / "PRUSVI_Grid_ACLF_matched.txt")
    con.execute(change)
    with pytest.raises(InputError, match=message):
        check_inputs(con, PRUSVI, CellLayer("cells", 16, crs("prusvi")), counts)


def test_build_counts_file_checks_metadata(con, tmp_path):
    _, region = _write(con, tmp_path)
    output = tmp_path / "counts.parquet"
    assert build_counts_file(con, {PRUSVI: region}, RELEASE, GRID_YEAR, output) == 16
    ours = json.loads(pq.read_schema(output).metadata[METADATA_KEY])
    assert (ours["release"], ours["grid_year"]) == ("2026-11", 2026)
    with pytest.raises(InputError, match="grid_year"):
        build_counts_file(con, {PRUSVI: region}, RELEASE, 2025, output)
    with pytest.raises(InputError, match="AK"):
        build_counts_file(con, {region_for_alias("AK"): region}, RELEASE, GRID_YEAR, output)
