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

> **Draft.** This card describes files that have not been published.

The [U.S. Census Bureau Statistical Grid](https://www.census.gov/geographies/grids.html)
divides the United States, Puerto Rico, and the Island Areas
into cells of 1 km by 1 km.
For each cell, the Census Bureau's Address Count Listing Files give
the number of addresses of housing units and of group quarters.
This dataset joins the counts to the cells' polygons,
as GeoParquet files and as a PMTiles archive of vector tiles.

**The U.S. Census Bureau does not endorse this dataset.**

## Source

U.S. Census Bureau, Statistical Grid:
the 2026 grid spatial files (GeoPackage), from
<https://www2.census.gov/geo/grids/2026/spatial/>,
and the Address Count Listing Files of the November 2026 release (`112026`), from
<https://www2.census.gov/geo/grids/2026/data/>.
The files were downloaded on 2026-12-18.

The Census Bureau releases address counts twice a year,
from the July and November benchmarks of its Master Address File.
Each release here is a directory named `YYYY-MM` and a split named `release_YYYY_MM`.

## License

The source data is a work of the U.S. Census Bureau, a United States government agency.
The converted files in this dataset are released under
[CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).

## Files

```
2026-11/
├── grid_2026-11_counts.parquet   all regions, without polygons (default config)
├── grid_2026-11_ak.parquet       Alaska
├── grid_2026-11_as.parquet       American Samoa
├── grid_2026-11_conus.parquet    contiguous United States
├── grid_2026-11_gucnmi.parquet   Guam and the Northern Mariana Islands
├── grid_2026-11_himoi.parquet    Hawaii and Midway Atoll
├── grid_2026-11_prusvi.parquet   Puerto Rico and the U.S. Virgin Islands
└── grid_2026-11.pmtiles          vector tiles of all regions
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

DuckDB can also query a file in place over HTTP and read only the row groups it needs.

## Schema

Each region file has one row per cell and follows GeoParquet 1.1.
The counts file has the same columns without `geometry` and `bbox`.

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

Each region has its own Albers equal-area conic projection;
the `geo` metadata of each file gives it as PROJJSON,
as GDAL converts it from the WKT in the Census Bureau's GeoPackage.
The files omit an identifier, such as an EPSG code, for each projected CRS;
the PROJJSON gives each definition in full instead.
The CONUS CRS, `NAD83 / Conus Albers`, is on the North American Datum 1983 (EPSG 6269);
pyproj 3.8.0, with PROJ 9.8.1, identifies it as EPSG:5070,
equal when axis order is ignored;
check this with your own PROJ version before you rely on it.
The other five are on an unnamed datum with the GRS 1980 ellipsoid.
Rows follow a Hilbert curve over the cells, in row groups of 32,768 rows.

The PMTiles archive has one layer, `grid`,
with the properties `grid_id`, `block_size`, `housing_unit_addresses`,
and `group_quarters_addresses`.
Zoom levels 9 and 10 show 1 km cells.
Each lower zoom level shows blocks of twice the edge length,
down to 512 by 512 cells at zoom level 0,
whose counts are the sums of their cells.
Cells and blocks without addresses are left out of the tiles.

A block's polygon is an approximate display shape:
the rectangle around the block's cells, with its four corners in longitude and latitude.
The polygons of one zoom level can overlap, most at the lowest zoom levels.
A block's `grid_id` is the ID of its nominal northwest position,
which may have no cell in the Census grid.
To sum counts from the tiles, count each `grid_id` once per zoom level.
The Parquet files give exact sums over whole cells,
but not over an area whose boundary cuts cells.

## Notes

- A cell can lie in more than one state, and its counts are not split by state.
  `CN_1373_3476`, for example, touches Kentucky and Ohio
  and has 14 housing-unit addresses.
  In the November 2026 release, 47,447 cells list more than one state.
  Where a state's cells all list that state alone, as in Alaska,
  their sums are the state's totals;
  where cells list more than one state, no exact state total is possible.
- The grid has interior gaps: two cells along the Rio Grande,
  which the Census Bureau describes as intended,
  and one in water off the coast of Maine.
- Some cells extend past the 12-nautical-mile limit, as the Census Bureau describes.

## How the dataset was made

The `census-grid` pipeline downloads the source files,
joins them with DuckDB, writes the GeoParquet files with pyarrow,
and builds the tiles with tippecanoe.
The build stops unless each region's cells and count rows match one to one
and the count file's `TOTAL` row equals the sums of its rows.
The checks compare the GeoParquet files with the sources:
row counts, the join, the sums, every value, missing values in the required columns,
and the squares' sizes and positions.
They compare the counts file with the region files, row by row.
For the tiles, they compare the IDs, block sizes, and integer counts
in the union of all tiles at zoom levels 0 to 5 with the GeoParquet files,
without checking which tile holds each feature;
at every zoom level, they check the features in the 3 by 3 tiles
around one place in each region,
and, in the center tile, the bounding boxes of the polygons
of the expected blocks whose rectangles lie wholly inside that tile.
They do not decode every tile at zoom levels 6 to 10.
