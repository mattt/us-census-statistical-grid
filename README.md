# us-census-statistical-grid

This repository holds `census-grid`, a small pipeline that converts the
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

| File | Rows or features | Bytes |
| --- | ---: | ---: |
| `grid_2026-11_ak.parquet` | 1,735,630 | 44,533,993 |
| `grid_2026-11_as.parquet` | 1,700 | 62,605 |
| `grid_2026-11_conus.parquet` | 8,108,548 | 212,300,303 |
| `grid_2026-11_gucnmi.parquet` | 7,291 | 215,256 |
| `grid_2026-11_himoi.parquet` | 29,869 | 820,434 |
| `grid_2026-11_prusvi.parquet` | 16,331 | 457,331 |
| `grid_2026-11_counts.parquet` | 9,899,369 | 145,641,749 |
| `grid_2026-11.pmtiles` | 4,430,697 input features | 118,096,600 |

The 4,430,697 features are the cells and blocks that the pipeline gives tippecanoe.
The archive stores 8,292,438 feature records in 15,364 tiles,
because a feature that touches several tiles has a copy in each.

The Parquet files are the same, byte for byte, each time they are built
from the same sources with the same code.
The archive is not:
the order of the features in a tile can change from one build to the next,
so the compressed tiles, and the archive's size, differ by some bytes,
while each tile holds the same features.

### Region GeoParquet files

One row per grid cell, following [GeoParquet 1.1](https://geoparquet.org/releases/v1.1.0/).

| Column | Type | Census name | Notes |
| --- | --- | --- | --- |
| `grid_id` | string | `GRID_ID` | `PP_RRRR_CCCC`, such as `CN_1373_3476` |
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

The `GRID_ID` prefix differs from the region's name for four regions:
`CN` is CONUS, `GC` is GUCNMI, `HM` is HIMOI, and `PV` is PRUSVI.
The GeoPackage's software-assigned `ID` column is not kept.

The `geo` metadata gives the region's CRS as PROJJSON,
as GDAL converts it from the GeoPackage's WKT definition,
and names `bbox` as the covering column.
The files omit an identifier, such as an EPSG code, for each projected CRS;
the PROJJSON gives each definition in full instead.
The CONUS CRS is named `NAD83 / Conus Albers`,
and its datum, the North American Datum 1983, has the EPSG code 6269.
pyproj 3.8.0, with PROJ 9.8.1, identifies the CONUS CRS as EPSG:5070
and finds it equal to EPSG:5070 when axis order is ignored;
check this with your own PROJ version before you rely on it.
The CRS of the other five regions have an unnamed datum on the GRS 1980 ellipsoid.
The file's metadata also has a `census_grid` key
with the release, the grid year, the region, the source URLs, and the grid's origin:
the projected coordinates of the northwest corner of row 1, column 1.

The rows follow a Hilbert curve over the cell centers,
in row groups of 32,768 rows, compressed with zstd.
Most row groups so cover a compact area,
and their minimum and maximum `centroid_lon`, `centroid_lat`, and `bbox` values
let a reader skip the row groups outside a query's area.
Some row groups span much more:
in the November 2026 files, the longer side of a row group's extent
has a median of 343 km in Alaska and 289 km in CONUS,
but one Alaska row group spans 1,829 by 1,227 km.
AS, GUCNMI, HIMOI, and PRUSVI have fewer than 32,768 cells each,
so each has one row group, which spans the whole region,
up to 2,405 by 1,073 km for HIMOI.
The `geometry` column has no statistics, because the minimum and maximum of WKB bytes
cannot filter rows and make the footer larger.

### Counts file

`grid_2026-11_counts.parquet` has the same columns as the region files
without `geometry` and `bbox`, for all regions,
in the order AK, AS, CONUS, GUCNMI, HIMOI, PRUSVI and, within each region,
in the order of the region file.
Its `census_grid` metadata names the release, the grid year, and the region files.

### PMTiles archive

The archive holds Mapbox Vector Tiles in Web Mercator, in one layer named `grid`,
from zoom level 0 to 10.
Each feature has four properties:

| Property | Type | Value |
| --- | --- | --- |
| `grid_id` | string | the `GRID_ID` of the cell, or the ID of the block's nominal northwest position, which may have no cell |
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

On a map whose tiles are 256 pixels wide,
a 1 km cell is about 3 pixels wide at zoom level 9 at the equator,
and 5 pixels wide at 45 degrees of latitude;
with 512-pixel tiles it is twice as wide.
In both cases,
each lower zoom level halves the size on screen;
doubling the block's edge keeps blocks at about the same number of pixels.
Maps can overzoom the cells of zoom level 10 at higher zoom levels.

Blocks follow the region's rows and columns:
the block of size *n* that holds a cell is
(`(grid_row - 1) // n`, `(grid_col - 1) // n`).
So every block's counts are true sums of its cells at every zoom level,
and each cell is in exactly one block of each zoom level.

**Block polygons are approximate display shapes.**
A block's polygon is the rectangle, in the region's projection,
from the first to the last row and column of the block that have a cell in the grid,
transformed to longitude and latitude by its four corners.
The polygon is not the union of the block's cells.
In the projected grid, the blocks of one zoom level do not overlap,
but their longitude and latitude rectangles can overlap,
most at the lowest zoom levels, where a block spans hundreds of kilometers.
At zoom level 0, for example, 23 pairs of the 72 features overlap.
Blocks that cross the antimeridian in Alaska keep their shape.

**A block's `grid_id` names a position, not always a cell.**
It is the ID of the block's northwest position, row `first_row` and column `first_col`,
and that position may have no cell in the Census grid.
At zoom level 0, 38 of the 72 block IDs are not Census cells.

To count addresses from the tiles without double counting,
count each `grid_id` once per zoom level:
a feature near a tile's edge appears in each tile that it touches,
with the same ID and counts.
Do not sum the features under an area of the map
from polygons that overlap at low zoom levels.
The Parquet files give exact sums over whole cells.
They cannot give exact totals for an area whose boundary cuts cells,
such as a state:
a cell that touches two states has one count, with no split by state.

tippecanoe runs with dropping, simplification, and the tile size limits turned off,
so no cell or block is dropped or thinned.

**Cells without addresses are left out of the tiles.**
A cell or block appears only if it has at least one address of either kind.
Measured on 2026-12-18 with two separate builds of the November 2026 release,
all regions, with an earlier version of the pipeline,
whose archive metadata did not hold the grid year;
so the first archive's size differs from that of the release's archive above:

| | Input features | Archive bytes | Intermediate GeoJSON bytes | Build time |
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
The archive's bounds span almost all longitudes,
because the regions lie on both sides of the antimeridian,
so they do not help a map find one region.
`pmtiles extract --bbox` keeps whole tiles,
so at low zoom levels it keeps the features of other regions too.
A map that needs only one region's features should use an archive of that region,
such as the one that `census-grid build tiles PRUSVI` builds.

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
mise exec -- uv run census-grid download PRUSVI
mise exec -- uv run census-grid build parquet PRUSVI
mise exec -- uv run census-grid build tiles PRUSVI
mise exec -- uv run census-grid verify parquet PRUSVI
mise exec -- uv run census-grid verify tiles PRUSVI
```

`mise exec --` runs a command with the tools that mise installs, such as uv,
also in a shell where mise is not activated.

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
and the tile build needs about 2.1 GB of free space while it runs:
the GeoJSON features for tippecanoe take 1.5 GB (1,520,523,607 bytes),
and tippecanoe's own temporary files take more.
The 2.1 GB is the largest drop in free disk space
during one build of all regions on 2026-12-18.

Measured on 2026-12-18, on an Apple silicon Mac with 14 cores and 36 GB of memory,
with the downloads in the cache:

| Step | Time | Peak memory |
| --- | ---: | ---: |
| `build parquet` (all regions, with the counts file) | 24 s | 4.8 GB |
| `build tiles` (all regions) | 66 s | 2.0 GB |
| `verify parquet` (all regions) | 25 s | 5.3 GB |
| `verify tiles` (all regions) | 192 s | 1.4 GB |

The times exclude downloads; the peak memory is the maximum resident set size.

Commands exit with 0 on success, 1 on an error, 2 on a usage error,
and 3 when a check fails.

### Checks

`census-grid build parquet` refuses to write a region file
unless its sources match one to one:
every `GRID_ID` must be well formed, with the region's prefix,
and unique in the GeoPackage and in the count file;
every cell must have a count row and every count row a cell;
every count and area in a cell row must be a whole number of 1 to 9 ASCII digits,
and the two counts of the `TOTAL` row must be whole numbers of ASCII digits;
and the count file's `TOTAL` row must equal the sums of its rows.
It also refuses to build the counts file or the tiles
from region files whose metadata names another region, release, or grid year.

`census-grid verify parquet` compares each region file with its sources:
the region, release, and grid year in its metadata;
the row counts of the GeoParquet, the GeoPackage, and the count file;
the count file read line by line in Python, apart from the DuckDB parser,
for malformed lines, its row count, its sums, and its `TOTAL` row;
the `GRID_ID` values that do not join, of which it lists up to ten on each side;
every value of every row;
that the required columns, which are all but the state lists and the areas,
have a value in every row;
that each polygon is a 1 km square, axis-aligned, at the position of its row and column,
within 10⁻⁶ m;
that the Census centroids match the squares' centers within 10⁻⁵ degrees;
the `geo` metadata;
and `gpio check spec`.
When it checks all regions, it also requires the counts file,
and checks its release, grid year, and list of region files,
and that each of its rows equals the row at the same position
in the region files, read in the order AK, AS, CONUS, GUCNMI, HIMOI, PRUSVI.

`census-grid verify tiles` takes the same `--keep-empty` and `--max-zoom` options
as `build tiles`, and computes what the archive should hold
from those options and the GeoParquet files.
It checks:

- that the build settings in the archive's `census_grid` metadata,
  and the zoom range in its header, equal the expected ones;
- the tile type, the layer, and its fields;
- that the archive's bounds equal, within 10⁻⁵ degrees,
  the extent of the corners of every expected cell and block polygon,
  or span all longitudes when a polygon crosses the antimeridian;
- at zoom levels 0 to 5, that the set of `grid_id` values in the union of all tiles
  equals the set of expected blocks, with the same integer counts and block size,
  and that copies of a feature in adjacent tiles agree;
  it does not check which tile holds each feature;
- at every zoom level, in the union of the 3 by 3 tiles around one place in each region,
  such as Portland, Oregon,
  that each feature of the region is an expected block,
  with the zoom level's block size, integer counts equal to the sums of its cells,
  and alignment to a block's first row and column;
  that every other feature has a well-formed ID with the prefix of a region in the archive;
  and that no expected block with a cell centroid in those tiles is missing;
- in the center tile of those 3 by 3, that the tile holds every expected block
  whose rectangle lies wholly inside it,
  and that each such polygon's bounding box lies within 3 tile units, of 4,096,
  of its expected rectangle's;
- that every tile it decodes has a layer extent of 4,096.

It does not decode every tile at zoom levels 6 to 10,
so it does not prove that every feature at those levels is present and correct
outside the places that it checks.
It compares bounding boxes, not polygon shapes,
and only in the center tiles.

`mise run check` runs Ruff, ty, and the unit tests,
which need none of the Census Bureau's files.
The unit tests, like the pipeline, need DuckDB's `spatial` extension:
the first run with an empty DuckDB extension directory, such as on a new machine,
downloads it;
the query script also downloads the `httpfs` extension on its first run.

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

Against a local HTTP server with range requests, on 2026-12-18,
this query with all columns read 1,582,490 bytes of the 212,300,303-byte file,
in 4 range GET requests after 1 HEAD request, and returned 494 cells;
with sums of the two counts in place of the columns,
it read 1,120,492 bytes in 5 range GET requests after 1 HEAD request.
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

A cell can lie in more than one state, and its counts are not split by state:
`CN_1373_3476` touches Kentucky and Ohio and has 14 housing-unit addresses,
with no way to tell how many are in each.
So a sum over `list_contains(state_usps, 'OR')` counts addresses
in the cells that touch Oregon, not the addresses in Oregon.
In the November 2026 release, 47,447 cells list more than one state.
A state's exact total needs no allocation where every cell lists that state alone;
all 1,735,630 Alaska cells, for example, list only `AK`.
Where cells list more than one state, these files cannot split their counts,
so no query of them gives the exact total of those states.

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
The code is under the MIT license, in [`LICENSE`](LICENSE),
and the dataset files are released under
[CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).
