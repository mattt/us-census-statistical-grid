"""Checks of the outputs against the source files and against each other."""

from __future__ import annotations

import gzip
import json
import math
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb
import mapbox_vector_tile
import pyarrow.parquet as pq
from pmtiles.reader import MmapSource, Reader

from census_grid.counts import load_counts
from census_grid.db import one, quote
from census_grid.grid import CELL_SIZE_M
from census_grid.parquet import GEOPARQUET_VERSION, METADATA_KEY, load_cells
from census_grid.regions import Region
from census_grid.tiles import LAYER, TILES_METADATA_KEY, RegionFile

GEOMETRY_TOLERANCE_M = 1e-6
"""How far a cell corner may be from the 1 km grid position, in meters."""

CENTROID_TOLERANCE_DEG = 1e-5
"""How far the Census centroid may be from the transformed center of the
cell's square, in degrees; the Census values have 6 decimal places."""

VALIDATOR = ["uvx", "--from", "geoparquet-io==1.8.0", "gpio", "check", "spec"]
"""The external GeoParquet validator."""

BOUNDS_MARGIN_DEG = 0.25
"""How far the archive's bounds may extend past the centers of the cells, in degrees."""

FULL_CHECK_MAX_ZOOM = 5
"""Tiles at zoom levels up to this one are all decoded and summed."""


@dataclass(frozen=True)
class Place:
    name: str
    lat: float
    lon: float


PLACES: dict[str, Place] = {
    "AK": Place("Anchorage, Alaska", 61.218, -149.900),
    "AS": Place("Pago Pago, American Samoa", -14.276, -170.702),
    "CONUS": Place("Portland, Oregon", 45.52, -122.68),
    "GUCNMI": Place("Hagåtña, Guam", 13.476, 144.749),
    "HIMOI": Place("Honolulu, Hawaii", 21.307, -157.858),
    "PRUSVI": Place("San Juan, Puerto Rico", 18.466, -66.106),
}
"""A known area in each region, for decoding tiles."""


@dataclass
class Report:
    title: str
    checks: list[tuple[bool, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def check(self, ok: bool, message: str) -> bool:
        self.checks.append((ok, message))
        return ok

    def note(self, message: str) -> None:
        self.notes.append(message)

    @property
    def ok(self) -> bool:
        return all(ok for ok, _ in self.checks)

    def print(self) -> None:
        failed = sum(1 for ok, _ in self.checks if not ok)
        status = "passed" if not failed else f"{failed} failed"
        print(f"{self.title}: {len(self.checks)} checks, {status}")
        for ok, message in self.checks:
            print(f"  {'ok  ' if ok else 'FAIL'} {message}")
        for message in self.notes:
            print(f"  note {message}")
        sys.stdout.flush()


def _sample(ids: list[str], limit: int = 10) -> str:
    more = f" and {len(ids) - limit} more" if len(ids) > limit else ""
    return ", ".join(ids[:limit]) + more


def verify_region(
    con: duckdb.DuckDBPyConnection,
    region: Region,
    path: Path,
    gpkg: Path,
    count_file: Path,
    *,
    validator: bool = True,
) -> Report:
    """Check one region's GeoParquet file against its GeoPackage and count file."""
    report = Report(f"{path.name}")
    cells = load_cells(con, gpkg)
    counts = load_counts(con, count_file)
    # Read the geometry as the stored WKB bytes, not as a DuckDB GEOMETRY.
    con.execute("SET enable_geoparquet_conversion = false")
    con.execute(f"CREATE OR REPLACE TEMP VIEW out AS SELECT * FROM read_parquet({quote(path)})")
    (rows,) = one(con, "SELECT count(*) FROM out")

    report.check(
        rows == cells.rows == counts.rows,
        f"row counts: GeoParquet {rows:,}, GeoPackage {cells.rows:,}, count file {counts.rows:,}",
    )
    (distinct,) = one(con, "SELECT count(DISTINCT grid_id) FROM out")
    report.check(distinct == rows, f"{distinct:,} distinct GRID_ID values in {rows:,} rows")

    cells_only = [
        r[0]
        for r in con.execute(
            "SELECT grid_id FROM cells ANTI JOIN counts USING (grid_id) ORDER BY 1"
        ).fetchall()
    ]
    counts_only = [
        r[0]
        for r in con.execute(
            "SELECT grid_id FROM counts ANTI JOIN cells USING (grid_id) ORDER BY 1"
        ).fetchall()
    ]
    report.check(
        not cells_only,
        f"{len(cells_only):,} cells without a count row"
        + (f": {_sample(cells_only)}" if cells_only else ""),
    )
    report.check(
        not counts_only,
        f"{len(counts_only):,} count rows without a cell"
        + (f": {_sample(counts_only)}" if counts_only else ""),
    )
    out_only = [
        r[0]
        for r in con.execute("SELECT grid_id FROM out ANTI JOIN cells USING (grid_id)").fetchall()
    ]
    report.check(not out_only, f"{len(out_only):,} GeoParquet rows not in the GeoPackage")

    housing, group_quarters = one(
        con,
        "SELECT coalesce(sum(housing_unit_addresses), 0), "
        "coalesce(sum(group_quarters_addresses), 0) FROM out",
    )
    report.check(
        (housing, group_quarters)
        == (
            counts.totals.housing_unit_addresses,
            counts.totals.group_quarters_addresses,
        ),
        f"sums: housing-unit addresses {housing:,} and group-quarters addresses "
        f"{group_quarters:,}; count file rows {counts.totals.housing_unit_addresses:,} and "
        f"{counts.totals.group_quarters_addresses:,}",
    )
    if counts.trailer is None:
        report.check(False, "the count file has no TOTAL row")
    else:
        report.check(
            counts.trailer == counts.totals,
            f"count file TOTAL row: {counts.trailer.housing_unit_addresses:,} and "
            f"{counts.trailer.group_quarters_addresses:,}",
        )

    (mismatched,) = one(
        con,
        """
        SELECT count(*) FROM out JOIN counts AS c USING (grid_id)
        WHERE out.housing_unit_addresses IS DISTINCT FROM c.housing_unit_addresses
           OR out.group_quarters_addresses IS DISTINCT FROM c.group_quarters_addresses
           OR out.state_usps IS DISTINCT FROM c.state_usps
           OR out.state_fips IS DISTINCT FROM c.state_fips
           OR out.land_area_m2 IS DISTINCT FROM c.land_area_m2
           OR out.water_area_m2 IS DISTINCT FROM c.water_area_m2
        """,
    )
    report.check(mismatched == 0, f"{mismatched:,} rows differ from the count file")

    (mismatched,) = one(
        con,
        """
        SELECT count(*) FROM out JOIN cells AS c USING (grid_id)
        WHERE out.geometry <> ST_AsWKB(c.geom)::BLOB
           OR out.centroid_lon <> c.centlon::DOUBLE
           OR out.centroid_lat <> c.centlat::DOUBLE
        """,
    )
    report.check(
        mismatched == 0,
        f"{mismatched:,} rows differ from the GeoPackage in geometry or centroid",
    )

    (mismatched,) = one(
        con,
        f"""
        SELECT count(*) FROM out
        WHERE region <> {quote(region.alias)}
           OR substr(grid_id, 1, 2) <> {quote(region.prefix)}
           OR grid_row <> substr(grid_id, 4, 4)::INTEGER
           OR grid_col <> substr(grid_id, 9, 4)::INTEGER
        """,
    )
    report.check(
        mismatched == 0,
        f"{mismatched:,} rows with a region, row, or column that does not match the GRID_ID",
    )

    _check_geometry(con, report, path)
    _check_metadata(report, path, cells.projjson)
    if validator:
        _run_validator(report, path)
    con.execute("DROP VIEW out")
    con.execute("DROP TABLE cells")
    con.execute("DROP TABLE counts")
    return report


def _check_geometry(con: duckdb.DuckDBPyConnection, report: Report, path: Path) -> None:
    metadata = pq.read_schema(path).metadata or {}
    ours = json.loads(metadata[METADATA_KEY])
    crs = json.dumps(json.loads(metadata[b"geo"])["columns"]["geometry"]["crs"])
    ox, oy = ours["grid_origin"]
    tol = GEOMETRY_TOLERANCE_M
    size = CELL_SIZE_M
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE shapes AS
        SELECT grid_id, grid_row, grid_col, centroid_lon, centroid_lat, bbox,
               ST_GeomFromWKB(geometry) AS g
        FROM out
        """
    )
    bad = [
        r[0]
        for r in con.execute(
            f"""
            SELECT grid_id FROM shapes
            WHERE ST_GeometryType(g) <> 'POLYGON' OR ST_NPoints(g) <> 5
               OR ST_NumInteriorRings(g) <> 0
               OR abs(ST_XMax(g) - ST_XMin(g) - {size}) > {tol}
               OR abs(ST_YMax(g) - ST_YMin(g) - {size}) > {tol}
               OR abs(ST_Area(g) - {size * size}) > {tol * size * 4}
               OR NOT ST_Equals(g, ST_MakeEnvelope(ST_XMin(g), ST_YMin(g), ST_XMax(g), ST_YMax(g)))
            ORDER BY 1
            """
        ).fetchall()
    ]
    report.check(
        not bad,
        f"{len(bad):,} polygons that are not a 1 km square, axis-aligned in the "
        f"region's projection, within {tol} m" + (f": {_sample(bad)}" if bad else ""),
    )
    bad = [
        r[0]
        for r in con.execute(
            f"""
            SELECT grid_id FROM shapes
            WHERE abs(ST_XMin(g) - ({ox} + (grid_col - 1) * {size})) > {tol}
               OR abs(ST_YMax(g) - ({oy} - (grid_row - 1) * {size})) > {tol}
            ORDER BY 1
            """
        ).fetchall()
    ]
    report.check(
        not bad,
        f"{len(bad):,} polygons away from the position of their row and column "
        f"(origin {ox:.0f}, {oy:.0f})" + (f": {_sample(bad)}" if bad else ""),
    )
    (bad_bbox,) = one(
        con,
        """
        SELECT count(*) FROM shapes
        WHERE bbox.xmin <> ST_XMin(g) OR bbox.ymin <> ST_YMin(g)
           OR bbox.xmax <> ST_XMax(g) OR bbox.ymax <> ST_YMax(g)
        """,
    )
    report.check(bad_bbox == 0, f"{bad_bbox:,} bbox values that differ from the polygon's bounds")
    (worst,) = one(
        con,
        f"""
        SELECT max(greatest(abs(ST_X(c) - centroid_lon), abs(ST_Y(c) - centroid_lat)))
        FROM (SELECT centroid_lon, centroid_lat,
                     ST_Transform(ST_Centroid(g), {quote(crs)}, 'EPSG:4326', true) AS c
              FROM shapes)
        """,
    )
    report.check(
        worst <= CENTROID_TOLERANCE_DEG,
        f"Census centroids match the transformed square centers within {worst:.2e} degrees "
        f"(tolerance {CENTROID_TOLERANCE_DEG:.0e})",
    )
    con.execute("DROP TABLE shapes")


def _check_metadata(report: Report, path: Path, projjson: dict[str, Any]) -> None:
    file = pq.ParquetFile(path)
    geo = json.loads((file.schema_arrow.metadata or {})[b"geo"])
    column = geo["columns"]["geometry"]
    report.check(
        geo["version"] == GEOPARQUET_VERSION
        and column["encoding"] == "WKB"
        and column["geometry_types"] == ["Polygon"]
        and "bbox" in column.get("covering", {}),
        f"geo metadata: version {geo['version']}, WKB polygons, bbox covering",
    )
    report.check(column["crs"] == projjson, "geo metadata CRS equals the GeoPackage's PROJJSON")
    metadata = file.metadata
    sizes = [metadata.row_group(i).num_rows for i in range(metadata.num_row_groups)]
    codecs = {
        metadata.row_group(i).column(j).compression
        for i in range(metadata.num_row_groups)
        for j in range(metadata.num_columns)
    }
    report.check(codecs == {"ZSTD"}, f"compression: {', '.join(sorted(codecs))}")
    report.note(
        f"{metadata.num_row_groups} row groups of up to {max(sizes):,} rows; "
        f"{path.stat().st_size:,} bytes"
    )


def _run_validator(report: Report, path: Path) -> None:
    if shutil.which(VALIDATOR[0]) is None:
        report.check(False, f"GeoParquet validator: {VALIDATOR[0]} is not installed")
        return
    result = subprocess.run([*VALIDATOR, str(path)], capture_output=True, text=True)
    lines = [line.strip() for line in (result.stdout + result.stderr).splitlines() if line.strip()]
    summary = next((line for line in reversed(lines) if line), "")
    report.check(
        result.returncode == 0,
        f"GeoParquet validator ({' '.join(VALIDATOR[2:])}) exit {result.returncode}: {summary}",
    )
    if result.returncode != 0:
        for line in lines[-20:]:
            report.note(f"validator: {line}")


def verify_counts_file(
    con: duckdb.DuckDBPyConnection, path: Path, region_files: list[Path]
) -> Report:
    """Check the counts file against the regions' GeoParquet files."""
    report = Report(path.name)
    files = "[" + ", ".join(quote(p) for p in region_files) + "]"
    a = one(
        con,
        f"SELECT count(*), sum(housing_unit_addresses), sum(group_quarters_addresses) "
        f"FROM read_parquet({quote(path)})",
    )
    b = one(
        con,
        f"SELECT count(*), sum(housing_unit_addresses), sum(group_quarters_addresses) "
        f"FROM read_parquet({files})",
    )
    report.check(
        a == b,
        f"rows and sums: counts file {a[0]:,}, {a[1]:,}, {a[2]:,}; "
        f"region files {b[0]:,}, {b[1]:,}, {b[2]:,}",
    )
    (differ,) = one(
        con,
        f"""
        SELECT count(*) FROM (
            (SELECT * EXCLUDE (geometry, bbox) FROM read_parquet({files})
             EXCEPT ALL SELECT * FROM read_parquet({quote(path)}))
            UNION ALL
            (SELECT * FROM read_parquet({quote(path)})
             EXCEPT ALL SELECT * EXCLUDE (geometry, bbox) FROM read_parquet({files})))
        """,
    )
    report.check(differ == 0, f"{differ:,} rows differ from the region files")
    return report


# Tiles


def tile_for(lon: float, lat: float, zoom: int) -> tuple[int, int]:
    """Return the (x, y) of the Web Mercator tile that holds a point."""
    n = 2**zoom
    x = int((lon + 180.0) / 360.0 * n)
    lat_r = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


def tile_bounds(x: int, y: int, zoom: int) -> tuple[float, float, float, float]:
    """Return (west, south, east, north) of a tile in degrees."""
    n = 2**zoom

    def lat(row: float) -> float:
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * row / n))))

    return x / n * 360.0 - 180.0, lat(y + 1), (x + 1) / n * 360.0 - 180.0, lat(y)


@dataclass(frozen=True)
class Feature:
    grid_id: str
    block_size: int
    housing_unit_addresses: int
    group_quarters_addresses: int


def decode_tile(data: bytes) -> list[Feature]:
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    layers = mapbox_vector_tile.decode(data)
    features = []
    for feature in layers.get(LAYER, {}).get("features", []):
        p = feature["properties"]
        features.append(
            Feature(
                p["grid_id"],
                int(p["block_size"]),
                int(p["housing_unit_addresses"]),
                int(p["group_quarters_addresses"]),
            )
        )
    return features


class TileReader:
    def __init__(self, path: Path) -> None:
        self._file = path.open("rb")
        self._reader = Reader(MmapSource(self._file))

    def header(self) -> dict[str, Any]:
        return self._reader.header()

    def metadata(self) -> dict[str, Any]:
        return self._reader.metadata()

    def features(self, zoom: int, x: int, y: int) -> list[Feature]:
        data = self._reader.get(zoom, x, y)
        return decode_tile(data) if data else []

    def close(self) -> None:
        self._file.close()


def _unique(features: Iterator[Feature]) -> tuple[dict[str, Feature], int]:
    """Merge the features of several tiles, and count conflicts.

    A feature near a tile edge appears in each tile it touches,
    and each copy must have the same values.
    """
    merged: dict[str, Feature] = {}
    conflicts = 0
    for feature in features:
        old = merged.setdefault(feature.grid_id, feature)
        if old != feature:
            conflicts += 1
    return merged, conflicts


def _conflicts(n: int) -> str:
    return f"; {n} features whose copies in adjacent tiles differ" if n else ""


def _expected_blocks_sql(
    source: RegionFile, size: int, keep_empty: bool, area: str | None = None
) -> str:
    """SQL for the expected features of `size` by `size` cells, from the GeoParquet file.

    With `area`, a condition on the cells' columns,
    only the blocks that hold a cell that meets the condition.
    """
    prefix = quote(source.region.prefix)
    having = (
        ""
        if keep_empty
        else "HAVING sum(housing_unit_addresses) + sum(group_quarters_addresses) > 0"
    )
    semi = (
        f"SEMI JOIN (SELECT DISTINCT block_row, block_col FROM cells WHERE {area}) "
        "USING (block_row, block_col)"
        if area
        else ""
    )
    return f"""
        WITH cells AS (
            SELECT *, (grid_row - 1) // {size} AS block_row, (grid_col - 1) // {size} AS block_col
            FROM read_parquet({quote(source.path)})
        )
        SELECT printf('%s_%04d_%04d', {prefix},
                      block_row * {size} + 1, block_col * {size} + 1) AS grid_id,
               coalesce(sum(housing_unit_addresses), 0) AS housing_unit_addresses,
               coalesce(sum(group_quarters_addresses), 0) AS group_quarters_addresses
        FROM cells
        {semi}
        GROUP BY block_row, block_col
        {having}
    """


def verify_tiles(con: duckdb.DuckDBPyConnection, path: Path, sources: list[RegionFile]) -> Report:
    """Check a PMTiles archive against the GeoParquet files it came from."""
    report = Report(path.name)
    reader = TileReader(path)
    try:
        settings = _check_tiles_metadata(report, path, reader, sources)
        if settings is None:
            return report
        keep_empty = settings["keep_empty"]
        cell_zoom = settings["cell_zoom"]
        max_zoom = settings["max_zoom"]

        def size_at(zoom: int) -> int:
            return 2 ** max(0, cell_zoom - zoom)

        # Every tile at low zoom levels: no feature is dropped,
        # and the sums over the whole archive are the true totals.
        files = "[" + ", ".join(quote(s.path) for s in sources) + "]"
        totals = one(
            con,
            "SELECT sum(housing_unit_addresses), sum(group_quarters_addresses) "
            f"FROM read_parquet({files})",
        )
        for zoom in range(settings["min_zoom"], min(FULL_CHECK_MAX_ZOOM, max_zoom) + 1):
            start = time.monotonic()
            n = 2**zoom
            features, conflicts = _unique(
                f for x in range(n) for y in range(n) for f in reader.features(zoom, x, y)
            )
            got = (
                sum(f.housing_unit_addresses for f in features.values()),
                sum(f.group_quarters_addresses for f in features.values()),
            )
            expected = 0
            for source in sources:
                (count,) = one(
                    con,
                    "SELECT count(*) FROM "
                    f"({_expected_blocks_sql(source, size_at(zoom), keep_empty)})",
                )
                expected += count
            sizes = {f.block_size for f in features.values()}
            report.check(
                got == tuple(totals)
                and len(features) == expected
                and sizes <= {size_at(zoom)}
                and not conflicts,
                f"zoom {zoom}, all tiles: {len(features):,} blocks of {size_at(zoom)} by "
                f"{size_at(zoom)} cells (expected {expected:,}); sums {got[0]:,} and {got[1]:,} "
                f"(GeoParquet {totals[0]:,} and {totals[1]:,}){_conflicts(conflicts)} "
                f"[{time.monotonic() - start:.1f} s]",
            )

        # A known area in each region: each feature's counts equal
        # the sums of its cells, and no block with addresses is missing.
        for source in sources:
            place = PLACES[source.region.alias]
            for zoom in range(settings["min_zoom"], max_zoom + 1):
                _check_place(con, report, reader, source, place, zoom, size_at(zoom), keep_empty)
    finally:
        reader.close()
    return report


def _check_place(
    con: duckdb.DuckDBPyConnection,
    report: Report,
    reader: TileReader,
    source: RegionFile,
    place: Place,
    zoom: int,
    size: int,
    keep_empty: bool,
) -> None:
    cx, cy = tile_for(place.lon, place.lat, zoom)
    n = 2**zoom
    tiles = sorted(
        {((cx + dx) % n, cy + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if 0 <= cy + dy < n}
    )
    where = f"{place.name}, zoom {zoom}"
    decoded, conflicts = _unique(f for x, y in tiles for f in reader.features(zoom, x, y))
    ours = {k: f for k, f in decoded.items() if k.startswith(source.region.prefix + "_")}

    # The area: the 3 by 3 tiles, as longitude and latitude bounds.
    west = min(tile_bounds(x, y, zoom)[0] for x, y in tiles)
    east = max(tile_bounds(x, y, zoom)[2] for x, y in tiles)
    south = min(tile_bounds(x, y, zoom)[1] for x, y in tiles)
    north = max(tile_bounds(x, y, zoom)[3] for x, y in tiles)
    lon_filter = (
        f"centroid_lon BETWEEN {west} AND {east}"
        if west < east
        else f"(centroid_lon >= {west} OR centroid_lon <= {east})"
    )

    con.execute("CREATE OR REPLACE TEMP TABLE decoded (grid_id VARCHAR, h BIGINT, g BIGINT)")
    if ours:
        con.executemany(
            "INSERT INTO decoded VALUES (?, ?, ?)",
            [
                [f.grid_id, f.housing_unit_addresses, f.group_quarters_addresses]
                for f in ours.values()
            ],
        )
    in_area = f"{lon_filter} AND centroid_lat BETWEEN {south} AND {north}"
    con.execute(
        "CREATE OR REPLACE TEMP TABLE expected AS "
        + _expected_blocks_sql(source, size, keep_empty, in_area)
    )
    missing = [
        r[0]
        for r in con.execute(
            "SELECT grid_id FROM expected ANTI JOIN decoded USING (grid_id) ORDER BY 1"
        ).fetchall()
    ]

    # Sums of the cells of every decoded block, including blocks in the tile buffers.
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE truth AS
        SELECT d.grid_id, d.h, d.g,
               coalesce(sum(p.housing_unit_addresses), 0) AS cell_h,
               coalesce(sum(p.group_quarters_addresses), 0) AS cell_g,
               count(p.grid_id) AS cells
        FROM decoded AS d
        LEFT JOIN read_parquet({quote(source.path)}) AS p
          ON p.grid_row - substr(d.grid_id, 4, 4)::INTEGER BETWEEN 0 AND {size - 1}
         AND p.grid_col - substr(d.grid_id, 9, 4)::INTEGER BETWEEN 0 AND {size - 1}
        GROUP BY ALL
        """
    )
    wrong = [
        r[0]
        for r in con.execute(
            "SELECT grid_id FROM truth WHERE h <> cell_h OR g <> cell_g ORDER BY 1"
        ).fetchall()
    ]
    h, g, cell_h, cell_g, cells = one(
        con,
        "SELECT coalesce(sum(h), 0), coalesce(sum(g), 0), coalesce(sum(cell_h), 0), "
        "coalesce(sum(cell_g), 0), coalesce(sum(cells), 0) FROM truth",
    )
    report.check(
        not missing and not wrong and not conflicts and len(ours) > 0,
        f"{where}: {len(ours):,} features of {size} by {size} cells in {len(tiles)} tiles; "
        f"sums {h:,} and {g:,}; their {cells:,} cells in the GeoParquet sum to "
        f"{cell_h:,} and {cell_g:,}; "
        f"{len(wrong)} with wrong counts, {len(missing)} missing{_conflicts(conflicts)}"
        + (f": {_sample(wrong + missing)}" if wrong or missing else ""),
    )
    if size == 1:
        # At cell zoom levels, compare each cell's ID and counts directly.
        (differ,) = one(
            con,
            f"""
            SELECT count(*) FROM decoded AS d
            LEFT JOIN read_parquet({quote(source.path)}) AS p USING (grid_id)
            WHERE p.grid_id IS NULL OR d.h <> p.housing_unit_addresses
               OR d.g <> p.group_quarters_addresses
            """,
        )
        report.check(
            differ == 0,
            f"{where}: {differ} cells whose ID or counts differ from the GeoParquet row",
        )
    for table in ("decoded", "expected", "truth"):
        con.execute(f"DROP TABLE {table}")


def _check_tiles_metadata(
    report: Report, path: Path, reader: TileReader, sources: list[RegionFile]
) -> dict[str, Any] | None:
    result = subprocess.run(
        ["pmtiles", "show", "--header-json", str(path)], capture_output=True, text=True
    )
    if not report.check(result.returncode == 0, f"pmtiles show exit {result.returncode}"):
        report.note(result.stderr.strip())
        return None
    header = json.loads(result.stdout)
    metadata = json.loads(
        subprocess.run(
            ["pmtiles", "show", "--metadata", str(path)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    settings = metadata.get(TILES_METADATA_KEY)
    if not report.check(settings is not None, f"metadata has the {TILES_METADATA_KEY!r} key"):
        return None
    report.note(f"build settings: {json.dumps(settings)}")
    report.check(
        header["minzoom"] == settings["min_zoom"] and header["maxzoom"] == settings["max_zoom"],
        f"zoom range {header['minzoom']} to {header['maxzoom']} "
        f"(expected {settings['min_zoom']} to {settings['max_zoom']})",
    )
    report.check(
        header["tile_type"] == "mvt" and header["tile_compression"] == "gzip",
        f"tile type {header['tile_type']}, compression {header['tile_compression']}",
    )
    report.check(
        sorted(settings["regions"]) == sorted(s.region.alias for s in sources),
        f"regions: {', '.join(settings['regions'])}",
    )

    layers = metadata.get("vector_layers", [])
    expected_fields = {
        "grid_id": "String",
        "block_size": "Number",
        "housing_unit_addresses": "Number",
        "group_quarters_addresses": "Number",
    }
    fields = layers[0].get("fields") if len(layers) == 1 else None
    report.check(
        len(layers) == 1 and layers[0]["id"] == LAYER and fields == expected_fields,
        f"layers: {[(layer['id'], layer.get('fields')) for layer in layers]}",
    )

    # The bounds must hold the centroid of every cell with addresses (or every cell,
    # with keep_empty), and lie within the extent of all the regions' cells,
    # because a block's rectangle spans the grid cells of its rows and columns.
    con = duckdb.connect()
    files = "[" + ", ".join(quote(s.path) for s in sources) + "]"
    where = (
        ""
        if settings["keep_empty"]
        else "WHERE housing_unit_addresses + group_quarters_addresses > 0"
    )
    extent = "min(centroid_lon), min(centroid_lat), max(centroid_lon), max(centroid_lat)"
    inner = one(con, f"SELECT {extent} FROM read_parquet({files}) {where}")
    outer = one(con, f"SELECT {extent} FROM read_parquet({files})")
    bounds = header["bounds"]
    # A large block's rectangle has straight edges in the region's projection,
    # so its corners can reach a little past the extent of the cell centers.
    margin = BOUNDS_MARGIN_DEG
    holds = (
        bounds[0] <= inner[0]
        and bounds[1] <= inner[1]
        and bounds[2] >= inner[2]
        and bounds[3] >= inner[3]
    )
    # A feature that crosses the antimeridian widens the bounds to the whole world.
    whole_world = bounds[0] <= -180 and bounds[2] >= 180
    within = (
        (whole_world or (bounds[0] >= outer[0] - margin and bounds[2] <= outer[2] + margin))
        and bounds[1] >= outer[1] - margin
        and bounds[3] <= outer[3] + margin
    )
    report.check(
        holds and within,
        f"bounds {[round(b, 4) for b in bounds]} hold the centroids of the included cells "
        f"{[round(v, 4) for v in inner]} and lie within {margin} degrees of the centroids "
        f"of all cells {[round(v, 4) for v in outer]}",
    )
    return settings
