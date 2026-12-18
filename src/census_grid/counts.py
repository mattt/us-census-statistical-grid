"""Parsing the Address Count Listing Files.

Each file is pipe-delimited with a header row,
and ends with a `TOTAL` row that holds the sums of the two count columns.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import duckdb

from census_grid.db import one, quote
from census_grid.grid import GRID_ID_SQL_PATTERN

CENSUS_COLUMNS = (
    "GRID_ID",
    "TOTAL_HOUSING",
    "TOTAL_GROUP_QUARTERS",
    "STATEUSPS_LIST",
    "STATEFP_LIST",
    "AREALAND",
    "AREAWATER",
)

COLUMN_NAMES = {
    "GRID_ID": "grid_id",
    "TOTAL_HOUSING": "housing_unit_addresses",
    "TOTAL_GROUP_QUARTERS": "group_quarters_addresses",
    "STATEUSPS_LIST": "state_usps",
    "STATEFP_LIST": "state_fips",
    "AREALAND": "land_area_m2",
    "AREAWATER": "water_area_m2",
}
"""How the Census Bureau's column names map to the output column names."""

TOTAL_ROW_ID = "TOTAL"
STATE_SEPARATOR = "-"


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
    Raises `CountFileError` if the header, an ID, or a number is malformed.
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
        try:
            trailer = CountTotals(int(trailers[0][0]), int(trailers[0][1]))
        except (TypeError, ValueError) as error:
            raise CountFileError(
                f"{path.name}: malformed {TOTAL_ROW_ID} row {trailers[0]}"
            ) from error

    bad = con.execute(
        f"""
        SELECT * FROM {raw}
        WHERE GRID_ID <> '{TOTAL_ROW_ID}' AND (
            NOT regexp_full_match(coalesce(GRID_ID, ''), '{GRID_ID_SQL_PATTERN}')
            OR TRY_CAST(TOTAL_HOUSING AS INTEGER) IS NULL
            OR TRY_CAST(TOTAL_GROUP_QUARTERS AS INTEGER) IS NULL
            OR TRY_CAST(AREALAND AS INTEGER) IS NULL
            OR TRY_CAST(AREAWATER AS INTEGER) IS NULL)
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
        WHERE GRID_ID <> '{TOTAL_ROW_ID}'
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
