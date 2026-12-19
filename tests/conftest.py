from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from census_grid.db import connect, quote
from census_grid.release import Release

FIXTURES = Path(__file__).parent / "fixtures"
RELEASE = Release(2026, 11)
GRID_YEAR = 2026


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    return connect()


def load_cells_fixture(con: duckdb.DuckDBPyConnection, name: str, table: str = "cells") -> None:
    """Load a `.psv` fixture of cells into a table shaped like `load_cells` output."""
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        SELECT grid_id, centlat, centlon, ST_GeomFromText(wkt) AS geom
        FROM read_csv({quote(FIXTURES / name)}, delim = '|', header = true, all_varchar = true)
        """
    )


def write_prusvi_gpkg(con: duckdb.DuckDBPyConnection, gpkg: Path) -> None:
    """Write a GeoPackage of the 16 PRUSVI fixture cells."""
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


def crs(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}_crs.json").read_text())


def region_file(con: duckdb.DuckDBPyConnection, tmp_path: Path, alias: str = "PRUSVI"):
    """Write a GeoParquet file from fixtures that match one to one,
    and return it as a `RegionFile` for release 2026-11."""
    from census_grid.counts import load_counts
    from census_grid.parquet import CellLayer, write_region
    from census_grid.regions import region_for_alias
    from census_grid.tiles import read_region_file

    names = {
        "PRUSVI": ("prusvi_cells.psv", "PRUSVI_Grid_ACLF_matched.txt"),
        "AK": ("ak_antimeridian_cells.psv", "AK_Grid_ACLF_antimeridian.txt"),
    }
    cells_name, counts_name = names[alias]
    region = region_for_alias(alias)
    load_cells_fixture(con, cells_name)
    counts = load_counts(con, FIXTURES / counts_name)
    output = tmp_path / f"{alias.lower()}.parquet"
    write_region(
        con,
        region,
        RELEASE,
        GRID_YEAR,
        CellLayer("cells", 0, crs(alias.lower())),
        counts,
        output,
        sources={},
    )
    con.execute("DROP TABLE cells")
    con.execute("DROP TABLE counts")
    return read_region_file(region, output, RELEASE, GRID_YEAR)
