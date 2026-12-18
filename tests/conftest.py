from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from census_grid.db import connect, quote

FIXTURES = Path(__file__).parent / "fixtures"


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


def crs(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}_crs.json").read_text())
