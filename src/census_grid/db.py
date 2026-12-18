"""Helpers for DuckDB connections."""

from __future__ import annotations

from pathlib import Path

import duckdb

DEFAULT_MEMORY_LIMIT = "4GB"


def connect(
    temp_dir: Path | None = None, memory_limit: str = DEFAULT_MEMORY_LIMIT
) -> duckdb.DuckDBPyConnection:
    """Open an in-memory DuckDB database with the spatial extension loaded.

    DuckDB keeps its memory use near `memory_limit`,
    and writes the data that does not fit to `temp_dir`.
    """
    config: dict[str, str | bool | int | float | list[str]] = {"memory_limit": memory_limit}
    if temp_dir is not None:
        temp_dir.mkdir(parents=True, exist_ok=True)
        config["temp_directory"] = str(temp_dir)
    con = duckdb.connect(config=config)
    con.install_extension("spatial")
    con.load_extension("spatial")
    return con


def quote(value: str | Path) -> str:
    """Quote a string or path as a SQL string literal."""
    return "'" + str(value).replace("'", "''") + "'"


def one(con: duckdb.DuckDBPyConnection, sql: str, params: list | None = None) -> tuple:
    """Run a query that returns exactly one row, and return that row.

    The result is fetched to its end,
    because DuckDB refuses new work while a result is unfinished.
    """
    rows = con.execute(sql, params or []).fetchall()
    if len(rows) != 1:
        raise ValueError(f"expected one row, got {len(rows)}")
    return rows[0]
