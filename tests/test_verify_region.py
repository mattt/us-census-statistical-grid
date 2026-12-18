import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from conftest import FIXTURES, GRID_YEAR, RELEASE

from census_grid.db import quote
from census_grid.parquet import METADATA_KEY, build_region
from census_grid.regions import region_for_alias
from census_grid.verify import verify_region

PRUSVI = region_for_alias("PRUSVI")
COUNTS = FIXTURES / "PRUSVI_Grid_ACLF_matched.txt"


@pytest.fixture
def built(con, tmp_path):
    """A GeoPackage of the 16 fixture cells, and the region file built from it."""
    gpkg = tmp_path / "cells.gpkg"
    con.execute("SET geometry_always_xy = true")
    con.execute(
        f"""
        COPY (
            SELECT grid_id AS GRID_ID, centlat AS CENTLAT, centlon AS CENTLON,
                   ST_GeomFromText(wkt) AS geom
            FROM read_csv({quote(FIXTURES / "prusvi_cells.psv")}, delim = '|', header = true,
                          all_varchar = true)
        ) TO {quote(gpkg)} (FORMAT GDAL, DRIVER 'GPKG', SRS ?)
        """,
        [(FIXTURES / "prusvi_crs.json").read_text()],
    )
    output = tmp_path / "region.parquet"
    build_region(con, PRUSVI, RELEASE, GRID_YEAR, gpkg, COUNTS, output, sources={})
    return gpkg, output


def _verify(con, gpkg, path):
    return verify_region(con, PRUSVI, RELEASE, GRID_YEAR, path, gpkg, COUNTS, validator=False)


def _failed(report):
    return [message for ok, message in report.checks if not ok]


def test_verify_region_passes(con, built):
    gpkg, output = built
    assert _failed(_verify(con, gpkg, output)) == []


def _nullable(data_type: pa.DataType) -> pa.DataType:
    if pa.types.is_struct(data_type):
        return pa.struct([pa.field(f.name, _nullable(f.type)) for f in data_type])
    return data_type


def _with_null(table: pa.Table, column: str, field: str | None = None) -> pa.Table:
    """Set the first row's value of a column, or of a field of a struct column, to null."""
    rows = table.to_pylist()
    if field is None:
        rows[0][column] = None
    else:
        rows[0][column] = {**rows[0][column], field: None}
    schema = pa.schema([pa.field(f.name, _nullable(f.type)) for f in table.schema])
    return pa.Table.from_pylist(rows, schema=schema.with_metadata(table.schema.metadata))


@pytest.mark.parametrize(
    ("column", "field"),
    [
        ("geometry", None),
        ("centroid_lon", None),
        ("centroid_lat", None),
        ("region", None),
        ("grid_row", None),
        ("grid_col", None),
        ("bbox", None),
        ("bbox", "xmin"),
    ],
)
def test_verify_region_rejects_missing_values(con, built, tmp_path, column, field):
    gpkg, output = built
    table = pq.read_table(output)
    corrupt = tmp_path / "corrupt.parquet"
    pq.write_table(_with_null(table, column, field), corrupt, compression="zstd")
    failed = _failed(_verify(con, gpkg, corrupt))
    assert failed
    assert not [m for m in failed if m.startswith("compression")]


@pytest.mark.parametrize("key", [b"geo", METADATA_KEY])
def test_verify_region_reports_missing_metadata(con, built, tmp_path, key):
    gpkg, output = built
    table = pq.read_table(output)
    metadata = {k: v for k, v in table.schema.metadata.items() if k != key}
    corrupt = tmp_path / "corrupt.parquet"
    pq.write_table(table.replace_schema_metadata(metadata), corrupt, compression="zstd")
    failed = _failed(_verify(con, gpkg, corrupt))
    assert any(key.decode() in message for message in failed)
