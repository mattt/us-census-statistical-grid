# us-census-statistical-grid

This repository holds `census-grid`, which converts the
[U.S. Census Bureau Statistical Grid](https://www.census.gov/geographies/grids.html)
and its housing-unit and group-quarters address counts to GeoParquet and PMTiles.

Use **GeoParquet** for cell polygons and counts by region,
**Parquet** for counts across all six regions, or **PMTiles** for web maps.

The outputs come from the November 2026 release (`112026`) of the address counts
and the 2026 grid.
The built files of this release are in the Hugging Face dataset
[`mattt/us-census-statistical-grid`](https://huggingface.co/datasets/mattt/us-census-statistical-grid).
**The U.S. Census Bureau does not endorse these outputs or this pipeline.**

## Files

Releases use separate directories under `./output` by default.
The `YYYY-MM` in each filename lets you store releases together.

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
    ├── grid_2026-11.pmtiles          all regions
    └── SHA256SUMS                    SHA-256 checksums of the files above
```

[`dataset/README.md`](dataset/README.md) is the Hugging Face dataset card
for this layout.

### November 2026 release, built on 2026-12-18

| File | Rows or features | Size |
| --- | ---: | ---: |
| `grid_2026-11_ak.parquet` | 1,735,630 | 44.5 MB |
| `grid_2026-11_as.parquet` | 1,700 | 62.6 kB |
| `grid_2026-11_conus.parquet` | 8,108,548 | 212 MB |
| `grid_2026-11_gucnmi.parquet` | 7,291 | 215 kB |
| `grid_2026-11_himoi.parquet` | 29,869 | 820 kB |
| `grid_2026-11_prusvi.parquet` | 16,331 | 457 kB |
| `grid_2026-11_counts.parquet` | 9,899,369 | 146 MB |
| `grid_2026-11.pmtiles` | 4,430,697 input features | 118 MB |

Sizes use decimal units: 1 MB is 1,000,000 bytes.
Tools such as `ls -lh` use binary units, where M is 1,048,576 bytes,
and show smaller numbers.

tippecanoe takes 4,430,697 cells and blocks as input.
Copying each feature into every tile it touches gives
8,292,438 records in 15,364 tiles.

### Checksums

Each build writes `SHA256SUMS` in the release directory,
with the SHA-256 checksum of every output file there.
`sha256sum --check` and `shasum -a 256 --check` read it,
and `census-grid verify checksums` checks the files against it.
A second build of the same release waits until the first one ends,
so that each `SHA256SUMS` lists every output file.

The seven Parquet files are the same bytes on every build
from the same sources, code, and dependency versions in `uv.lock`,
so their checksums let you confirm a rebuild.
The tile archive keeps the same features in each tile,
but their order can change between builds,
so its bytes differ and its checksum identifies only one published build.

[`checksums/2026-11-parquet.sha256`](checksums/2026-11-parquet.sha256)
holds the checksums of the November 2026 Parquet files, without the archive.
To check a rebuild against it, run this from the repository:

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

Filtering by centroid lets DuckDB read just a few row groups.

```sql
INSTALL httpfs; LOAD httpfs;
SELECT grid_id, housing_unit_addresses, geometry
FROM 'https://huggingface.co/datasets/mattt/us-census-statistical-grid/resolve/main/2026-11/grid_2026-11_conus.parquet'
WHERE centroid_lon BETWEEN -122.80 AND -122.50
  AND centroid_lat BETWEEN 45.43 AND 45.62;
```

On 2026-12-18, selecting all columns with this filter returned 494 cells
from a local HTTP server.
DuckDB read 1.58 MB of the 212 MB file
in 4 range GET requests after 1 HEAD request.
Summing both counts took 1.12 MB
in 5 range GET requests after 1 HEAD request.
`scripts/query_over_http.py` repeats the measurement.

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

Parquet gives exact sums only for whole cells.
In the November 2026 release, 47,447 cells list multiple states.
For example, `CN_1373_3476` touches Kentucky and Ohio,
with no breakdown of its 14 housing-unit addresses by state.

Summing over `list_contains(state_usps, 'OR')` counts all addresses
in cells touching Oregon.
A state whose cells all list only that state needs no allocation;
all 1,735,630 Alaska cells, for example, list only `AK`.
Where cells list multiple states, these files can't give exact totals for those states.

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

CONUS uses `NAD83 / Conus Albers` on North American Datum 1983 (EPSG 6269).
pyproj 3.8.0 with PROJ 9.8.1 identifies this CRS as EPSG:5070
and finds it equal to EPSG:5070 when ignoring axis order.
Check with your PROJ version before relying on this.
The other five regions use an unnamed datum on the GRS 1980 ellipsoid.

`census_grid` records the release, grid year, region, source URLs,
and projected grid origin (northwest corner of row 1, column 1).

Rows follow a Hilbert curve over cell centers,
so most zstd-compressed groups of 32,768 rows cover a compact area.
Readers can skip groups outside a query using minimum and maximum
`centroid_lon`, `centroid_lat`, and `bbox` values.
In the November 2026 files, the median of a group's longer side
is 343 km in Alaska and 289 km in CONUS,
but one Alaska group spans 1,829 by 1,227 km.
AS, GUCNMI, HIMOI, and PRUSVI each have fewer than 32,768 cells,
so each has one group spanning the whole region,
up to 2,405 by 1,073 km for HIMOI.
`geometry` omits these statistics because WKB byte ranges enlarge the footer
without helping filter rows.

### Counts file

`grid_2026-11_counts.parquet` combines AK, AS, CONUS, GUCNMI, HIMOI, and PRUSVI
in that order, preserving row order and all columns except `geometry` and `bbox`.
Its `census_grid` metadata lists the release, grid year, and region files.

## PMTiles

One source, URL, and layer (`grid`) serve all six regions
as Mapbox Vector Tiles in Web Mercator at zoom levels 0 to 10.
Regions don't overlap, so only the lowest levels mix regions in a tile.
At level 0, one tile covers the country.
Each cell is a square in its region's Albers projection,
so on a north-up Web Mercator map the cells look turned,
by up to about 18 degrees at the east and west edges of the contiguous United States;
[`examples/cloudflare`](examples/cloudflare/README.md#the-grids-angle-on-the-map)
says how that angle was computed.

The archive's bounds span almost all longitudes,
because the regions lie on both sides of the antimeridian,
so they can't locate one region.
`pmtiles extract --bbox` keeps whole tiles, with other regions' features at low levels.
For one region's features alone, build that region's archive,
such as with `census-grid build tiles PRUSVI`.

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

With 256-pixel tiles, a 1 km cell is about 3 pixels wide at zoom level 9 at the equator,
and 5 pixels wide at 45 degrees of latitude; 512-pixel tiles double that.
Each lower zoom level halves the size on screen;
doubling the block's edge keeps blocks at about the same number of pixels.
Maps can overzoom the level 10 cells.

### Counting addresses

Count each `grid_id` once per zoom level.
Adjacent tiles repeat IDs and counts for shared features.
Each cell belongs to exactly one block per level.
For size *n*, the block's row and column are
(`(grid_row - 1) // n`, `(grid_col - 1) // n`).

A block's `grid_id` gives its nominal northwest position (`first_row`, `first_col`).
At level 0, 38 of 72 block IDs have no corresponding Census cell.

**Block counts are exact sums, but polygons are approximate.**
In the region's projection, each rectangle spans the block's first and last
rows and columns containing cells.
The pipeline transforms its four corners to longitude and latitude
without taking the union of the cells.

At each level, projected blocks don't overlap.
Their display polygons can overlap, especially at the lowest levels,
where blocks span hundreds of kilometers.
At level 0, 23 pairs of the 72 features overlap.
In Alaska, blocks crossing the antimeridian keep their shape.
Don't sum counts over overlapping polygons to get an area total.

### Empty cells

By default, tiles omit cells and blocks without addresses of either kind.
Only 12,973 of Alaska's 1,735,630 cells have addresses.
The archive is 2.9 times smaller, and maps lose only grid outlines
over empty land and water.
GeoParquet keeps every cell.

Use `census-grid build tiles --keep-empty` to include empty cells.
tippecanoe runs without dropping, simplification, or tile size limits,
so it keeps every input cell and block without thinning.

Both builds below used all regions of the November 2026 release on 2026-12-18.

| | Input features | Archive | Intermediate GeoJSON | Build time |
| --- | ---: | ---: | ---: | ---: |
| Cells without addresses left out | 4,430,697 | 118 MB | 1.52 GB | 64 s |
| Every cell kept | 13,216,266 | 343 MB | 4.55 GB | 164 s |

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
Without a clone, uvx runs the command from GitHub.
The package and the command share the name `census-grid`,
so uvx needs no command name:

```sh
uvx git+https://github.com/mattt/us-census-statistical-grid build parquet PRUSVI
```

Either way, `build tiles` needs tippecanoe and `pmtiles` on your `PATH`.
`build parquet` downloads any sources missing from the cache,
so `download` is optional.

Commands accept region names and default to all regions,
except `verify checksums`.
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

### Build time and resources

A full build downloads 732 MB.
Only downloads matching `Content-Length` are cached for reuse.
One release takes about 1.3 GB including the cache.
Tiling needs about 2.1 GB of free space while it runs:
1.52 GB of GeoJSON for tippecanoe,
plus tippecanoe's own temporary files.
The 2.1 GB is the largest drop in free disk space
during one build of all regions on 2026-12-18.

Each step removes extracted GeoPackages and tippecanoe GeoJSON
from the cache's `work` directory on exit.
DuckDB writes data beyond its 4 GB memory limit there too.

Measurements on 2026-12-18 used an Apple silicon Mac (14 cores, 36 GB)
with downloads already cached.
Peak memory is maximum resident set size.

| Step | Time | Peak memory |
| --- | ---: | ---: |
| `build parquet` (all regions, with the counts file) | 24 s | 4.8 GB |
| `build tiles` (all regions) | 66 s | 2.0 GB |
| `verify parquet` (all regions) | 25 s | 5.3 GB |
| `verify tiles` (all regions) | 192 s | 1.4 GB |

### Examples

`mise run demo:query` serves the release directory over local HTTP
and reports bytes read by the Portland query.
`mise run demo:render` draws the cells around Portland as a PNG in the cache directory.
`mise run dataset:card` copies the dataset card to the output directory.

[`examples/cloudflare`](examples/cloudflare/README.md) is a one-page map of the PMTiles archive
that reads it with range requests, from Hugging Face or from an R2 bucket through a Worker.
`mise run example:dev` runs it on <http://localhost:4731/>,
and its README covers deployment and cost.

## Checks

### Source files

The Census Bureau publishes grid shapefiles, GeoPackages, and file geodatabases.
It publishes pipe-delimited Address Count Listing Files twice yearly.

The [Census Bureau's page](https://www.census.gov/geographies/grids.html)
notes two intentional gaps along the Rio Grande (`CN_2824_2135` and `CN_2414_1820`)
and cells extending past the 12-nautical-mile limit.
A third interior gap, `CN_0566_4499`, lies in water off Maine.
The page's example `CN_2934_4648` falls outside the 2026 grid.
CONUS rows end at 2926 and columns at 4645.

`census-grid build parquet` requires a one-to-one match between cells and count rows.
Each source must have unique, well-formed `GRID_ID` values
with the region's prefix.
Every count and area in a cell row must be a whole number of 1 to 9 ASCII digits,
and the two counts of the `TOTAL` row must be whole numbers of ASCII digits.
Each Address Count Listing File ends with a `TOTAL` row,
such as `TOTAL|1655459|2502||||`.
The build checks both sums against `TOTAL` and excludes it from cell rows.
Counts and tile builds reject region files with mismatched region, release,
or grid year metadata.

### Parquet

`census-grid verify parquet` compares every value with the sources.
It checks the region, release, grid year, and `geo` metadata
and compares row counts across the GeoParquet, GeoPackage, and count file.
It also checks the `GRID_ID` values that do not join, and lists up to ten on each side.

The verifier also reads the count file line by line in Python,
apart from the DuckDB parser,
and checks its malformed lines, row count, sums, and `TOTAL` row.

Only state lists and areas allow missing values.
Each polygon must be an axis-aligned 1 km square
at its row and column within 10⁻⁶ m.
Census centroids must match square centers within 10⁻⁵ degrees.
`uvx` runs [geoparquet-io](https://pypi.org/project/geoparquet-io/)'s `gpio check spec`.

Verifying all regions requires the counts file.
The verifier checks its release, grid year, region file list,
and every row against the regional files in order.

### Tiles

Give `census-grid verify tiles` the same `--keep-empty` and `--max-zoom`
options as `build tiles`.
It uses these and GeoParquet to check `census_grid` settings, header zoom range,
tile type, layer, and fields.
Archive bounds must match all expected cell and block corner extents
within 10⁻⁵ degrees, spanning all longitudes for antimeridian crossings.
Each decoded tile must have layer extent 4,096.

**Zoom levels 0 to 5.**
The union of tiles per level must match the expected `grid_id` set,
block sizes, and integer counts.
Adjacent copies must agree.
The verifier doesn't check tile assignment.

**Every zoom level.**
The verifier checks the union of 3 by 3 tiles around one place per region,
such as Portland, Oregon.
Each regional feature must match an expected block,
including size, alignment to its first row and column,
and integer counts equal to its cell sums.
It checks that every other feature has a well-formed ID
with the prefix of a region in the archive.
Every expected block with a cell centroid in those tiles must appear.

In each 3 by 3 sample, the center tile must contain every expected block
whose rectangle lies wholly inside it.
Only those blocks in the center tile get a position check.
Their bounding boxes must match the expected rectangle bounds
within 3 tile units out of 4,096.
The verifier doesn't compare polygon shapes.

Levels 6 to 10 are sampled, so verification can't establish
that every feature elsewhere is present and correct.

### Development

`mise run check` runs Ruff, ty, and the unit tests,
which need none of the Census Bureau's files.
Like the pipeline, they need DuckDB's `spatial` extension;
an empty DuckDB extension directory triggers its download on first use.
The query script also downloads `httpfs` on first use.

## Source and license

Source: U.S. Census Bureau, Statistical Grid, 2026 grid spatial files and
Address Count Listing Files, November 2026 release,
<https://www.census.gov/geographies/grids.html>.
The U.S. Census Bureau does not endorse these outputs or this pipeline.
The code is under the MIT license, in [`LICENSE`](LICENSE),
and the dataset files are released under
[CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).
