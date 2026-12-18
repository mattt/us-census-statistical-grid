"""Parsing the Address Count Listing Files.

Each file is pipe-delimited with a header row,
and ends with a `TOTAL` row that holds the sums of the two count columns.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import duckdb

from census_grid.db import one, quote
from census_grid.grid import grid_id_valid_sql

CENSUS_COLUMNS = (
    "GRID_ID",
    "TOTAL_HOUSING",
    "TOTAL_GROUP_QUARTERS",
    "STATEUSPS_LIST",
    "STATEFP_LIST",
    "AREALAND",
    "AREAWATER",
)

TOTAL_ROW_ID = "TOTAL"
STATE_SEPARATOR = "-"
NUMBER_SQL_PATTERN = r"^[0-9]{1,9}$"
"""A count or an area: decimal digits only, with no sign, point, or exponent,
and few enough to fit a 32-bit integer."""


class CountFileError(ValueError):
    pass


@dataclass(frozen=True)
class CountTotals:
    """The sums of the two address counts."""

    housing_unit_addresses: int
    group_quarters_addresses: int


@dataclass(frozen=True)
class CountFile:
    """A parsed Address Count Listing File, loaded into a DuckDB table."""

    table: str
    rows: int
    totals: CountTotals
    """The sums over the cell rows."""
    trailer: CountTotals | None
    """The values of the file's `TOTAL` row, if it has one."""


def load_counts(con: duckdb.DuckDBPyConnection, path: Path, table: str = "counts") -> CountFile:
    """Load an Address Count Listing File into a temporary table.

    The table has one row per cell, with the output column names and types:
    the two counts and the two areas as integers,
    and the two state lists as lists of strings.
    The `TOTAL` row is returned apart from the cell rows.
    Raises `CountFileError` if the header, an ID, or a number is malformed:
    an ID must be present, in the form `PP_RRRR_CCCC`, with a row and a column of at least 1,
    and a count or an area must be decimal digits only.
    """
    with path.open(encoding="ascii", newline="") as f:
        header = f.readline().rstrip("\r\n").split("|")
    if tuple(header) != CENSUS_COLUMNS:
        raise CountFileError(f"{path.name}: unexpected header {header}")

    columns = "{" + ", ".join(f"'{c}': 'VARCHAR'" for c in CENSUS_COLUMNS) + "}"
    raw = f"{table}_raw"
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE {raw} AS
        SELECT * FROM read_csv({quote(path)}, delim = '|', header = true, quote = '',
                               escape = '', auto_detect = false, columns = {columns})
        """
    )

    trailers = con.execute(
        f"SELECT TOTAL_HOUSING, TOTAL_GROUP_QUARTERS FROM {raw} WHERE GRID_ID = ?",
        [TOTAL_ROW_ID],
    ).fetchall()
    if len(trailers) > 1:
        raise CountFileError(f"{path.name}: {len(trailers)} {TOTAL_ROW_ID} rows")
    trailer = None
    if trailers:
        values = trailers[0]
        if not all(isinstance(v, str) and v.isascii() and v.isdigit() for v in values):
            raise CountFileError(f"{path.name}: malformed {TOTAL_ROW_ID} row {values}")
        trailer = CountTotals(int(values[0]), int(values[1]))

    numbers = " OR ".join(
        f"NOT regexp_full_match(coalesce({c}, ''), '{NUMBER_SQL_PATTERN}')"
        for c in ("TOTAL_HOUSING", "TOTAL_GROUP_QUARTERS", "AREALAND", "AREAWATER")
    )
    bad = con.execute(
        f"""
        SELECT * FROM {raw}
        WHERE GRID_ID IS DISTINCT FROM '{TOTAL_ROW_ID}'
          AND (NOT {grid_id_valid_sql("GRID_ID")} OR {numbers})
        LIMIT 5
        """
    ).fetchall()
    if bad:
        raise CountFileError(f"{path.name}: malformed rows, such as {bad}")

    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        SELECT
            GRID_ID AS grid_id,
            TOTAL_HOUSING::INTEGER AS housing_unit_addresses,
            TOTAL_GROUP_QUARTERS::INTEGER AS group_quarters_addresses,
            CASE WHEN coalesce(STATEUSPS_LIST, '') = '' THEN NULL
                 ELSE string_split(STATEUSPS_LIST, '{STATE_SEPARATOR}') END AS state_usps,
            CASE WHEN coalesce(STATEFP_LIST, '') = '' THEN NULL
                 ELSE string_split(STATEFP_LIST, '{STATE_SEPARATOR}') END AS state_fips,
            AREALAND::INTEGER AS land_area_m2,
            AREAWATER::INTEGER AS water_area_m2
        FROM {raw}
        WHERE GRID_ID IS DISTINCT FROM '{TOTAL_ROW_ID}'
        """
    )
    con.execute(f"DROP TABLE {raw}")

    rows, distinct, housing, group_quarters = one(
        con,
        f"""
        SELECT count(*), count(DISTINCT grid_id),
               coalesce(sum(housing_unit_addresses), 0),
               coalesce(sum(group_quarters_addresses), 0)
        FROM {table}
        """,
    )
    if rows != distinct:
        raise CountFileError(f"{path.name}: {rows - distinct} duplicate GRID_ID values")
    return CountFile(table, rows, CountTotals(int(housing), int(group_quarters)), trailer)
