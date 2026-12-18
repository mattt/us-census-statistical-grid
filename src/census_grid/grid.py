"""`GRID_ID` parsing and formatting, and the arithmetic for blocks of cells.

A `GRID_ID` has the form `PP_RRRR_CCCC`: a two-character region prefix,
a zero-padded row, and a zero-padded column.
Rows count from 1 at the north edge of the region's grid
and increase to the south;
columns count from 1 at the west edge and increase to the east.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from census_grid.regions import Region, region_for_prefix

CELL_SIZE_M = 1000
"""The edge length of one grid cell, in meters of the region's projection."""

MIN_ZOOM = 0
CELL_ZOOM = 9
"""The first tile zoom level that shows single cells."""
MAX_ZOOM = 10

GRID_ID_PATTERN = re.compile(r"^([A-Z]{2})_(\d{4})_(\d{4})$")
GRID_ID_SQL_PATTERN = r"^[A-Z]{2}_[0-9]{4}_[0-9]{4}$"


def grid_id_valid_sql(expr: str) -> str:
    """A SQL condition that is true when `expr` is a well-formed `GRID_ID`
    with a row and a column of at least 1, and false when it is null."""
    return (
        f"coalesce(regexp_full_match({expr}, '{GRID_ID_SQL_PATTERN}')"
        f" AND substr({expr}, 4, 4) <> '0000' AND substr({expr}, 9, 4) <> '0000', false)"
    )


def block_index_sql(expr: str, size: int) -> str:
    """SQL for the block index of a row or column number, as `block_for_cell` computes it."""
    return f"(({expr} - 1) // {size})"


def block_first_sql(expr: str, size: int) -> str:
    """SQL for the first row or column of a block index, as `Block.first_row` computes it."""
    return f"({expr} * {size} + 1)"


@dataclass(frozen=True, order=True)
class GridId:
    """A parsed `GRID_ID`."""

    prefix: str
    row: int
    col: int

    @property
    def region(self) -> Region:
        return region_for_prefix(self.prefix)

    def __str__(self) -> str:
        return format_grid_id(self.prefix, self.row, self.col)


def parse_grid_id(value: str) -> GridId:
    """Parse a `GRID_ID` such as `CN_2934_4648`.

    Raises `ValueError` if the value is not 12 characters in the form
    `PP_RRRR_CCCC`, if the prefix is not a known region,
    or if the row or column is zero.
    """
    match = GRID_ID_PATTERN.match(value)
    if match is None:
        raise ValueError(f"malformed GRID_ID {value!r}; expected PP_RRRR_CCCC")
    prefix, row, col = match.group(1), int(match.group(2)), int(match.group(3))
    region_for_prefix(prefix)
    if row < 1 or col < 1:
        raise ValueError(f"GRID_ID {value!r} has a zero row or column")
    return GridId(prefix, row, col)


def format_grid_id(prefix: str, row: int, col: int) -> str:
    """Format a `GRID_ID` from its parts, such as `CN_2934_4648`."""
    if len(prefix) != 2:
        raise ValueError(f"GRID_ID prefix must be 2 characters, not {prefix!r}")
    if not (1 <= row <= 9999 and 1 <= col <= 9999):
        raise ValueError(f"row and column must be from 1 to 9999, not {row}, {col}")
    return f"{prefix}_{row:04d}_{col:04d}"


@dataclass(frozen=True)
class Block:
    """A square block of `size` by `size` cells, aligned to the region's grid.

    Block (0, 0) holds rows 1 to `size` and columns 1 to `size`.
    """

    size: int
    block_row: int
    block_col: int

    @property
    def first_row(self) -> int:
        """The row of the block's northwest cell."""
        return self.block_row * self.size + 1

    @property
    def first_col(self) -> int:
        """The column of the block's northwest cell."""
        return self.block_col * self.size + 1

    def contains(self, row: int, col: int) -> bool:
        return block_for_cell(row, col, self.size) == self


def block_for_cell(row: int, col: int, size: int) -> Block:
    """Return the block of `size` by `size` cells that holds a cell."""
    if size < 1:
        raise ValueError(f"block size must be at least 1, not {size}")
    if row < 1 or col < 1:
        raise ValueError(f"row and column must be at least 1, not {row}, {col}")
    return Block(size, (row - 1) // size, (col - 1) // size)


def block_size_for_zoom(zoom: int, cell_zoom: int) -> int:
    """Return the block size in cells for a tile zoom level.

    Zoom levels at or above `cell_zoom` show single cells.
    Each zoom level below it doubles the block's edge,
    so that a block covers about the same number of pixels at every zoom.
    """
    if zoom < 0:
        raise ValueError(f"zoom must not be negative, not {zoom}")
    return 2 ** max(0, cell_zoom - zoom)


@dataclass(frozen=True)
class GridOrigin:
    """The projected coordinates of the northwest corner of row 1, column 1."""

    x: float
    y: float

    def cell_bounds(self, row: int, col: int, size: int = 1) -> tuple[float, float, float, float]:
        """Return (xmin, ymin, xmax, ymax) of a cell or of a block's square.

        For a block, pass its northwest cell and its size.
        """
        xmin = self.x + (col - 1) * CELL_SIZE_M
        ymax = self.y - (row - 1) * CELL_SIZE_M
        return (xmin, ymax - size * CELL_SIZE_M, xmin + size * CELL_SIZE_M, ymax)

    @classmethod
    def from_cell(cls, row: int, col: int, xmin: float, ymax: float) -> GridOrigin:
        """Derive the origin from one cell's position and its corner."""
        return cls(xmin - (col - 1) * CELL_SIZE_M, ymax + (row - 1) * CELL_SIZE_M)
