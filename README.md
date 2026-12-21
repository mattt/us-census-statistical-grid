# us-census-statistical-grid

`census-grid` joins the
[U.S. Census Bureau Statistical Grid](https://www.census.gov/geographies/grids.html)
with counts of housing-unit and group-quarters addresses for each 1 km square.

[Download the November 2026 files from Hugging Face](https://huggingface.co/datasets/mattt/us-census-statistical-grid)
or [build them yourself](#building).
Use **GeoParquet** for cell polygons and counts by region,
**Parquet** for counts across all six regions, or **PMTiles** for web maps.

## Files

By default, `census-grid` writes each release to `output/YYYY-MM/`.
The November 2026 files use the 2026 grid.
The [dataset card](dataset/README.md) lists the regions and address totals.

| File | Coverage | Rows or features | Size |
| --- | --- | ---: | ---: |
| `grid_2026-11_ak.parquet` | Alaska | 1,735,630 | 44.5 MB |
| `grid_2026-11_as.parquet` | American Samoa | 1,700 | 62.6 kB |
| `grid_2026-11_conus.parquet` | Contiguous United States | 8,108,548 | 212 MB |
| `grid_2026-11_gucnmi.parquet` | Guam and the Northern Mariana Islands | 7,291 | 215 kB |
| `grid_2026-11_himoi.parquet` | Hawaii and Midway Atoll | 29,869 | 820 kB |
| `grid_2026-11_prusvi.parquet` | Puerto Rico and the U.S. Virgin Islands | 16,331 | 457 kB |
| `grid_2026-11_counts.parquet` | All regions, counts only | 9,899,369 | 146 MB |
| `grid_2026-11.pmtiles` | All regions, vector tiles | 4,430,697 input features | 118 MB |

File sizes use decimal units.
A cell or block can appear in more than one tile,
so the table counts features before tiling.

### Checksums

Each build writes `SHA256SUMS` in the release directory.
Run `census-grid verify checksums` to check the output files against it.

With the same sources, code, and dependencies in `uv.lock`,
you can reproduce the seven Parquet files byte for byte.
The order of features in a tile can change between builds,
so the PMTiles checksum applies only to that copy of the archive.

To compare a local build with the
[November 2026 Parquet checksums](checksums/2026-11-parquet.sha256),
run these commands from the repository root.

```sh
cd output/2026-11
shasum -a 256 --check ../../checksums/2026-11-parquet.sha256
```

## Example queries

Run [DuckDB](https://duckdb.org/) 2.0 in the release directory.
Its `spatial` extension reads `geometry` as `GEOMETRY` with the region's CRS.

### Addresses by region

```sql
SELECT region, count(*) AS cells,
       sum(housing_unit_addresses) AS housing_unit_addresses,
       sum(group_quarters_addresses) AS group_quarters_addresses
FROM 'grid_2026-11_counts.parquet'
GROUP BY region
ORDER BY housing_unit_addresses DESC;
```

### Cells around Portland, Oregon, over HTTP

DuckDB can skip parts of the remote file
when you filter by the longitude and latitude of each cell's center.

```sql
INSTALL httpfs; LOAD httpfs;
SELECT grid_id, housing_unit_addresses, geometry
FROM 'https://huggingface.co/datasets/mattt/us-census-statistical-grid/resolve/main/2026-11/grid_2026-11_conus.parquet'
WHERE centroid_lon BETWEEN -122.80 AND -122.50
  AND centroid_lat BETWEEN 45.43 AND 45.62;
```

Run `mise run demo:query` after a local build
to see how much data DuckDB reads over HTTP.

### One cell in longitude and latitude

```sql
LOAD spatial;
SELECT grid_id, ST_Transform(geometry, 'EPSG:4326', always_xy := true) AS polygon
FROM 'grid_2026-11_conus.parquet'
WHERE grid_id = 'CN_0444_0772';
```

### Blocks of 10 by 10 cells with the most housing-unit addresses

```sql
SELECT (grid_row - 1) // 10 AS block_row, (grid_col - 1) // 10 AS block_col,
       sum(housing_unit_addresses) AS housing_unit_addresses
FROM 'grid_2026-11_conus.parquet'
GROUP BY ALL
ORDER BY housing_unit_addresses DESC
LIMIT 10;
```

### State boundaries

The Census Bureau counts addresses by cell, even where a state line divides a cell.
For example, cell `CN_1373_3476` has 14 housing-unit addresses.
The data doesn't say how many are in Kentucky and how many are in Ohio.

Filtering with `list_contains(state_usps, 'OR')` includes every address
in each cell that touches Oregon, even those across the state line.
You can sum cells for an exact state total in Alaska,
where every cell lists only `AK`.

## GeoParquet

The grid divides the United States, Puerto Rico, and the Island Areas
into 1 km by 1 km cells.
Each region has its own Albers equal-area conic projection
and one [GeoParquet 1.1](https://geoparquet.org/releases/v1.1.0/) file
with one row per cell.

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

The `GRID_ID` prefix differs from the region name for CONUS (`CN`),
GUCNMI (`GC`), HIMOI (`HM`), and PRUSVI (`PV`).
The GeoPackage's software-assigned `ID` is omitted.

### Metadata

`geo` names `bbox` as the covering column and gives the full projected CRS
as PROJJSON, converted by GDAL from GeoPackage WKT.
It omits the projected CRS identifier, such as an EPSG code.

CONUS uses `NAD83 / Conus Albers`.
Ignoring axis order, pyproj identifies this projection as EPSG:5070.
Check the axis order before using that code.
The other five regions use an unnamed datum on the GRS 1980 ellipsoid.

`census_grid` records the release, grid year, region, source URLs,
and projected grid origin (northwest corner of row 1, column 1).

Rows follow a Hilbert curve so nearby cells tend to fall in the same row group.
Readers can use the ranges of `centroid_lon`, `centroid_lat`, and `bbox`
to skip groups outside the query area.
The four smaller regions each fit in a single row group.

### Counts file

`grid_2026-11_counts.parquet` combines AK, AS, CONUS, GUCNMI, HIMOI, and PRUSVI
in that order, preserving row order and all columns except `geometry` and `bbox`.
Its `census_grid` metadata lists the release, grid year, and region files.

## PMTiles

The archive contains one Mapbox Vector Tile layer, `grid`,
for all six regions at zoom levels 0 to 10.
The cells are square in each region's Albers projection.
On a north-up Web Mercator map,
[the grid can look tilted](examples/cloudflare/README.md#the-grids-angle-on-the-map).

The regions lie on both sides of the antimeridian,
so the archive's bounds span almost all longitudes.
`pmtiles extract --bbox` keeps whole tiles,
which can include other regions at low zoom levels.
To get just one region, build it separately with a command such as
`census-grid build tiles PRUSVI`.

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

Maps can overzoom the level 10 cells.

### Counting addresses

Count each `grid_id` once per zoom level.
Adjacent tiles repeat IDs and counts for shared features.
Each cell belongs to exactly one block per level.
For size *n*, the block's row and column are
(`(grid_row - 1) // n`, `(grid_col - 1) // n`).

Block counts are exact sums.
The polygons are approximate.
Each polygon comes from the four corners of a rectangle
around the block's cells in the region's projection.
On the map, neighboring polygons can overlap, especially at low zoom levels.
For exact totals, sum whole cells in the Parquet files.

### Empty cells

By default, tiles omit cells and blocks with no addresses of either kind.
Use `census-grid build tiles --keep-empty` to show the grid over empty areas.
GeoParquet always includes every cell.

## Building

Install [mise](https://mise.jdx.dev/),
[tippecanoe](https://github.com/felt/tippecanoe),
and the [`pmtiles` CLI](https://github.com/protomaps/go-pmtiles).
On macOS, use Homebrew.

```sh
brew bundle
mise install
```

mise installs Python, [uv](https://docs.astral.sh/uv/),
and Node.js, which only the example site in `examples/cloudflare` uses.
uv installs dependencies from `uv.lock`.

### All regions

```sh
mise run build     # download, GeoParquet, counts file, PMTiles
mise run verify    # check the outputs against SHA256SUMS and the source files
```

### One region

```sh
mise exec -- uv run census-grid download PRUSVI
mise exec -- uv run census-grid build parquet PRUSVI
mise exec -- uv run census-grid build tiles PRUSVI
mise exec -- uv run census-grid verify parquet PRUSVI
mise exec -- uv run census-grid verify tiles PRUSVI
```

`mise exec --` provides mise's tools, such as uv, in shells where mise isn't activated.

### With or without a clone

In a clone, after `mise install`, run `uv run census-grid` as above.
You can also run `census-grid` directly from GitHub with `uvx`.

```sh
uvx git+https://github.com/mattt/us-census-statistical-grid build parquet PRUSVI
```

Either way, `build tiles` needs tippecanoe and `pmtiles` on your `PATH`.
`build parquet` downloads any sources missing from the cache,
so `download` is optional.

By default, commands run for all regions.
You can specify regions for any command except `verify checksums`.
It checks the whole release directory
and accepts only `--release` and `-o`/`--output-dir`.

| Option | Default |
| --- | --- |
| `--release YYYY-MM` | `2026-11` |
| `--grid-year YEAR` | the release's year |
| `--cache-dir DIR` | `$CENSUS_GRID_CACHE_DIR`, or the user cache directory, such as `~/Library/Caches/census-grid` |
| `-o`, `--output-dir DIR` | `$CENSUS_GRID_OUTPUT_DIR`, or `./output` |

For example, `--release 2027-07` reads `<REGION>_Grid_ACLF_072027.txt`.

Commands return 0 on success, 1 on error, 2 on usage error,
or 3 on verification failure.

### Disk space

Allow a few gigabytes of free space for a full build.
The November 2026 downloads and output files take about 1.3 GB together.
Tiling needs additional space for temporary files,
especially with `--keep-empty`.

### Examples

`mise run demo:render` draws the cells around Portland as a PNG in the cache directory.
`mise run dataset:card` copies the dataset card to the output directory.

The [Cloudflare example](examples/cloudflare/README.md) maps the grid
using HTTP range requests to Hugging Face or a Worker backed by R2.
Run `mise run example:dev` and open <http://localhost:4731/>.

## Checks

### Source files

The Census Bureau publishes grid shapefiles, GeoPackages, and file geodatabases.
It publishes pipe-delimited Address Count Listing Files twice yearly.

The [Census Bureau's page](https://www.census.gov/geographies/grids.html)
notes two intentional gaps along the Rio Grande (`CN_2824_2135` and `CN_2414_1820`)
and cells extending past the 12-nautical-mile limit.
A third interior gap, `CN_0566_4499`, lies in water off Maine.

`census-grid build parquet` joins each cell to exactly one address record
by `GRID_ID`.
It checks the sum of each count against the `TOTAL` row at the end of each file
and leaves that row out of the output.
The counts and tile builds reject files with the wrong region, release, or grid year.

### Parquet

`census-grid verify parquet` compares each cell's values with the source files.
It checks the metadata, row counts, and totals,
and verifies that each polygon is a 1 km square at the expected position.
It also runs [geoparquet-io](https://pypi.org/project/geoparquet-io/)'s
`gpio check spec`.

When you verify all regions, the verifier also requires the counts file
and compares it row by row with the regional files.

### Tiles

Use the same `--keep-empty` and `--max-zoom` options
for `census-grid verify tiles` as you used for `build tiles`.
The verifier checks the archive metadata, bounds, and layer properties.

At zoom levels 0 to 5, it compares the IDs, block sizes, and address counts
across all tiles at each level with the values from GeoParquet.
Copies of the same feature must agree.
This check doesn't tell you whether each feature is in the right tile.

At every zoom level, the verifier samples a 3 by 3 group of tiles
around one location in each region.
It checks positions only for blocks that fit entirely inside the center tile,
and compares bounding boxes without checking polygon shapes.
At levels 6 to 10, errors outside the samples can go undetected.

### Development

`mise run check` runs Ruff, ty, and the unit tests,
which run without the Census files.
DuckDB downloads `spatial` on first use.
The HTTP query also needs `httpfs`.

## Source and license

Source: U.S. Census Bureau, Statistical Grid, 2026 grid spatial files and
Address Count Listing Files, November 2026 release,
<https://www.census.gov/geographies/grids.html>.
The U.S. Census Bureau does not endorse these outputs or this pipeline.
The code is under the MIT license, in [`LICENSE`](LICENSE),
and the dataset files are released under
[CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).
