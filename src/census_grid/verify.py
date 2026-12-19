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

from census_grid.checksums import SUMS_NAME, output_files, parse_sums, sha256
from census_grid.counts import CENSUS_COLUMNS, TOTAL_ROW_ID, load_counts
from census_grid.db import one, quote
from census_grid.grid import (
    CELL_SIZE_M,
    GRID_ID_PATTERN,
    block_first_sql,
    block_for_cell,
    block_index_sql,
    block_size_for_zoom,
    parse_grid_id,
)
from census_grid.parquet import (
    ATTRIBUTE_FIELDS,
    GEOPARQUET_VERSION,
    METADATA_KEY,
    InputError,
    check_region_metadata,
    load_cells,
    read_metadata,
)
from census_grid.regions import REGIONS, Region
from census_grid.release import Release
from census_grid.tiles import LAYER, TILES_METADATA_KEY, RegionFile, TileSettings
from census_grid.units import format_size

GEOMETRY_TOLERANCE_M = 1e-6
"""How far a cell corner may be from the 1 km grid position, in meters."""

CENTROID_TOLERANCE_DEG = 1e-5
"""How far the Census centroid may be from the transformed center of the
cell's square, in degrees; the Census values have 6 decimal places."""

VALIDATOR = ["uvx", "--from", "geoparquet-io==1.8.0", "gpio", "check", "spec"]
"""The external GeoParquet validator."""

BOUNDS_TOLERANCE_DEG = 1e-5
"""How far the archive's bounds may differ from the extent of the expected
features' corners, in degrees; tippecanoe stores bounds with 6 decimal places."""

POSITION_TOLERANCE_UNITS = 3
"""How far a decoded polygon's extent may differ from its expected extent,
in tile coordinate units, of which a tile has 4,096 across."""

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


REQUIRED_COLUMNS = (
    "grid_id",
    "region",
    "grid_row",
    "grid_col",
    "housing_unit_addresses",
    "group_quarters_addresses",
    "centroid_lon",
    "centroid_lat",
    "geometry",
    "bbox.xmin",
    "bbox.ymin",
    "bbox.xmax",
    "bbox.ymax",
)
"""Columns that must have a value in every row of a region file."""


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


@dataclass(frozen=True)
class RawCounts:
    """An Address Count Listing File as read by `scan_count_file`."""

    rows: int
    housing_unit_addresses: int
    group_quarters_addresses: int
    trailer: tuple[int, int] | None
    problems: list[str]


def scan_count_file(path: Path) -> RawCounts:
    """Read a count file line by line, without DuckDB or `load_counts`,
    and return its cell row count, its sums, its `TOTAL` row, and its malformed lines.

    The checks compare these values with the GeoParquet file,
    so that a fault in the build's parser does not hide itself."""
    rows = housing = group_quarters = 0
    trailer: tuple[int, int] | None = None
    problems: list[str] = []

    def number(value: str) -> int | None:
        return int(value) if value.isascii() and value.isdigit() else None

    with path.open(encoding="ascii", newline="") as f:
        header = f.readline().rstrip("\r\n").split("|")
        if tuple(header) != CENSUS_COLUMNS:
            problems.append(f"header {header}")
        for line_number, line in enumerate(f, start=2):
            fields = line.rstrip("\r\n").split("|")
            if len(fields) != len(CENSUS_COLUMNS):
                problems.append(f"line {line_number}: {len(fields)} fields")
                continue
            h, g = number(fields[1]), number(fields[2])
            if fields[0] == TOTAL_ROW_ID:
                if trailer is not None or h is None or g is None:
                    problems.append(f"line {line_number}: TOTAL row {fields}")
                else:
                    trailer = (h, g)
                continue
            match = GRID_ID_PATTERN.fullmatch(fields[0])
            areas = [number(v) for v in fields[5:7]]
            if (
                match is None
                or match.group(2) == "0000"
                or match.group(3) == "0000"
                or h is None
                or g is None
                or None in areas
            ):
                problems.append(f"line {line_number}: {fields}")
                continue
            rows += 1
            housing += h
            group_quarters += g
    return RawCounts(rows, housing, group_quarters, trailer, problems)


def verify_region(
    con: duckdb.DuckDBPyConnection,
    region: Region,
    release: Release,
    grid_year: int,
    path: Path,
    gpkg: Path,
    count_file: Path,
    *,
    validator: bool = True,
) -> Report:
    """Check one region's GeoParquet file against its GeoPackage and count file."""
    report = Report(f"{path.name}")
    try:
        check_region_metadata(path, region, release, grid_year)
        report.check(
            True, f"metadata: region {region.alias}, release {release}, grid year {grid_year}"
        )
    except InputError as error:
        report.check(False, f"metadata: {error}")
    raw = scan_count_file(count_file)
    cells = load_cells(con, gpkg)
    counts = load_counts(con, count_file)
    # Read the geometry as the stored WKB bytes, not as a DuckDB GEOMETRY.
    con.execute("SET enable_geoparquet_conversion = false")
    con.execute(f"CREATE OR REPLACE TEMP VIEW out AS SELECT * FROM read_parquet({quote(path)})")
    (rows,) = one(con, "SELECT count(*) FROM out")

    report.check(
        rows == cells.rows == counts.rows == raw.rows,
        f"row counts: GeoParquet {rows:,}, GeoPackage {cells.rows:,}, count file {counts.rows:,} "
        f"(read line by line: {raw.rows:,}, besides the TOTAL row)",
    )
    report.check(
        not raw.problems,
        f"{len(raw.problems):,} malformed lines in the count file, read line by line"
        + (f": {_sample(raw.problems, 3)}" if raw.problems else ""),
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
    raw_sums = (raw.housing_unit_addresses, raw.group_quarters_addresses)
    report.check(
        (housing, group_quarters) == raw_sums,
        f"sums: housing-unit addresses {housing:,} and group-quarters addresses "
        f"{group_quarters:,}; count file rows, read line by line, {raw_sums[0]:,} and "
        f"{raw_sums[1]:,}",
    )
    if raw.trailer is None:
        report.check(False, "the count file has no TOTAL row")
    else:
        report.check(
            raw.trailer == raw_sums,
            f"count file TOTAL row: {raw.trailer[0]:,} and {raw.trailer[1]:,}",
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
        WHERE out.geometry IS DISTINCT FROM ST_AsWKB(c.geom)::BLOB
           OR out.centroid_lon IS DISTINCT FROM c.centlon::DOUBLE
           OR out.centroid_lat IS DISTINCT FROM c.centlat::DOUBLE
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
        WHERE region IS DISTINCT FROM {quote(region.alias)}
           OR substr(grid_id, 1, 2) IS DISTINCT FROM {quote(region.prefix)}
           OR grid_row IS DISTINCT FROM TRY_CAST(substr(grid_id, 4, 4) AS INTEGER)
           OR grid_col IS DISTINCT FROM TRY_CAST(substr(grid_id, 9, 4) AS INTEGER)
        """,
    )
    report.check(
        mismatched == 0,
        f"{mismatched:,} rows with a region, row, or column that does not match the GRID_ID",
    )

    nulls = {
        name: count
        for name, count in zip(
            REQUIRED_COLUMNS,
            one(
                con,
                "SELECT "
                + ", ".join(f"count(*) FILTER ({column} IS NULL)" for column in REQUIRED_COLUMNS)
                + " FROM out",
            ),
            strict=True,
        )
        if count
    }
    report.check(not nulls, f"missing values in required columns: {nulls or 'none'}")

    metadata = pq.read_schema(path).metadata or {}
    missing = [key.decode() for key in (b"geo", METADATA_KEY) if key not in metadata]
    if report.check(
        not missing,
        f"metadata keys present: geo, {METADATA_KEY.decode()}"
        + (f"; missing {missing}" if missing else ""),
    ):
        _check_geometry(con, report, path)
        _check_metadata(report, path, cells.projjson)
    else:
        report.note("skipped the geometry and geo metadata checks, which need the metadata")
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
        WHERE bbox.xmin IS DISTINCT FROM ST_XMin(g) OR bbox.ymin IS DISTINCT FROM ST_YMin(g)
           OR bbox.xmax IS DISTINCT FROM ST_XMax(g) OR bbox.ymax IS DISTINCT FROM ST_YMax(g)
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
        f"{format_size(path.stat().st_size)}"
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
    con: duckdb.DuckDBPyConnection,
    path: Path,
    region_files: dict[Region, Path],
    release: Release,
    grid_year: int,
) -> Report:
    """Check the counts file against the regions' GeoParquet files."""
    report = Report(path.name)
    region_files = {r: region_files[r] for r in REGIONS if r in region_files}
    ours = read_metadata(path)
    found = {key: ours.get(key) for key in ("release", "grid_year", "regions")}
    expected = {
        "release": release.label,
        "grid_year": grid_year,
        "regions": [p.name for p in region_files.values()],
    }
    report.check(found == expected, f"metadata: {found} (expected {expected})")
    for region, region_path in region_files.items():
        try:
            check_region_metadata(region_path, region, release, grid_year)
        except InputError as error:
            report.check(False, f"input metadata: {error}")
    files = "[" + ", ".join(quote(p) for p in region_files.values()) + "]"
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
    # Row i of the counts file must equal row i of the region files read one after
    # another, in the order of REGIONS, each in its own row order.
    columns = [field.name for field in ATTRIBUTE_FIELDS]
    order = (
        "CASE region "
        + " ".join(f"WHEN {quote(r.alias)} THEN {i}" for i, r in enumerate(REGIONS))
        + " END"
    )
    differ_sql = " OR ".join(f"a.{c} IS DISTINCT FROM b.{c}" for c in columns)
    (differ,) = one(
        con,
        f"""
        WITH a AS (
            SELECT file_row_number AS position, {", ".join(columns)}
            FROM read_parquet({quote(path)}, file_row_number = true)
        ),
        b AS (
            SELECT row_number() OVER (ORDER BY {order}, file_row_number) - 1 AS position,
                   {", ".join(columns)}
            FROM read_parquet({files}, file_row_number = true)
        )
        SELECT count(*) FROM a FULL JOIN b USING (position) WHERE {differ_sql}
        """,
    )
    report.check(
        differ == 0,
        f"{differ:,} rows differ from the region files at the same position, "
        "with the regions in the order AK, AS, CONUS, GUCNMI, HIMOI, PRUSVI",
    )
    return report


# Checksums


def verify_checksums(release_dir: Path, release: Release) -> Report:
    """Check the release's output files against its `SHA256SUMS` file.

    The directory must hold at least one output file of the release,
    and the file must list exactly the output files, each once.
    Only when the names match does the check read the files and compare digests.
    """
    path = release_dir / SUMS_NAME
    report = Report(str(path))
    if not report.check(path.is_file(), f"{SUMS_NAME} exists"):
        return report
    try:
        entries = parse_sums(path.read_bytes())
    except ValueError as error:
        report.check(False, f"{SUMS_NAME}: {error}")
        return report
    outputs = {p.name for p in output_files(release_dir, release)}
    if not report.check(
        bool(outputs), f"{release_dir} has output files of release {release.label}"
    ):
        return report
    names = [name for _, name in entries]
    repeated = sorted({name for name in names if names.count(name) > 1})
    extra = sorted(set(names) - outputs)
    unlisted = sorted(outputs - set(names))
    report.check(
        not repeated,
        f"{SUMS_NAME} lists each file once"
        if not repeated
        else f"{SUMS_NAME} lists files more than once: {_sample(repeated)}",
    )
    report.check(
        not extra,
        f"{SUMS_NAME} lists only output files"
        if not extra
        else f"{SUMS_NAME} lists files that are not output files here: {_sample(extra)}",
    )
    report.check(
        not unlisted,
        f"{SUMS_NAME} lists every output file"
        if not unlisted
        else f"output files that {SUMS_NAME} does not list: {_sample(unlisted)}",
    )
    if not report.ok:
        return report
    for digest, name in entries:
        actual = sha256(release_dir / name)
        report.check(
            actual == digest,
            f"{name}: SHA-256 matches"
            if actual == digest
            else f"{name}: SHA-256 is {actual}, but {SUMS_NAME} lists {digest}",
        )
    return report


# Tiles


def tile_for(lon: float, lat: float, zoom: int) -> tuple[int, int]:
    """Return the (x, y) of the Web Mercator tile that holds a point."""
    n = 2**zoom
    x = int((lon + 180.0) / 360.0 * n)
    lat_r = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


def _tile_lat(row: float, zoom: int) -> float:
    """The latitude of a fractional tile row."""
    return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * row / 2**zoom))))


def tile_bounds(x: int, y: int, zoom: int) -> tuple[float, float, float, float]:
    """Return (west, south, east, north) of a tile in degrees."""
    n = 2**zoom
    return (
        x / n * 360.0 - 180.0,
        _tile_lat(y + 1, zoom),
        (x + 1) / n * 360.0 - 180.0,
        _tile_lat(y, zoom),
    )


def area_filter(tiles: list[tuple[int, int]], zoom: int) -> str:
    """A SQL condition on `centroid_lon` and `centroid_lat` for the area of some tiles.

    Each column of tiles gives its own longitude interval,
    so tiles on both sides of the antimeridian give two separate intervals."""
    columns = sorted({x for x, _ in tiles})
    rows = sorted({y for _, y in tiles})
    lons = " OR ".join(
        "centroid_lon BETWEEN {} AND {}".format(*tile_bounds(x, rows[0], zoom)[0:3:2])
        for x in columns
    )
    south = tile_bounds(columns[0], rows[-1], zoom)[1]
    north = tile_bounds(columns[0], rows[0], zoom)[3]
    return f"({lons}) AND centroid_lat BETWEEN {south} AND {north}"


TILE_EXTENT = 4096
"""The coordinate extent of every tile's layer, tippecanoe's default."""


@dataclass(frozen=True)
class Feature:
    """A decoded feature's properties, as the tile stores them, without conversion."""

    grid_id: str
    block_size: Any
    housing_unit_addresses: Any
    group_quarters_addresses: Any

    @property
    def integral(self) -> bool:
        """Whether the block size and both counts are stored as integers."""
        values = (self.block_size, self.housing_unit_addresses, self.group_quarters_addresses)
        return all(type(v) is int for v in values)


def decode_tile(data: bytes) -> tuple[int | None, list[tuple[Feature, dict[str, Any]]]]:
    """Decode a tile's layer extent and features,
    with their geometry in tile units, y increasing downward."""
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    layers = mapbox_vector_tile.decode(data, default_options={"y_coord_down": True})
    layer = layers.get(LAYER, {})
    features = []
    for feature in layer.get("features", []):
        p = feature["properties"]
        features.append(
            (
                Feature(
                    p.get("grid_id"),
                    p.get("block_size"),
                    p.get("housing_unit_addresses"),
                    p.get("group_quarters_addresses"),
                ),
                feature["geometry"],
            )
        )
    return layer.get("extent"), features


def record_problem(feature: Feature, prefixes: set[str]) -> str | None:
    """Why one decoded record, before copies are merged, is malformed, or None.

    Its ID must be a `GRID_ID` with the prefix of a region in the archive
    and a row and column from 1, and its block size and counts must be integers;
    a Boolean is not an integer, although Python compares False equal to 0."""
    if not isinstance(feature.grid_id, str):
        return "no grid_id"
    match = GRID_ID_PATTERN.fullmatch(feature.grid_id)
    if match is None:
        return "malformed grid_id"
    if match.group(1) not in prefixes:
        return "prefix of no region in the archive"
    if match.group(2) == "0000" or match.group(3) == "0000":
        return "row or column 0"
    if not feature.integral:
        return "a value that is not an integer"
    return None


class TileReader:
    def __init__(self, path: Path, prefixes: set[str]) -> None:
        self._file = path.open("rb")
        self._reader = Reader(MmapSource(self._file))
        self._prefixes = prefixes
        self.extents: dict[int | None, str] = {}
        """Each layer extent seen, with the first tile that has it."""
        self.problems: dict[str, str] = {}
        """Each malformed record seen, by tile and ID, with its problem."""

    def features(self, zoom: int, x: int, y: int) -> list[tuple[Feature, dict[str, Any]]]:
        """Decode a tile, and check each record before copies in other tiles are merged.
        Records without a text ID are reported, and left out of the result."""
        data = self._reader.get(zoom, x, y)
        if not data:
            return []
        extent, features = decode_tile(data)
        self.extents.setdefault(extent, f"{zoom}/{x}/{y}")
        for feature, _ in features:
            if problem := record_problem(feature, self._prefixes):
                self.problems[f"{zoom}/{x}/{y} {feature.grid_id}"] = problem
        return [(f, g) for f, g in features if isinstance(f.grid_id, str)]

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


def _number(value: Any) -> int | float:
    """A decoded count for a sum in a message; a missing or text value counts as 0."""
    return value if type(value) in (int, float) else 0


def _conflicts(n: int) -> str:
    return f"; {n} features whose copies in adjacent tiles differ" if n else ""


def expected_blocks_sql(source: RegionFile, size: int, keep_empty: bool) -> str:
    """SQL for the features that the archive should hold for blocks of `size` by `size` cells:
    each block's ID, its summed counts, and the longitude and latitude extent
    of its rectangle's four corners, computed here from the GeoParquet file.

    `crosses` is true for a rectangle whose corners lie on both sides of the antimeridian.
    """
    prefix = quote(source.region.prefix)
    having = (
        ""
        if keep_empty
        else "HAVING sum(housing_unit_addresses) + sum(group_quarters_addresses) > 0"
    )
    ox, oy, m = source.origin.x, source.origin.y, CELL_SIZE_M

    def corner(x: str, y: str) -> str:
        return f"ST_Transform(ST_Point({x}, {y}), {quote(source.crs)}, 'EPSG:4326', true)"

    return f"""
        WITH blocks AS (
            SELECT
                {block_index_sql("grid_row", size)} AS block_row,
                {block_index_sql("grid_col", size)} AS block_col,
                coalesce(sum(housing_unit_addresses), 0) AS housing_unit_addresses,
                coalesce(sum(group_quarters_addresses), 0) AS group_quarters_addresses,
                {ox} + (min(grid_col) - 1) * {m} AS x0, {ox} + max(grid_col) * {m} AS x1,
                {oy} - max(grid_row) * {m} AS y0, {oy} - (min(grid_row) - 1) * {m} AS y1
            FROM read_parquet({quote(source.path)})
            GROUP BY 1, 2
            {having}
        ),
        corners AS (
            SELECT *, [{corner("x0", "y0")}, {corner("x1", "y0")},
                       {corner("x1", "y1")}, {corner("x0", "y1")}] AS ring
            FROM blocks
        ),
        extents AS (
            SELECT *,
                list_min(list_transform(ring, lambda p: ST_X(p))) AS west,
                list_max(list_transform(ring, lambda p: ST_X(p))) AS east,
                list_min(list_transform(ring, lambda p: ST_Y(p))) AS south,
                list_max(list_transform(ring, lambda p: ST_Y(p))) AS north
            FROM corners
        )
        SELECT
            printf('%s_%04d_%04d', {prefix},
                   {block_first_sql("block_row", size)}, {block_first_sql("block_col", size)})
                AS grid_id,
            housing_unit_addresses, group_quarters_addresses,
            west, south, east, north, east - west > 180 AS crosses
        FROM extents
    """


def expected_bounds(
    con: duckdb.DuckDBPyConnection, sources: list[RegionFile], settings: TileSettings
) -> tuple[float, float, float, float]:
    """The bounds that tippecanoe should give the archive: the extent of every
    expected feature's corners, or all longitudes if a feature crosses the antimeridian."""
    zooms = range(settings.min_zoom, settings.cell_zoom + 1)
    parts = [
        expected_blocks_sql(s, block_size_for_zoom(z, settings.cell_zoom), settings.keep_empty)
        for s in sources
        for z in zooms
    ]
    union = " UNION ALL ".join(f"SELECT * FROM ({part})" for part in parts)
    west, south, east, north, crosses = one(
        con,
        f"SELECT min(west), min(south), max(east), max(north), bool_or(crosses) FROM ({union})",
    )
    if crosses:
        return -180.0, south, 180.0, north
    return west, south, east, north


def verify_tiles(
    con: duckdb.DuckDBPyConnection,
    path: Path,
    sources: list[RegionFile],
    expected: TileSettings,
) -> Report:
    """Check a PMTiles archive against the GeoParquet files it came from,
    and against the expected build settings."""
    report = Report(path.name)
    reader = TileReader(path, {s.region.prefix for s in sources})
    try:
        if not _check_tiles_metadata(con, report, path, sources, expected):
            return report

        def size_at(zoom: int) -> int:
            return block_size_for_zoom(zoom, expected.cell_zoom)

        # Every tile at low zoom levels: the features are exactly the expected blocks,
        # with their counts, so no feature is dropped and the totals are true.
        for zoom in range(expected.min_zoom, min(FULL_CHECK_MAX_ZOOM, expected.max_zoom) + 1):
            start = time.monotonic()
            n = 2**zoom
            features, conflicts = _unique(
                f for x in range(n) for y in range(n) for f, _ in reader.features(zoom, x, y)
            )
            want: dict[str, tuple[int, int]] = {}
            for source in sources:
                rows = con.execute(
                    "SELECT grid_id, housing_unit_addresses, group_quarters_addresses FROM "
                    f"({expected_blocks_sql(source, size_at(zoom), expected.keep_empty)})"
                ).fetchall()
                want.update({r[0]: (r[1], r[2]) for r in rows})
            got = {
                k: (f.housing_unit_addresses, f.group_quarters_addresses)
                for k, f in features.items()
            }
            wrong_size = [k for k, f in features.items() if f.block_size != size_at(zoom)]
            fractional = [k for k, f in features.items() if not f.integral]
            differ = sorted(k for k in want.keys() | got.keys() if want.get(k) != got.get(k))
            totals = (
                sum(_number(v[0]) for v in got.values()),
                sum(_number(v[1]) for v in got.values()),
            )
            bad = differ + wrong_size + fractional
            report.check(
                not bad and not conflicts,
                f"zoom {zoom}, the union of all tiles: {len(got):,} blocks of {size_at(zoom)} by "
                f"{size_at(zoom)} cells, expected {len(want):,}; sums {totals[0]:,} and "
                f"{totals[1]:,}; {len(differ)} IDs missing, extra, or with other counts; "
                f"{len(wrong_size)} with another block size; "
                f"{len(fractional)} with a value that is not an integer{_conflicts(conflicts)}"
                + (f": {_sample(bad)}" if bad else "")
                + f" [{time.monotonic() - start:.1f} s]",
            )

        # A known area in each region, at every zoom level.
        prefixes = {s.region.prefix for s in sources}
        for source in sources:
            place = PLACES[source.region.alias]
            for zoom in range(expected.min_zoom, expected.max_zoom + 1):
                _check_place(
                    con,
                    report,
                    reader,
                    source,
                    prefixes,
                    place,
                    zoom,
                    size_at(zoom),
                    expected.keep_empty,
                )
        problems = [f"{k}: {v}" for k, v in reader.problems.items()]
        report.check(
            not problems,
            f"{len(problems):,} malformed records in the decoded tiles, checked one by one "
            "before copies are merged" + (f": {_sample(problems)}" if problems else ""),
        )
        report.check(
            set(reader.extents) == {TILE_EXTENT},
            f"layer extents of the decoded tiles: "
            f"{', '.join(f'{e} (first in {t})' for e, t in reader.extents.items())} "
            f"(expected {TILE_EXTENT})",
        )
    finally:
        reader.close()
    return report


def _check_place(
    con: duckdb.DuckDBPyConnection,
    report: Report,
    reader: TileReader,
    source: RegionFile,
    prefixes: set[str],
    place: Place,
    zoom: int,
    size: int,
    keep_empty: bool,
) -> None:
    """Decode the 3 by 3 tiles around a place and check each feature of the region:
    that it is an expected block, its block size and alignment,
    that its values are integers, its counts against the sums of its cells,
    and, for features inside the center tile, the position of its polygon.
    Also check that every expected block in the area is present,
    and that every other feature has a well-formed ID with the prefix of a region
    in the archive."""
    cx, cy = tile_for(place.lon, place.lat, zoom)
    n = 2**zoom
    tiles = sorted(
        {((cx + dx) % n, cy + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if 0 <= cy + dy < n}
    )
    where = f"{place.name}, zoom {zoom}"
    decoded, conflicts = _unique(f for x, y in tiles for f, _ in reader.features(zoom, x, y))
    foreign = sorted(
        str(k)
        for k in decoded
        if not isinstance(k, str)
        or (m := GRID_ID_PATTERN.fullmatch(k)) is None
        or m.group(1) not in prefixes
    )
    ours = {
        k: f
        for k, f in decoded.items()
        if isinstance(k, str)
        and (m := GRID_ID_PATTERN.fullmatch(k)) is not None
        and m.group(1) == source.region.prefix
    }
    fractional = sorted(k for k, f in ours.items() if not f.integral)

    misaligned = []
    for k, f in ours.items():
        gid = parse_grid_id(k)
        block = block_for_cell(gid.row, gid.col, size)
        if f.block_size != size or (block.first_row, block.first_col) != (gid.row, gid.col):
            misaligned.append(k)

    blocks = "expected_blocks"
    con.execute(
        f"CREATE OR REPLACE TEMP TABLE {blocks} AS " + expected_blocks_sql(source, size, keep_empty)
    )
    # DOUBLE, so that a fractional count stays fractional and differs from the cell sums.
    con.execute("CREATE OR REPLACE TEMP TABLE decoded (grid_id VARCHAR, h DOUBLE, g DOUBLE)")
    if ours:
        con.executemany(
            "INSERT INTO decoded VALUES (?, ?, ?)",
            [
                [f.grid_id, f.housing_unit_addresses, f.group_quarters_addresses]
                for f in ours.values()
            ],
        )
    # Blocks with a cell whose center lies in the 3 by 3 tiles must all be present.
    cells_in_area = (
        f"SELECT DISTINCT printf('%s_%04d_%04d', {quote(source.region.prefix)}, "
        f"{block_first_sql(block_index_sql('grid_row', size), size)}, "
        f"{block_first_sql(block_index_sql('grid_col', size), size)}) AS grid_id "
        f"FROM read_parquet({quote(source.path)}) WHERE {area_filter(tiles, zoom)}"
    )
    missing = [
        r[0]
        for r in con.execute(
            f"SELECT grid_id FROM {blocks} SEMI JOIN ({cells_in_area}) USING (grid_id) "
            "ANTI JOIN decoded USING (grid_id) ORDER BY 1"
        ).fetchall()
    ]

    # Decoded features that are not expected blocks, such as a block without addresses
    # in a build that leaves them out, or an ID that no block has.
    extra = [
        r[0]
        for r in con.execute(
            f"SELECT grid_id FROM decoded ANTI JOIN {blocks} USING (grid_id) ORDER BY 1"
        ).fetchall()
    ]

    # Each decoded feature's counts against the sums of its cells.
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
            "SELECT grid_id FROM truth "
            "WHERE h IS DISTINCT FROM cell_h OR g IS DISTINCT FROM cell_g ORDER BY 1"
        ).fetchall()
    ]
    h, g, cell_h, cell_g, cells = one(
        con,
        "SELECT coalesce(sum(h), 0), coalesce(sum(g), 0), coalesce(sum(cell_h), 0), "
        "coalesce(sum(cell_g), 0), coalesce(sum(cells), 0) FROM truth",
    )
    bad = wrong + missing + extra + misaligned + fractional + foreign
    report.check(
        not bad and not conflicts and len(ours) > 0,
        f"{where}: {len(ours):,} features of {size} by {size} cells in {len(tiles)} tiles; "
        f"sums {h:,.0f} and {g:,.0f}; their {cells:,} cells in the GeoParquet sum to "
        f"{cell_h:,} and {cell_g:,}; {len(wrong)} with wrong counts, {len(missing)} missing, "
        f"{len(extra)} not expected, {len(misaligned)} with a wrong block size or alignment, "
        f"{len(fractional)} with a value that is not an integer, "
        f"{len(foreign)} with a malformed ID or another prefix{_conflicts(conflicts)}"
        + (f": {_sample(bad)}" if bad else ""),
    )
    _check_positions(con, report, reader, source, blocks, zoom, cx, cy, where)
    for table in ("decoded", "truth", blocks):
        con.execute(f"DROP TABLE {table}")


def _check_positions(
    con: duckdb.DuckDBPyConnection,
    report: Report,
    reader: TileReader,
    source: RegionFile,
    blocks: str,
    zoom: int,
    x: int,
    y: int,
    where: str,
) -> None:
    """Compare the extent of each polygon in one tile with the extent of its
    expected rectangle, for the features that lie wholly inside the tile."""
    west, south, east, north = tile_bounds(x, y, zoom)
    expected = {
        r[0]: r[1:]
        for r in con.execute(
            f"SELECT grid_id, west, south, east, north FROM {blocks} "
            f"WHERE NOT crosses AND west >= {west} AND east <= {east} "
            f"AND south >= {south} AND north <= {north}"
        ).fetchall()
    }
    extent = TILE_EXTENT
    n = 2**zoom

    def to_units(lon: float, lat: float) -> tuple[float, float]:
        """Project a point to the coordinates of tile `x`, `y`, as `decode_tile` gives them."""
        tx = (lon + 180.0) / 360.0 * n
        ty = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
        return (tx - x) * extent, (ty - y) * extent

    checked = 0
    off = []
    features = reader.features(zoom, x, y)
    present = {feature.grid_id for feature, _ in features}
    absent = sorted(set(expected) - present)
    for feature, geometry in features:
        bounds = expected.get(feature.grid_id)
        if bounds is None:
            continue
        x0, y1 = to_units(bounds[0], bounds[1])
        x1, y0 = to_units(bounds[2], bounds[3])
        # One part must match the expected rectangle. At low zoom levels, tippecanoe
        # also adds a copy of a polygon near the antimeridian, 360 degrees to the east
        # or west and clipped to the tile's buffer; such a part must lie inside the
        # rectangle moved by one world width.
        world = n * extent
        t = POSITION_TOLERANCE_UNITS
        matched = math.inf
        outside = 0.0
        for part in _parts(geometry):
            xs = [pt[0] for ring in part for pt in ring]
            ys = [pt[1] for ring in part for pt in ring]
            error = max(abs(min(xs) - x0), abs(max(xs) - x1), abs(min(ys) - y0), abs(max(ys) - y1))
            if error <= t:
                matched = min(matched, error)
                continue
            outside = max(
                outside,
                min(
                    max(x0 + shift - min(xs), max(xs) - x1 - shift, y0 - min(ys), max(ys) - y1)
                    for shift in (-world, world)
                ),
            )
            matched = min(matched, error)
        worst = max(matched, outside)
        checked += 1
        if worst > POSITION_TOLERANCE_UNITS:
            off.append(f"{feature.grid_id} ({worst:.1f} units)")
    report.check(
        not off and not absent,
        f"{where}: tile {zoom}/{x}/{y} holds {checked:,} of the {len(expected):,} expected "
        f"blocks whose rectangles lie wholly inside it; {len(absent)} are absent; "
        f"the bounding boxes of {len(off)} polygons differ from their expected rectangles' "
        f"by more than {POSITION_TOLERANCE_UNITS} tile units"
        + (f": {_sample(absent + off)}" if absent or off else ""),
    )


def _parts(geometry: dict[str, Any]) -> list[list[list[list[float]]]]:
    """The polygons of a Polygon or MultiPolygon, each a list of rings."""
    if geometry["type"] == "Polygon":
        return [geometry["coordinates"]]
    return geometry["coordinates"]


def _check_tiles_metadata(
    con: duckdb.DuckDBPyConnection,
    report: Report,
    path: Path,
    sources: list[RegionFile],
    expected: TileSettings,
) -> bool:
    """Check the archive's header and metadata with `pmtiles show`,
    against the expected settings and the GeoParquet files.
    Returns False if the rest of the checks cannot run."""
    result = subprocess.run(
        ["pmtiles", "show", "--header-json", str(path)], capture_output=True, text=True
    )
    if not report.check(result.returncode == 0, f"pmtiles show exit {result.returncode}"):
        report.note(result.stderr.strip())
        return False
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
    want = expected.to_json()
    report.check(
        settings == want,
        f"build settings {json.dumps(settings, sort_keys=True)} "
        f"(expected {json.dumps(want, sort_keys=True)})",
    )
    report.check(
        (header["minzoom"], header["maxzoom"]) == (expected.min_zoom, expected.max_zoom),
        f"zoom range {header['minzoom']} to {header['maxzoom']} "
        f"(expected {expected.min_zoom} to {expected.max_zoom})",
    )
    report.check(
        header["tile_type"] == "mvt" and header["tile_compression"] == "gzip",
        f"tile type {header['tile_type']}, compression {header['tile_compression']}",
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
    want_bounds = expected_bounds(con, sources, expected)
    bounds = header["bounds"]
    diff = max(abs(a - b) for a, b in zip(bounds, want_bounds, strict=True))
    report.check(
        diff <= BOUNDS_TOLERANCE_DEG,
        f"bounds {[round(b, 6) for b in bounds]} match the extent of the expected features' "
        f"corners {[round(b, 6) for b in want_bounds]} within {diff:.1e} degrees "
        f"(tolerance {BOUNDS_TOLERANCE_DEG:.0e})",
    )
    return settings == want
