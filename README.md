# census-grid

A small pipeline that converts the
[U.S. Census Bureau Statistical Grid](https://www.census.gov/geographies/grids.html)
and its address counts to GeoParquet and PMTiles.

The Statistical Grid divides the United States, Puerto Rico, and the Island Areas
into cells of 1 km by 1 km, in six regions, each with its own
Albers equal-area conic projection.
The Census Bureau publishes the cells as shapefiles, GeoPackages, and file geodatabases,
and the counts of housing-unit and group-quarters addresses in each cell
as pipe-delimited text files, the Address Count Listing Files,
twice a year.

This pipeline produces:

- one **GeoParquet** file per region, with each cell's polygon and its counts,
  which DuckDB and other tools can query in place, also over HTTP;
- one **Parquet** file of the counts of all regions, without polygons;
- one **PMTiles** archive of vector tiles for a web map,
  with the cells at high zoom levels and blocks of cells with summed counts below them.

The outputs come from the November 2026 release (`112026`) of the address counts
and the 2026 grid.
**The U.S. Census Bureau does not endorse these outputs or this pipeline.**

## Outputs

`census-grid` writes one directory per release under the output directory
(`./output` by default):

```
output/
└── 2026-11/
    ├── grid_2026-11_ak.parquet       Alaska
    ├── grid_2026-11_as.parquet       American Samoa
    ├── grid_2026-11_conus.parquet    contiguous United States
    ├── grid_2026-11_gucnmi.parquet   Guam and the Northern Mariana Islands
    ├── grid_2026-11_himoi.parquet    Hawaii and Midway Atoll
    ├── grid_2026-11_prusvi.parquet   Puerto Rico and the U.S. Virgin Islands
    ├── grid_2026-11_counts.parquet   all regions, without polygons
    └── grid_2026-11.pmtiles          all regions
```

Each file name holds the release, as `YYYY-MM`,
so that files from different releases can sit side by side.
The same layout serves as a Hugging Face dataset repository;
[`dataset/README.md`](dataset/README.md) is a draft dataset card for it.

The files of the November 2026 release, as built on 2026-12-18:

| File | Rows | Bytes |
| --- | ---: | ---: |
| `grid_2026-11_ak.parquet` | 1,735,630 | 44,533,950 |
| `grid_2026-11_as.parquet` | 1,700 | 62,554 |
| `grid_2026-11_conus.parquet` | 8,108,548 | 212,300,264 |
| `grid_2026-11_gucnmi.parquet` | 7,291 | 215,217 |
| `grid_2026-11_himoi.parquet` | 29,869 | 820,395 |
| `grid_2026-11_prusvi.parquet` | 16,331 | 457,280 |
| `grid_2026-11_counts.parquet` | 9,899,369 | 145,641,656 |
| `grid_2026-11.pmtiles` | 4,430,697 features | 118,096,718 |

### Region GeoParquet files

One row per grid cell, following [GeoParquet 1.1](https://geoparquet.org/releases/v1.1.0/).

| Column | Type | Census name | Notes |
| --- | --- | --- | --- |
| `grid_id` | string | `GRID_ID` | `PP_RRRR_CCCC`, such as `CN_2934_4648` |
| `region` | string | | `AK`, `AS`, `CONUS`, `GUCNMI`, `HIMOI`, or `PRUSVI` |
| `grid_row` | int32 | | `RRRR`; rows increase from north to south, from 1 |
| `grid_col` | int32 | | `CCCC`; columns increase from west to east, from 1 |
| `housing_unit_addresses` | int32 | `TOTAL_HOUSING` | addresses of housing units and transitory units |
| `group_quarters_addresses` | int32 | `TOTAL_GROUP_QUARTERS` | addresses of group quarters |
| `state_usps` | list of string | `STATEUSPS_LIST` | split on `-`; `KY-OH` becomes `["KY", "OH"]` |
| `state_fips` | list of string | `STATEFP_LIST` | split on `-`, with leading zeros kept |
| `land_area_m2` | int32 | `AREALAND` | square meters |
| `water_area_m2` | int32 | `AREAWATER` | square meters |
| `centroid_lon` | double | `CENTLON` | degrees, parsed from text such as `-064.824558` |
| `centroid_lat` | double | `CENTLAT` | degrees, parsed from text such as `+17.630614` |
| `geometry` | binary (WKB) | | the cell's polygon, in the region's projection, in meters |
| `bbox` | struct of 4 doubles | | `xmin`, `ymin`, `xmax`, `ymax` of the polygon |

The `GRID_ID` prefix differs from the region's name for three regions:
`CN` is CONUS, `GC` is GUCNMI, `HM` is HIMOI, and `PV` is PRUSVI.
The GeoPackage's software-assigned `ID` column is not kept.

The `geo` metadata gives the region's CRS as PROJJSON,
taken from the GeoPackage unchanged, and names `bbox` as the covering column.
The Census Bureau's CRS definitions have no EPSG code,
and their datum is unnamed, on the GRS 1980 ellipsoid.
The file's metadata also has a `census_grid` key
with the release, the region, the source URLs, and the grid's origin:
the projected coordinates of the northwest corner of row 1, column 1.

The rows follow a Hilbert curve over the cell centers,
in row groups of 32,768 rows, compressed with zstd.
Each row group so covers a compact area,
and its minimum and maximum `centroid_lon`, `centroid_lat`, and `bbox` values
let a reader skip the row groups outside a query's area.
The `geometry` column has no statistics, because the minimum and maximum of WKB bytes
cannot filter rows and make the footer larger.

### Counts file

`grid_2026-11_counts.parquet` has the same columns as the region files
without `geometry` and `bbox`, for all regions,
in the order AK, AS, CONUS, GUCNMI, HIMOI, PRUSVI and, within each region,
in the order of the region file.

### PMTiles archive

The archive holds Mapbox Vector Tiles in Web Mercator, in one layer named `grid`,
from zoom level 0 to 10.
Each feature has four properties:

| Property | Type | Value |
| --- | --- | --- |
| `grid_id` | string | the `GRID_ID` of the cell, or of the northwest cell of the block |
| `block_size` | number | the block's edge length in cells: 1 for a cell |
| `housing_unit_addresses` | number | the sum over the block's cells |
| `group_quarters_addresses` | number | the sum over the block's cells |

| Zoom levels | Features |
| --- | --- |
| 9 and 10 | 1 km cells |
| 8 | blocks of 2 by 2 cells |
| 7 | blocks of 4 by 4 cells |
| ... | each zoom level doubles the block's edge |
| 0 | blocks of 512 by 512 cells |

A 1 km cell is about 3 pixels wide at zoom level 9 at the equator,
and 5 pixels wide at 45 degrees of latitude,
and each lower zoom level halves the size on screen;
doubling the block's edge keeps blocks at about the same number of pixels.
Maps can overzoom the cells of zoom level 10 at higher zoom levels.

Blocks follow the region's rows and columns:
the block of size *n* that holds a cell is
(`(grid_row - 1) // n`, `(grid_col - 1) // n`).
So every block's counts are true sums of its cells at every zoom level,
and the blocks of one zoom level never overlap.
A block's polygon is the rectangle from its first to its last row and column
that have a cell in the grid,
so the polygon depends only on the grid, not on the counts.
Blocks that cross the antimeridian in Alaska keep their shape.

tippecanoe runs with dropping, simplification, and the tile size limits turned off,
so no cell or block is dropped or thinned.
The checks below decode every tile at zoom levels 0 to 5
and compare the totals with the GeoParquet files.

**Cells without addresses are left out of the tiles.**
A cell or block appears only if it has at least one address of either kind.
Measured on the November 2026 release, all regions:

| | Features | Archive bytes | Intermediate GeoJSON bytes | Build time |
| --- | ---: | ---: | ---: | ---: |
| Cells without addresses left out | 4,430,697 | 118,097,227 | 1,520,523,607 | 64 s |
| Every cell kept | 13,216,266 | 342,506,023 | 4,554,934,346 | 164 s |

Leaving them out makes the archive 2.9 times smaller.
Alaska alone has 1,735,630 cells, and 12,973 of them have addresses.
A map loses only the outline of the grid over empty land and water,
and the GeoParquet files still hold every cell.
`census-grid build tiles --keep-empty` builds the other variant.

**One archive holds all six regions.**
A map then needs one source, one URL, and one layer,
and the regions do not overlap, so a tile holds the features of one region,
except at the lowest zoom levels where a tile holds several.
At zoom level 0 the one tile shows the whole country.
A map that needs one region can use the archive's bounds,
or `pmtiles extract --bbox` makes a smaller archive.
The archive's bounds span almost all longitudes,
because the regions lie on both sides of the antimeridian.

## Building

The pipeline needs [mise](https://mise.jdx.dev/),
[tippecanoe](https://github.com/felt/tippecanoe),
and the [`pmtiles`](https://github.com/protomaps/go-pmtiles) command-line tool.
On macOS, install them with Homebrew:

```sh
brew bundle
mise install
```

mise installs Python and [uv](https://docs.astral.sh/uv/),
and uv installs the Python dependencies from `uv.lock`.
The checks also run the GeoParquet validator from
[geoparquet-io](https://pypi.org/project/geoparquet-io/) with `uvx`.

Then build and check everything:

```sh
mise run build     # download, GeoParquet, counts file, PMTiles
mise run verify    # check the outputs against the source files
```

Or run the steps with the command-line tool:

```sh
uv run census-grid download PRUSVI
uv run census-grid build parquet PRUSVI
uv run census-grid build tiles PRUSVI
uv run census-grid verify parquet PRUSVI
uv run census-grid verify tiles PRUSVI
```

Each command takes region names (all regions by default) and these options:

| Option | Default |
| --- | --- |
| `--release YYYY-MM` | `2026-11` |
| `--grid-year YEAR` | the release's year |
| `--cache-dir DIR` | `$CENSUS_GRID_CACHE_DIR`, or the user cache directory, such as `~/Library/Caches/census-grid` |
| `-o`, `--output-dir DIR` | `$CENSUS_GRID_OUTPUT_DIR`, or `./output` |

A later release is one option away, such as `--release 2027-07`,
which reads `<REGION>_Grid_ACLF_072027.txt`.

Downloads go to the cache directory and are reused;
a download is kept only if its size equals the server's `Content-Length`.
The GeoPackages are extracted to the cache's `work` directory
and removed when each step ends,
as are the GeoJSON features for tippecanoe.
DuckDB's memory limit is 4 GB; data beyond it goes to the same directory.
The full build downloads 732 MB (732,197,534 bytes).
The cache and the outputs of one release take about 1.3 GB,
and the tile build writes up to 1.6 GB of intermediate files while it runs.

Measured on an Apple silicon Mac with 14 cores and 36 GB of memory:

| Step | Time | Peak memory |
| --- | ---: | ---: |
| `build parquet` (all regions, with the counts file) | 24 s | 4.8 GB |
| `build tiles` (all regions) | 66 s | 1.9 GB |
| `verify parquet` (all regions) | 18 s | 4.7 GB |
| `verify tiles` (all regions) | 165 s | 0.6 GB |

The times exclude downloads; the peak memory is the maximum resident set size.

Commands exit with 0 on success, 1 on an error, 2 on a usage error,
and 3 when a check fails.

### Checks

`census-grid verify parquet` compares each region file with its sources:
the row counts of the GeoParquet, the GeoPackage, and the count file;
the `GRID_ID` values that do not join, which it lists;
the sums of both counts and the count file's `TOTAL` row;
every value of every row;
that each polygon is a 1 km square, axis-aligned, at the position of its row and column,
within 10⁻⁶ m;
that the Census centroids match the squares' centers within 10⁻⁵ degrees;
the `geo` metadata;
and `gpio check spec`.

`census-grid verify tiles` checks the zoom range, the layer and its fields,
and the bounds with `pmtiles show`;
decodes every tile at zoom levels 0 to 5 and compares
the count of features and the sums with the GeoParquet files;
and decodes 3 by 3 tiles at every zoom level around one place in each region,
such as Portland, Oregon, and compares each feature's counts
with the sum of its cells in the GeoParquet file.

`mise run check` runs Ruff, ty, and the unit tests, which need no download.

Two scripts help a person look at the results.
`mise run demo:query` serves the release directory over local HTTP
and reports the bytes that a DuckDB query for Portland, Oregon, reads.
`mise run demo:render` draws the cells around Portland as a PNG in the cache directory.
`mise run dataset:card` copies the draft dataset card to the output directory.

## Example queries

With [DuckDB](https://duckdb.org/) 2.0 and its `spatial` extension,
in the release directory.
DuckDB reads the `geometry` column as a `GEOMETRY` with the region's CRS.

Addresses by region:

```sql
SELECT region, count(*) AS cells,
       sum(housing_unit_addresses) AS housing_unit_addresses,
       sum(group_quarters_addresses) AS group_quarters_addresses
FROM 'grid_2026-11_counts.parquet'
GROUP BY region
ORDER BY housing_unit_addresses DESC;
```

Cells around Portland, Oregon, over HTTP;
the filter on the centroids lets DuckDB read only a few row groups:

```sql
INSTALL httpfs; LOAD httpfs;
SELECT grid_id, housing_unit_addresses, geometry
FROM 'https://example.com/2026-11/grid_2026-11_conus.parquet'
WHERE centroid_lon BETWEEN -122.80 AND -122.50
  AND centroid_lat BETWEEN 45.43 AND 45.62;
```

Against a local HTTP server with range requests,
this query with all columns read 1,582,451 bytes of the 212,300,264-byte file,
in 4 requests, and returned 494 cells;
with sums of the two counts in place of the columns, it read 1,120,453 bytes in 5 requests.
`scripts/query_over_http.py` repeats the measurement.

One cell's polygon in longitude and latitude:

```sql
LOAD spatial;
SELECT grid_id, ST_Transform(geometry, 'EPSG:4326', always_xy := true) AS polygon
FROM 'grid_2026-11_conus.parquet'
WHERE grid_id = 'CN_0444_0772';
```

Blocks of 10 by 10 cells with the most housing-unit addresses:

```sql
SELECT (grid_row - 1) // 10 AS block_row, (grid_col - 1) // 10 AS block_col,
       sum(housing_unit_addresses) AS housing_unit_addresses
FROM 'grid_2026-11_conus.parquet'
GROUP BY ALL
ORDER BY housing_unit_addresses DESC
LIMIT 10;
```

A cell can lie in more than one state,
so a sum over `list_contains(state_usps, 'OR')` counts addresses
in the cells that touch Oregon, not the addresses in Oregon.

## Notes on the source files

- Each Address Count Listing File ends with a `TOTAL` row,
  such as `TOTAL|1655459|2502||||`,
  with the sums of the two counts.
  The pipeline keeps it out of the cell rows and checks the sums against it.
- The grid is not a full rectangle.
  The [Census Bureau's page](https://www.census.gov/geographies/grids.html)
  describes two cells that are missing on purpose along the Rio Grande;
  they are `CN_2824_2135` and `CN_2414_1820`.
  A third interior gap, `CN_0566_4499`, lies in water off the coast of Maine.
  Some cells extend past the 12-nautical-mile limit, as the page also describes.
- The page's example ID `CN_2934_4648` is not in the 2026 grid,
  whose CONUS rows end at 2926 and columns at 4645.

## Source and license

Source: U.S. Census Bureau, Statistical Grid, 2026 grid spatial files and
Address Count Listing Files, November 2026 release,
<https://www.census.gov/geographies/grids.html>.
The U.S. Census Bureau does not endorse these outputs or this pipeline.
