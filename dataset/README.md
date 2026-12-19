---
pretty_name: U.S. Census Bureau Statistical Grid, address counts
license: cc0-1.0
language:
  - en
tags:
  - geospatial
  - geoparquet
  - pmtiles
  - census
  - united-states
size_categories:
  - 1M<n<10M
configs:
  - config_name: counts
    default: true
    data_files:
      - split: release_2026_11
        path: 2026-11/grid_2026-11_counts.parquet
  - config_name: ak
    data_files:
      - split: release_2026_11
        path: 2026-11/grid_2026-11_ak.parquet
  - config_name: as
    data_files:
      - split: release_2026_11
        path: 2026-11/grid_2026-11_as.parquet
  - config_name: conus
    data_files:
      - split: release_2026_11
        path: 2026-11/grid_2026-11_conus.parquet
  - config_name: gucnmi
    data_files:
      - split: release_2026_11
        path: 2026-11/grid_2026-11_gucnmi.parquet
  - config_name: himoi
    data_files:
      - split: release_2026_11
        path: 2026-11/grid_2026-11_himoi.parquet
  - config_name: prusvi
    data_files:
      - split: release_2026_11
        path: 2026-11/grid_2026-11_prusvi.parquet
---

# U.S. Census Bureau Statistical Grid: address counts

This dataset joins housing-unit and group-quarters address counts
to the 1 km by 1 km cells of the
[U.S. Census Bureau Statistical Grid](https://www.census.gov/geographies/grids.html)
across the United States, Puerto Rico, and the Island Areas.

**The U.S. Census Bureau does not endorse this dataset.**

## Files

Each release has a `YYYY-MM` directory and a `release_YYYY_MM` split.

```
2026-11/
├── grid_2026-11_counts.parquet   all regions, without polygons (default config)
├── grid_2026-11_ak.parquet       Alaska
├── grid_2026-11_as.parquet       American Samoa
├── grid_2026-11_conus.parquet    contiguous United States
├── grid_2026-11_gucnmi.parquet   Guam and the Northern Mariana Islands
├── grid_2026-11_himoi.parquet    Hawaii and Midway Atoll
├── grid_2026-11_prusvi.parquet   Puerto Rico and the U.S. Virgin Islands
├── grid_2026-11.pmtiles          vector tiles of all regions
└── SHA256SUMS                    SHA-256 checksums of the files above
```

| Config | Region | Cells | Housing-unit addresses | Group-quarters addresses |
| --- | --- | ---: | ---: | ---: |
| `counts` | all | 9,899,369 | 152,336,876 | 253,956 |
| `ak` | Alaska | 1,735,630 | 338,232 | 2,537 |
| `as` | American Samoa | 1,700 | 11,675 | 45 |
| `conus` | contiguous United States | 8,108,548 | 149,679,360 | 246,731 |
| `gucnmi` | Guam and the Northern Mariana Islands | 7,291 | 69,738 | 279 |
| `himoi` | Hawaii and Midway Atoll | 29,869 | 582,412 | 1,862 |
| `prusvi` | Puerto Rico and the U.S. Virgin Islands | 16,331 | 1,655,459 | 2,502 |

```python
from datasets import load_dataset

counts = load_dataset("mattt/us-census-statistical-grid", "counts", split="release_2026_11")
```

DuckDB can read just the required row groups over HTTP.

`sha256sum --check` and `shasum -a 256 --check` read `SHA256SUMS`.
The seven Parquet files are the same bytes on every build
from the same sources, code, and locked dependency versions,
so their checksums let you confirm a [rebuild](https://github.com/mattt/us-census-statistical-grid#checksums).
The tile archive's bytes differ between builds,
so its checksum identifies only this published build.

## Schema

Regional GeoParquet 1.1 files have one row per cell.
The counts file omits only `geometry` and `bbox`.

| Column | Type | Census name | Description |
| --- | --- | --- | --- |
| `grid_id` | string | `GRID_ID` | `PP_RRRR_CCCC`: region prefix, row, and column |
| `region` | string | | `AK`, `AS`, `CONUS`, `GUCNMI`, `HIMOI`, or `PRUSVI` |
| `grid_row` | int32 | | row, from 1 at the north edge of the region's grid |
| `grid_col` | int32 | | column, from 1 at the west edge |
| `housing_unit_addresses` | int32 | `TOTAL_HOUSING` | addresses of housing units and transitory units |
| `group_quarters_addresses` | int32 | `TOTAL_GROUP_QUARTERS` | addresses of group quarters |
| `state_usps` | list of string | `STATEUSPS_LIST` | states with area in the cell, such as `["KY", "OH"]` |
| `state_fips` | list of string | `STATEFP_LIST` | their FIPS codes, such as `["21", "39"]` |
| `land_area_m2` | int32 | `AREALAND` | land area, square meters |
| `water_area_m2` | int32 | `AREAWATER` | water area, square meters |
| `centroid_lon` | double | `CENTLON` | longitude of the cell's centroid, degrees |
| `centroid_lat` | double | `CENTLAT` | latitude of the cell's centroid, degrees |
| `geometry` | binary (WKB) | | the cell's square, in the region's Albers projection, in meters |
| `bbox` | struct | | `xmin`, `ymin`, `xmax`, `ymax` of `geometry` |

Rows follow a Hilbert curve in groups of 32,768.
Each region's `geo` metadata includes its full Albers equal-area conic projection
in PROJJSON (converted from GeoPackage WKT by GDAL)
but omits the projected CRS identifier.

CONUS uses `NAD83 / Conus Albers` on North American Datum 1983 (EPSG 6269).
pyproj 3.8.0 with PROJ 9.8.1 identifies it as EPSG:5070
and finds the two equal when ignoring axis order.
Check with your PROJ version before relying on this.
The other five regions use an unnamed datum on the GRS 1980 ellipsoid.

## Vector tiles

The only PMTiles layer, `grid`, has properties `grid_id`, `block_size`,
`housing_unit_addresses`, and `group_quarters_addresses`.
Tiles omit cells and blocks without addresses.

Zoom levels 9 and 10 show 1 km cells.
Each lower level doubles the block's edge, reaching 512 by 512 cells at level 0.
Blocks sum the counts of their cells.

Count each `grid_id` once per zoom level.
A block's `grid_id` names its nominal northwest position, which may have no cell.

For display, a rectangle surrounds each block's cells,
with four corners in longitude and latitude.
These approximate polygons can overlap within a zoom level,
especially at low levels.

## Coverage

Parquet gives exact totals only for whole cells.
In the November 2026 release, 47,447 cells list more than one state.
For example, `CN_1373_3476` touches Kentucky and Ohio,
and its 14 housing-unit addresses aren't split by state.
Where a state's cells all list that state alone, as in Alaska,
their sums are the state's totals;
where cells list more than one state, you can't get exact state totals.

The Census Bureau notes two intentional gaps along the Rio Grande
and cells extending past the 12-nautical-mile limit.
Another gap lies offshore from Maine.

## Source

U.S. Census Bureau, Statistical Grid:
the 2026 grid spatial files (GeoPackage), from
<https://www2.census.gov/geo/grids/2026/spatial/>,
and the Address Count Listing Files of the November 2026 release (`112026`), from
<https://www2.census.gov/geo/grids/2026/data/>.
The files were downloaded on 2026-12-18.

The Census Bureau releases counts twice yearly
from July and November Master Address File benchmarks.

## License

The source data is a work of the U.S. Census Bureau, a United States government agency.
The converted files in this dataset are released under
[CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).

## Build and verification

[`census-grid`](https://github.com/mattt/us-census-statistical-grid) downloads the sources, joins them with DuckDB,
writes GeoParquet with pyarrow, and builds tiles with tippecanoe.
The build requires a one-to-one match between cells and count rows
and sums matching `TOTAL` in each region.

[Checks](https://github.com/mattt/us-census-statistical-grid#checks) compare GeoParquet with the sources for row counts, joins, sums,
every value, missing required values, and square sizes and positions.
They compare the counts file with regional files row by row.

For zoom levels 0 to 5, checks compare IDs, block sizes, and integer counts
in the union of all tiles against GeoParquet, without checking tile assignment.
At every zoom level, they check the features in the 3 by 3 tiles
around one place in each region,
and, in the center tile, the bounding boxes of the polygons
of the expected blocks whose rectangles lie wholly inside that tile.
They do not decode every tile at zoom levels 6 to 10.
