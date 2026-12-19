"""Write the grid regions' projections and sample cells for the example site.

Reads the published GeoParquet files over HTTP, or from a release directory:

    uv run python examples/cloudflare/scripts/regions.py [BASE]

BASE defaults to the November 2026 release on Hugging Face.
The script writes two files next to it, in ../src/lib:

- regions.json: for each region, its name and prefix from census_grid.regions,
  the parameters of its Albers projection from the file's `geo` metadata,
  and the bounds of its cell centers in longitude and latitude.
- grid-cells.json: sample cells, with the longitude and latitude of each cell's
  center and of the two ends of its west edge, transformed by PROJ in DuckDB.
  The tests compare the page's grid angle with these corners.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb

from census_grid.regions import REGIONS

BASE = "https://huggingface.co/datasets/mattt/us-census-statistical-grid/resolve/main/2026-11"
OUT = Path(__file__).resolve().parent.parent / "src" / "lib"

# Boxes of cell centers (west, south, east, north) from which to take sample
# cells, far from and near each region's central meridian.
SAMPLES = {
    "AK": [(172.5, 52.0, 174.0, 53.5), (-131.8, 55.2, -131.4, 55.5), (-150.2, 61.1, -149.7, 61.3)],
    "AS": [(-171.2, -14.4, -168.0, -14.1)],
    "CONUS": [
        (-122.80, 45.43, -122.50, 45.62),  # Portland, Oregon
        (-71.20, 42.25, -70.95, 42.45),  # Boston, Massachusetts
        (-96.05, 41.20, -95.95, 41.30),  # near 96 degrees west
        (-67.10, 44.80, -66.95, 44.95),  # eastern Maine
    ],
    "GUCNMI": [(144.6, 13.3, 145.0, 13.7), (145.6, 15.0, 145.9, 15.3)],
    "HIMOI": [(-178.5, 28.3, -178.3, 28.5), (-155.2, 19.6, -154.9, 19.8)],
    "PRUSVI": [(-67.3, 18.0, -67.0, 18.5), (-64.9, 17.6, -64.5, 17.8)],
}

# Cells taken by ID: the Portland cell in the example's screenshots.
SAMPLE_IDS = {"CONUS": ["CN_0383_0324"]}


def main(base: str) -> None:
    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial;")
    regions = []
    cells = []
    for region in REGIONS:
        path = f"{base}/grid_2026-11_{region.slug}.parquet"
        geo = json.loads(
            con.execute(
                "SELECT decode(value) FROM parquet_kv_metadata(?) WHERE decode(key) = 'geo'",
                [path],
            ).fetchone()[0]
        )
        crs = geo["columns"]["geometry"]["crs"]
        conversion = crs["conversion"]
        assert conversion["method"]["name"] == "Albers Equal Area", conversion["method"]
        params = {p["name"]: p["value"] for p in conversion["parameters"]}
        datum = crs["base_crs"].get("datum") or crs["base_crs"]["datum_ensemble"]
        ellipsoid = datum["ellipsoid"]

        # Bounds of cell centers, split at the antimeridian.
        bounds = [
            list(row)
            for row in con.execute(
                """SELECT min(centroid_lon), min(centroid_lat),
                    max(centroid_lon), max(centroid_lat)
                FROM read_parquet(?) GROUP BY centroid_lon > 0 ORDER BY 1""",
                [path],
            ).fetchall()
        ]
        regions.append(
            {
                "prefix": region.prefix,
                "name": region.name,
                "semiMajorAxis": ellipsoid["semi_major_axis"],
                "inverseFlattening": ellipsoid["inverse_flattening"],
                "latitudeOfOrigin": params["Latitude of false origin"],
                "centralMeridian": params["Longitude of false origin"],
                "standardParallels": [
                    params["Latitude of 1st standard parallel"],
                    params["Latitude of 2nd standard parallel"],
                ],
                "bounds": bounds,
            }
        )

        projjson = json.dumps(crs)
        samples = [(box, None) for box in SAMPLES[region.alias]]
        samples += [((0, 0, 0, 0), id) for id in SAMPLE_IDS.get(region.alias, [])]
        for (west, south, east, north), id in samples:
            row = con.execute(
                """WITH cell AS (
                    SELECT grid_id, centroid_lon, centroid_lat,
                        ST_Transform(ST_Point(bbox.xmin, bbox.ymin), $crs, 'EPSG:4326',
                            always_xy := true) AS southwest,
                        ST_Transform(ST_Point(bbox.xmin, bbox.ymax), $crs, 'EPSG:4326',
                            always_xy := true) AS northwest
                    FROM read_parquet($path)
                    WHERE (centroid_lon BETWEEN $west AND $east
                        AND centroid_lat BETWEEN $south AND $north) OR grid_id = $id
                    ORDER BY grid_id LIMIT 1
                )
                SELECT grid_id, centroid_lon, centroid_lat, ST_X(southwest), ST_Y(southwest),
                    ST_X(northwest), ST_Y(northwest)
                FROM cell""",
                {
                    "crs": projjson,
                    "path": path,
                    "west": west,
                    "south": south,
                    "east": east,
                    "north": north,
                    "id": id,
                },
            ).fetchone()
            assert row is not None, (region.alias, west, south)
            grid_id, lon, lat, sw_lon, sw_lat, nw_lon, nw_lat = row
            cells.append(
                {
                    "gridId": grid_id,
                    "center": [lon, lat],
                    "westEdge": [[sw_lon, sw_lat], [nw_lon, nw_lat]],
                }
            )
        print(region.alias, "done", file=sys.stderr)

    (OUT / "regions.json").write_text(json.dumps(regions, indent=2) + "\n")
    (OUT / "grid-cells.json").write_text(json.dumps(cells, indent=2) + "\n")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else BASE)
