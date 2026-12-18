# /// script
# requires-python = ">=3.14"
# dependencies = ["duckdb>=2.0.1", "matplotlib>=3.11"]
# ///
"""Render the cells of a GeoParquet file in a bounding box as a PNG,
colored by housing-unit addresses.

The cells are drawn in the region's own projection, as 1 km squares.

    uv run scripts/render_area.py output/2026-11/grid_2026-11_conus.parquet portland.png
"""

from __future__ import annotations

import argparse
from pathlib import Path

import duckdb
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import PolyCollection
from matplotlib.colors import LogNorm

PORTLAND = (-123.0, 45.33, -122.35, 45.72)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("parquet", type=Path, help="a region's GeoParquet file")
    parser.add_argument("output", type=Path, help="the PNG file to write")
    parser.add_argument(
        "--bbox",
        type=float,
        nargs=4,
        default=PORTLAND,
        metavar=("WEST", "SOUTH", "EAST", "NORTH"),
        help="bounding box of cell centroids, in degrees (default: Portland, Oregon)",
    )
    parser.add_argument("--title", default="Portland, Oregon")
    args = parser.parse_args()

    west, south, east, north = args.bbox
    path = str(args.parquet).replace("'", "''")
    con = duckdb.connect()
    rows = con.execute(
        f"""
        SELECT bbox.xmin, bbox.ymin, bbox.xmax, bbox.ymax, housing_unit_addresses
        FROM read_parquet('{path}')
        WHERE centroid_lon BETWEEN {west} AND {east} AND centroid_lat BETWEEN {south} AND {north}
        """
    ).fetchall()
    if not rows:
        parser.error("no cells in the bounding box")

    def square(r: tuple) -> list[tuple[float, float]]:
        return [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]

    empty = [square(r) for r in rows if not r[4]]
    full = [r for r in rows if r[4]]
    values = [r[4] for r in full]

    fig, ax = plt.subplots(figsize=(9, 7.5), dpi=150)
    ax.add_collection(PolyCollection(empty, facecolors="#e6e6e6", edgecolors="none"))
    # Without any housing-unit addresses there is no scale to draw, only gray cells.
    if full:
        cells = PolyCollection(
            [square(r) for r in full],
            array=values,
            cmap="viridis",
            norm=LogNorm(vmin=1, vmax=max(values)),
            edgecolors="none",
        )
        ax.add_collection(cells)
        bar = fig.colorbar(cells, ax=ax, shrink=0.7)
        bar.set_label("Housing-unit addresses per 1 km cell (log scale)")
    ax.autoscale_view()
    ax.set_aspect("equal")
    ax.set_axis_off()
    ax.set_title(
        f"{args.title}: {len(rows):,} cells, {sum(values):,} housing-unit addresses",
        loc="left",
    )
    fig.text(
        0.01,
        0.01,
        "Source: U.S. Census Bureau Statistical Grid, Address Count Listing Files. "
        "Gray: no housing-unit addresses.",
        fontsize=7,
        color="#555555",
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(args.output, bbox_inches="tight")
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
