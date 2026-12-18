# Test fixtures

The fixtures hold real rows from the November 2026 release
of the U.S. Census Bureau Statistical Grid.

- `prusvi_cells.psv`: the 16 cells of rows 33 to 36 and columns 221 to 224
  of the PRUSVI GeoPackage, in San Juan, Puerto Rico,
  with the geometry as WKT.
- `PRUSVI_Grid_ACLF_sample.txt`: the count rows of 15 of those cells
  (`PV_0036_0224` is left out),
  and the first row of the full file, `PV_0018_0109`, which has no cell here.
  The `TOTAL` row holds the sums of these rows, not of the full file.
- `PRUSVI_Grid_ACLF_matched.txt`: the count rows of all 16 cells,
  which match the cells one to one,
  and a `TOTAL` row with their sums.
- `ak_antimeridian_cells.psv` and `AK_Grid_ACLF_antimeridian.txt`:
  two Alaska cells on either side of the antimeridian,
  in the same block of 512 by 512 cells.
  The `TOTAL` row holds the sums of these rows.
- `prusvi_crs.json` and `ak_crs.json`: the PROJJSON of the CRS
  of the PRUSVI and Alaska GeoPackages.
