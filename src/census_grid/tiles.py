"""Building a PMTiles archive of cells and blocks of cells.

At zoom levels from `CELL_ZOOM` up, each feature is one 1 km cell.
Below `CELL_ZOOM`, each feature is a block of cells,
2 by 2 at `CELL_ZOOM - 1`, 4 by 4 at `CELL_ZOOM - 2`, and so on,
aligned to the region's rows and columns,
with counts that are the sums of its cells.
A block's polygon is the rectangle from its first to its last row and column
that have a cell in the grid,
so it depends only on the grid and not on the counts,
and it never extends past the grid's cells.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import duckdb
import pyarrow.parquet as pq

from census_grid.db import quote
from census_grid.grid import (
    CELL_SIZE_M,
    CELL_ZOOM,
    MAX_ZOOM,
    MIN_ZOOM,
    GridOrigin,
    block_first_sql,
    block_index_sql,
    block_size_for_zoom,
)
from census_grid.parquet import InputError, check_region_metadata, read_metadata
from census_grid.regions import REGIONS, Region
from census_grid.release import Release
from census_grid.units import format_size

LAYER = "grid"
TILES_METADATA_KEY = "census_grid"
"""The key of this pipeline's own entry in the PMTiles JSON metadata."""
COORDINATE_DIGITS = 7
"""Decimal digits of longitude and latitude: about 1 cm.
Tile coordinates are much coarser at every zoom level."""

TIPPECANOE_OPTIONS = [
    f"--layer={LAYER}",
    # Keep every feature at every zoom level, whatever the tile size.
    "--drop-rate=1",
    "--no-feature-limit",
    "--no-tile-size-limit",
    "--no-tiny-polygon-reduction",
    "--no-line-simplification",
    "--read-parallel",
    "--force",
    "--quiet",
]

ATTRIBUTION = (
    '<a href="https://www.census.gov/geographies/grids.html">'
    "U.S. Census Bureau Statistical Grid</a>"
)


def tiles_name(release: Release, regions: list[Region]) -> str:
    """The archive's file name; it names the regions unless it has all of them."""
    if set(regions) == set(REGIONS):
        return f"grid_{release.label}.pmtiles"
    return f"grid_{release.label}_{'_'.join(r.slug for r in regions)}.pmtiles"


@dataclass(frozen=True)
class RegionFile:
    region: Region
    path: Path
    origin: GridOrigin
    crs: str
    """The region's CRS as PROJJSON text."""


def read_region_file(region: Region, path: Path, release: Release, grid_year: int) -> RegionFile:
    """Read a region file's grid origin and CRS.

    Raises `InputError` unless the file holds `region`, `release`, and `grid_year`.
    """
    check_region_metadata(path, region, release, grid_year)
    ours = read_metadata(path)
    metadata = pq.read_schema(path).metadata or {}
    if b"geo" not in metadata:
        raise InputError(f"{path.name}: no 'geo' metadata")
    geo = json.loads(metadata[b"geo"])
    crs = json.dumps(geo["columns"]["geometry"]["crs"])
    return RegionFile(region, path, GridOrigin(*ours["grid_origin"]), crs)


@dataclass(frozen=True)
class TileSettings:
    """The settings of a tile build, as recorded in the archive's metadata."""

    release: str
    grid_year: int
    regions: list[str]
    keep_empty: bool = False
    max_zoom: int = MAX_ZOOM
    min_zoom: int = MIN_ZOOM
    cell_zoom: int = CELL_ZOOM
    layer: str = LAYER

    def to_json(self) -> dict[str, object]:
        return dataclasses.asdict(self)


def zoom_ranges(min_zoom: int, cell_zoom: int, max_zoom: int) -> list[tuple[int, int, int]]:
    """Return (block size, first zoom, last zoom) for each block size."""
    ranges = [(1, cell_zoom, max_zoom)]
    for zoom in range(cell_zoom - 1, min_zoom - 1, -1):
        ranges.append((block_size_for_zoom(zoom, cell_zoom), zoom, zoom))
    return ranges


def features_sql(
    source: RegionFile, size: int, first_zoom: int, last_zoom: int, keep_empty: bool
) -> str:
    """SQL for one GeoJSON feature per block of `size` by `size` cells,
    in the shape that tippecanoe reads, with per-feature zoom levels.

    The polygon has the block's four corners, transformed to longitude and latitude.
    If the corners span more than 180 degrees of longitude,
    the polygon crosses the antimeridian,
    and its negative longitudes move past 180 so that its edges stay short;
    tippecanoe wraps such polygons correctly.
    """
    prefix = quote(source.region.prefix)
    crs = quote(source.crs)
    having = (
        ""
        if keep_empty
        else "HAVING sum(housing_unit_addresses) + sum(group_quarters_addresses) > 0"
    )

    def corner(x: str, y: str) -> str:
        return f"ST_Transform(ST_Point({x}, {y}), {crs}, 'EPSG:4326', true)"

    return f"""
        WITH blocks AS (
            SELECT
                {block_index_sql("grid_row", size)} AS block_row,
                {block_index_sql("grid_col", size)} AS block_col,
                {source.origin.x} + (min(grid_col) - 1) * {CELL_SIZE_M} AS x0,
                {source.origin.x} + max(grid_col) * {CELL_SIZE_M} AS x1,
                {source.origin.y} - max(grid_row) * {CELL_SIZE_M} AS y0,
                {source.origin.y} - (min(grid_row) - 1) * {CELL_SIZE_M} AS y1,
                coalesce(sum(housing_unit_addresses), 0)::INTEGER AS housing_unit_addresses,
                coalesce(sum(group_quarters_addresses), 0)::INTEGER AS group_quarters_addresses
            FROM read_parquet({quote(source.path)})
            GROUP BY ALL
            {having}
        ),
        corners AS (
            SELECT *, [{corner("x0", "y0")}, {corner("x1", "y0")},
                       {corner("x1", "y1")}, {corner("x0", "y1")}] AS ring
            FROM blocks
        ),
        lonlat AS (
            SELECT *,
                list_transform(ring, lambda p: ST_X(p)) AS raw_lons,
                list_transform(ring, lambda p: ST_Y(p)) AS lats
            FROM corners
        ),
        unwrapped AS (
            SELECT *,
                CASE WHEN list_max(raw_lons) - list_min(raw_lons) > 180
                     THEN list_transform(
                         raw_lons, lambda x: CASE WHEN x < 0 THEN x + 360 ELSE x END)
                     ELSE raw_lons END AS lons
            FROM lonlat
        )
        SELECT
            'Feature' AS type,
            struct_pack(minzoom := {first_zoom}, maxzoom := {last_zoom}) AS tippecanoe,
            struct_pack(
                grid_id := printf('%s_%04d_%04d', {prefix},
                                  {block_first_sql("block_row", size)},
                                  {block_first_sql("block_col", size)}),
                block_size := {size},
                housing_unit_addresses := housing_unit_addresses,
                group_quarters_addresses := group_quarters_addresses
            ) AS properties,
            ('{{"type":"Polygon","coordinates":[[' || array_to_string(
                list_transform([1, 2, 3, 4, 1], lambda i:
                    '[' || round(lons[i], {COORDINATE_DIGITS}) || ','
                        || round(lats[i], {COORDINATE_DIGITS}) || ']'),
                ',') || ']]}}')::JSON AS geometry
        FROM unwrapped
    """


def replace_file(source: Path, target: Path) -> None:
    """Copy `source` to a temporary file beside `target`, then rename it to `target`.

    The rename is atomic, also when `source` is on another volume,
    so `target` is either the old file or the complete new one."""
    with tempfile.NamedTemporaryFile(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp", delete=False
    ) as staged:
        staged_path = Path(staged.name)
    try:
        shutil.copyfile(source, staged_path)
        os.replace(staged_path, target)
    except BaseException:
        staged_path.unlink(missing_ok=True)
        raise


def _add_metadata(archive: Path, settings: dict[str, object]) -> None:
    """Add the build settings to the archive's JSON metadata."""
    shown = subprocess.run(
        ["pmtiles", "show", "--metadata", archive.name],
        cwd=archive.parent,
        capture_output=True,
        text=True,
        check=True,
    )
    metadata = json.loads(shown.stdout)
    metadata[TILES_METADATA_KEY] = settings
    edited = archive.with_name("metadata.json")
    edited.write_text(json.dumps(metadata))
    subprocess.run(
        ["pmtiles", "edit", archive.name, f"--metadata={edited.name}", "--quiet"],
        cwd=archive.parent,
        check=True,
    )
    edited.unlink()


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


@dataclass(frozen=True)
class TilesBuild:
    path: Path
    features: int
    geojson_bytes: int


def build_tiles(
    con: duckdb.DuckDBPyConnection,
    sources: list[RegionFile],
    release: Release,
    grid_year: int,
    output: Path,
    work_dir: Path,
    *,
    keep_empty: bool = False,
    min_zoom: int = MIN_ZOOM,
    cell_zoom: int = CELL_ZOOM,
    max_zoom: int = MAX_ZOOM,
) -> TilesBuild:
    """Write the features to line-delimited GeoJSON in `work_dir`,
    run tippecanoe on it, and remove the intermediate files.

    The archive is staged beside `output` and replaces it in one step,
    so that a failure never leaves a partial archive at `output`."""
    for tool in ("tippecanoe", "pmtiles"):
        if shutil.which(tool) is None:
            raise FileNotFoundError(f"{tool} is not installed; see the Brewfile")
    if not min_zoom <= cell_zoom <= max_zoom:
        raise ValueError(f"expected {min_zoom} <= {cell_zoom} <= {max_zoom}")
    work_dir.mkdir(parents=True, exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work_dir, prefix="tiles-") as tmp:
        geojson = Path(tmp) / "features.geojsonl"
        parts = [
            features_sql(source, size, first, last, keep_empty)
            for source in sources
            for size, first, last in zoom_ranges(min_zoom, cell_zoom, max_zoom)
        ]
        _log(f"writing features for {len(sources)} regions to {geojson}")
        union = " UNION ALL ".join(f"SELECT * FROM ({part})" for part in parts)
        con.execute(f"COPY ({union}) TO {quote(geojson)} (FORMAT json)")
        geojson_bytes = geojson.stat().st_size
        with geojson.open("rb") as f:
            features = sum(1 for _ in f)
        _log(f"wrote {features:,} features ({format_size(geojson_bytes)}); running tippecanoe")

        names = ", ".join(s.region.alias for s in sources)
        description = (
            f"Address counts of the U.S. Census Bureau Statistical Grid, release {release.label}, "
            f"for {names}. Zoom levels {cell_zoom} to {max_zoom} show 1 km cells; "
            f"each lower zoom level shows blocks of twice the edge length "
            f"whose counts are the sums of their cells. "
            + (
                "Cells and blocks without addresses are included."
                if keep_empty
                else "Cells and blocks without addresses are omitted."
            )
            + " Not endorsed by the U.S. Census Bureau."
        )
        partial = Path(tmp) / output.name
        command = [
            "tippecanoe",
            f"--output={partial.name}",
            f"--minimum-zoom={min_zoom}",
            f"--maximum-zoom={max_zoom}",
            f"--name=Census Statistical Grid {release.label}",
            f"--description={description}",
            f"--attribution={ATTRIBUTION}",
            "--temporary-directory=.",
            *TIPPECANOE_OPTIONS,
            geojson.name,
        ]
        # Run in the temporary directory, so that the command line that
        # tippecanoe records in the metadata has no machine-specific paths.
        subprocess.run(command, check=True, cwd=tmp)
        settings = TileSettings(
            release=release.label,
            grid_year=grid_year,
            regions=[s.region.alias for s in sources],
            keep_empty=keep_empty,
            max_zoom=max_zoom,
            min_zoom=min_zoom,
            cell_zoom=cell_zoom,
        )
        _add_metadata(partial, settings.to_json())
        geojson.unlink()
        replace_file(partial, output)
    return TilesBuild(output, features, geojson_bytes)
