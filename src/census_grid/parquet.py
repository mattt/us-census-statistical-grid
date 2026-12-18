"""Building GeoParquet files from the GeoPackage and the address counts."""

from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from census_grid import __version__
from census_grid.counts import CountFile, load_counts
from census_grid.db import one, quote
from census_grid.grid import CELL_SIZE_M, GridOrigin, parse_grid_id
from census_grid.regions import REGIONS, Region
from census_grid.release import Release

ROW_GROUP_SIZE = 32_768
"""Rows per row group.

The rows follow a Hilbert curve, so one row group covers a compact area
of about 33,000 km² at most.
For a query for the cells around Portland, Oregon, over HTTP,
this size read fewer bytes than 8,192, 16,384, or 65,536 rows,
both for sums of counts and for every column;
see the README."""

ZSTD_LEVEL = 9
GEOPARQUET_VERSION = "1.1.0"
METADATA_KEY = b"census_grid"
"""The key of this pipeline's own Parquet metadata: release, region, and grid origin."""

BBOX_TYPE = pa.struct(
    [
        pa.field("xmin", pa.float64(), nullable=False),
        pa.field("ymin", pa.float64(), nullable=False),
        pa.field("xmax", pa.float64(), nullable=False),
        pa.field("ymax", pa.float64(), nullable=False),
    ]
)

ATTRIBUTE_FIELDS = [
    pa.field("grid_id", pa.string(), nullable=False),
    pa.field("region", pa.string(), nullable=False),
    pa.field("grid_row", pa.int32(), nullable=False),
    pa.field("grid_col", pa.int32(), nullable=False),
    pa.field("housing_unit_addresses", pa.int32()),
    pa.field("group_quarters_addresses", pa.int32()),
    pa.field("state_usps", pa.list_(pa.string())),
    pa.field("state_fips", pa.list_(pa.string())),
    pa.field("land_area_m2", pa.int32()),
    pa.field("water_area_m2", pa.int32()),
    pa.field("centroid_lon", pa.float64(), nullable=False),
    pa.field("centroid_lat", pa.float64(), nullable=False),
]

REGION_SCHEMA = pa.schema(
    [
        *ATTRIBUTE_FIELDS,
        pa.field("geometry", pa.binary(), nullable=False),
        pa.field("bbox", BBOX_TYPE, nullable=False),
    ]
)
COUNTS_SCHEMA = pa.schema(ATTRIBUTE_FIELDS)

DICTIONARY_COLUMNS = ["region", "state_usps", "state_fips"]


def region_parquet_name(release: Release, region: Region) -> str:
    return f"grid_{release.label}_{region.slug}.parquet"


def counts_parquet_name(release: Release) -> str:
    return f"grid_{release.label}_counts.parquet"


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


@dataclass(frozen=True)
class CellLayer:
    """The grid cells of one GeoPackage, loaded into a DuckDB table."""

    table: str
    rows: int
    projjson: dict[str, Any]


def load_cells(con: duckdb.DuckDBPyConnection, gpkg: Path, table: str = "cells") -> CellLayer:
    """Load the one layer of a grid GeoPackage into a temporary table
    with the columns `grid_id`, `centlat`, `centlon`, and `geom`."""
    rows = con.execute(f"SELECT layers FROM st_read_meta({quote(gpkg)})").fetchall()
    layers = rows[0][0] if rows else []
    if len(layers) != 1 or len(layers[0]["geometry_fields"]) != 1:
        raise ValueError(f"{gpkg.name}: expected one layer with one geometry column")
    layer = layers[0]
    geometry_field = layer["geometry_fields"][0]
    projjson = json.loads(geometry_field["crs"]["projjson"])
    names = {field["name"] for field in layer["fields"]}
    missing = {"GRID_ID", "CENTLAT", "CENTLON"} - names
    if missing:
        raise ValueError(f"{gpkg.name}: missing fields {sorted(missing)}")
    geom = geometry_field["name"].replace('"', '""')
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        SELECT GRID_ID AS grid_id, CENTLAT AS centlat, CENTLON AS centlon, "{geom}" AS geom
        FROM st_read({quote(gpkg)}, layer = {quote(layer["name"])})
        """
    )
    (count,) = one(con, f"SELECT count(*) FROM {table}")
    return CellLayer(table, int(count), projjson)


@dataclass(frozen=True)
class JoinReport:
    """`GRID_ID` values that appear on one side of the join only."""

    cells_without_counts: list[str]
    counts_without_cells: list[str]

    @property
    def ok(self) -> bool:
        return not self.cells_without_counts and not self.counts_without_cells


def join_report(con: duckdb.DuckDBPyConnection, cells: str, counts: str) -> JoinReport:
    def ids(sql: str) -> list[str]:
        return [row[0] for row in con.execute(sql).fetchall()]

    return JoinReport(
        ids(f"SELECT grid_id FROM {cells} ANTI JOIN {counts} USING (grid_id) ORDER BY 1"),
        ids(f"SELECT grid_id FROM {counts} ANTI JOIN {cells} USING (grid_id) ORDER BY 1"),
    )


def joined_cells_sql(cells: str, counts: str, region: Region) -> str:
    """SQL for one row per cell, with its parsed ID, its counts, its geometry,
    and its bounding box, in Hilbert order.

    A cell without a row in the count file keeps null counts.
    """
    return f"""
        WITH extent AS (
            SELECT ST_MakeBox2D(
                ST_Point(min(ST_XMin(geom)), min(ST_YMin(geom))),
                ST_Point(max(ST_XMax(geom)), max(ST_YMax(geom)))) AS box
            FROM {cells}
        )
        SELECT
            c.grid_id,
            {quote(region.alias)} AS region,
            substr(c.grid_id, 4, 4)::INTEGER AS grid_row,
            substr(c.grid_id, 9, 4)::INTEGER AS grid_col,
            a.housing_unit_addresses,
            a.group_quarters_addresses,
            a.state_usps,
            a.state_fips,
            a.land_area_m2,
            a.water_area_m2,
            c.centlon::DOUBLE AS centroid_lon,
            c.centlat::DOUBLE AS centroid_lat,
            ST_AsWKB(c.geom) AS geometry,
            struct_pack(
                xmin := ST_XMin(c.geom), ymin := ST_YMin(c.geom),
                xmax := ST_XMax(c.geom), ymax := ST_YMax(c.geom)) AS bbox
        FROM {cells} AS c
        LEFT JOIN {counts} AS a USING (grid_id)
        ORDER BY ST_Hilbert(
            (ST_XMin(c.geom) + ST_XMax(c.geom)) / 2,
            (ST_YMin(c.geom) + ST_YMax(c.geom)) / 2,
            (SELECT box FROM extent)), c.grid_id
    """


def grid_origin(con: duckdb.DuckDBPyConnection, cells: str) -> GridOrigin:
    """Derive the region's grid origin from its first cell."""
    row = one(
        con,
        f"SELECT grid_id, ST_XMin(geom), ST_YMax(geom) FROM {cells} ORDER BY grid_id LIMIT 1",
    )
    gid = parse_grid_id(row[0])
    return GridOrigin.from_cell(gid.row, gid.col, row[1], row[2])


def geo_metadata(projjson: dict[str, Any], bbox: list[float]) -> dict[str, Any]:
    """The GeoParquet 1.1 `geo` metadata for the `geometry` column."""
    return {
        "version": GEOPARQUET_VERSION,
        "primary_column": "geometry",
        "columns": {
            "geometry": {
                "encoding": "WKB",
                "geometry_types": ["Polygon"],
                "crs": projjson,
                "bbox": bbox,
                "covering": {
                    "bbox": {
                        "xmin": ["bbox", "xmin"],
                        "ymin": ["bbox", "ymin"],
                        "xmax": ["bbox", "xmax"],
                        "ymax": ["bbox", "ymax"],
                    }
                },
            }
        },
    }


def leaf_paths(schema: pa.Schema) -> list[str]:
    """The Parquet column paths of a schema's leaf fields, such as `bbox.xmin`."""
    paths = []
    for f in schema:
        if pa.types.is_struct(f.type):
            paths += [f"{f.name}.{child.name}" for child in f.type.fields]
        elif pa.types.is_list(f.type):
            paths.append(f"{f.name}.list.element")
        else:
            paths.append(f.name)
    return paths


def write_batches(
    reader: pa.RecordBatchReader,
    path: Path,
    schema: pa.Schema,
    row_group_size: int = ROW_GROUP_SIZE,
) -> int:
    """Write record batches to Parquet in row groups of exactly
    `row_group_size` rows, except the last. Returns the row count."""
    tmp = path.with_name(path.name + ".tmp")
    rows = 0
    pending = schema.empty_table()
    with pq.ParquetWriter(
        tmp,
        schema,
        compression="zstd",
        compression_level=ZSTD_LEVEL,
        use_dictionary=[c for c in DICTIONARY_COLUMNS if c in schema.names],
        # Min and max of WKB bytes cannot filter rows, and make the footer larger.
        write_statistics=[c for c in leaf_paths(schema) if c != "geometry"],
        write_page_index=True,
    ) as writer:
        for batch in reader:
            table = pa.Table.from_batches([batch]).cast(schema)
            pending = pa.concat_tables([pending, table])
            full = (pending.num_rows // row_group_size) * row_group_size
            if full:
                writer.write_table(pending.slice(0, full), row_group_size=row_group_size)
                rows += full
                pending = pending.slice(full)
        if pending.num_rows:
            writer.write_table(pending, row_group_size=row_group_size)
            rows += pending.num_rows
    tmp.replace(path)
    return rows


@dataclass(frozen=True)
class RegionBuild:
    path: Path
    rows: int
    gpkg_rows: int
    counts: CountFile
    join: JoinReport
    seconds: float


def build_region(
    con: duckdb.DuckDBPyConnection,
    region: Region,
    release: Release,
    gpkg: Path,
    count_file: Path,
    output: Path,
    sources: dict[str, str],
    row_group_size: int = ROW_GROUP_SIZE,
) -> RegionBuild:
    """Write one region's GeoParquet file from its GeoPackage and its count file."""
    start = time.monotonic()
    _log(f"{region.alias}: reading {gpkg.name}")
    cells = load_cells(con, gpkg)
    _log(f"{region.alias}: reading {count_file.name}")
    counts = load_counts(con, count_file)
    _log(f"{region.alias}: writing {output.name}")
    rows, join = write_region(con, region, release, cells, counts, output, sources, row_group_size)
    con.execute(f"DROP TABLE {cells.table}")
    con.execute(f"DROP TABLE {counts.table}")
    return RegionBuild(output, rows, cells.rows, counts, join, time.monotonic() - start)


def write_region(
    con: duckdb.DuckDBPyConnection,
    region: Region,
    release: Release,
    cells: CellLayer,
    counts: CountFile,
    output: Path,
    sources: dict[str, str],
    row_group_size: int = ROW_GROUP_SIZE,
) -> tuple[int, JoinReport]:
    """Join loaded cells and counts, and write them as GeoParquet.

    Returns the row count and the report of IDs that do not join.
    """
    join = join_report(con, cells.table, counts.table)
    for label, ids in (
        ("cells without counts", join.cells_without_counts),
        ("count rows without cells", join.counts_without_cells),
    ):
        if ids:
            _log(f"{region.alias}: warning: {len(ids)} {label}, such as {ids[:5]}")

    prefixes = con.execute(f"SELECT DISTINCT substr(grid_id, 1, 2) FROM {cells.table}").fetchall()
    if [p[0] for p in prefixes] != [region.prefix]:
        raise ValueError(f"{region.alias}: unexpected GRID_ID prefixes {prefixes}")

    origin = grid_origin(con, cells.table)
    extent = one(
        con,
        f"""SELECT min(ST_XMin(geom)), min(ST_YMin(geom)), max(ST_XMax(geom)), max(ST_YMax(geom))
            FROM {cells.table}""",
    )
    metadata = {
        b"geo": json.dumps(geo_metadata(cells.projjson, list(extent))).encode(),
        METADATA_KEY: json.dumps(
            {
                "generator": f"census-grid {__version__}",
                "release": release.label,
                "region": region.alias,
                "grid_id_prefix": region.prefix,
                "cell_size_m": CELL_SIZE_M,
                "grid_origin": [origin.x, origin.y],
                "sources": sources,
            }
        ).encode(),
    }
    schema = REGION_SCHEMA.with_metadata(metadata)
    output.parent.mkdir(parents=True, exist_ok=True)
    result = con.sql(joined_cells_sql(cells.table, counts.table, region))
    rows = write_batches(result.to_arrow_reader(row_group_size), output, schema, row_group_size)
    return rows, join


def build_counts_file(
    con: duckdb.DuckDBPyConnection,
    region_files: list[Path],
    output: Path,
    row_group_size: int = ROW_GROUP_SIZE,
) -> int:
    """Write the counts of all regions, without geometry, to one Parquet file.

    Rows keep the order of `region_files` and, within each file, its Hilbert order.
    """
    files = "[" + ", ".join(quote(p) for p in region_files) + "]"
    order = (
        "CASE region "
        + " ".join(f"WHEN {quote(r.alias)} THEN {i}" for i, r in enumerate(REGIONS))
        + " END"
    )
    columns = ", ".join(field.name for field in ATTRIBUTE_FIELDS)
    result = con.sql(
        f"""
        SELECT {columns}
        FROM read_parquet({files}, file_row_number = true)
        ORDER BY {order}, file_row_number
        """
    )
    metadata = {
        METADATA_KEY: json.dumps(
            {
                "generator": f"census-grid {__version__}",
                "regions": [p.name for p in region_files],
            }
        ).encode()
    }
    return write_batches(
        result.to_arrow_reader(row_group_size),
        output,
        COUNTS_SCHEMA.with_metadata(metadata),
        row_group_size,
    )
