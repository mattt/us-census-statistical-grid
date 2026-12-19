# /// script
# requires-python = ">=3.14"
# dependencies = ["duckdb>=2.0.1"]
# ///
"""Query a GeoParquet file over HTTP and report the bytes that the query reads.

The script serves a directory on a local port with HTTP range requests,
runs one DuckDB query for the cells in a bounding box
against a file in that directory, and prints the result,
the requests and bytes that the server sent, and the time.
It counts range GET requests, other GET requests, and HEAD requests apart.

    uv run scripts/query_over_http.py output/2026-11 grid_2026-11_conus.parquet
"""

from __future__ import annotations

import argparse
import http.server
import os
import re
import sys
import threading
import time
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import duckdb

PORTLAND = (-122.80, 45.43, -122.50, 45.62)


def format_size(size: int) -> str:
    """Format a size as `census_grid.units.format_size` does.

    The script runs without the package, so it repeats the function,
    and a test compares the two.
    """
    if size < 1000:
        return f"{size} B"
    value = Decimal(size)
    for unit in ("kB", "MB", "GB", "TB"):
        value /= 1000
        digits = 0 if value >= Decimal("99.95") else 1 if value >= Decimal("9.995") else 2
        rounded = value.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
        if rounded < 1000 or unit == "TB":
            return f"{rounded} {unit}"
    raise AssertionError("unreachable")


class Stats:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.range_gets = 0
        self.full_gets = 0
        self.heads = 0
        self.bytes = 0


def make_handler(root: Path, stats: Stats) -> type[http.server.BaseHTTPRequestHandler]:
    class RangeHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def _resolve(self) -> Path | None:
            name = self.path.lstrip("/").split("?")[0]
            path = (root / name).resolve()
            if root not in path.parents or not path.is_file():
                self.send_error(404)
                return None
            return path

        def do_HEAD(self) -> None:
            if path := self._resolve():
                with stats.lock:
                    stats.heads += 1
                self.send_response(200)
                self.send_header("Content-Length", str(path.stat().st_size))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()

        def do_GET(self) -> None:
            path = self._resolve()
            if path is None:
                return
            size = path.stat().st_size
            start, end = 0, size - 1
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if match:
                if match.group(1):
                    start = int(match.group(1))
                    end = int(match.group(2)) if match.group(2) else size - 1
                else:
                    start = size - int(match.group(2))
                end = min(end, size - 1)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            length = end - start + 1
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            with path.open("rb") as f:
                f.seek(start)
                self.wfile.write(f.read(length))
            with stats.lock:
                if match:
                    stats.range_gets += 1
                else:
                    stats.full_gets += 1
                stats.bytes += length

    return RangeHandler


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", type=Path, help="directory to serve")
    parser.add_argument("file", help="GeoParquet file in the directory")
    parser.add_argument(
        "--bbox",
        type=float,
        nargs=4,
        default=PORTLAND,
        metavar=("WEST", "SOUTH", "EAST", "NORTH"),
        help="bounding box in degrees (default: Portland, Oregon)",
    )
    parser.add_argument(
        "--all-columns",
        action="store_true",
        help="fetch every column of the matching rows, polygons included, "
        "instead of summing the counts",
    )
    parser.add_argument("--port", type=int, default=0, help="port (default: any free port)")
    args = parser.parse_args()

    root = args.directory.resolve()
    stats = Stats()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(root, stats))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/{args.file}"

    con = duckdb.connect()
    con.install_extension("httpfs")
    con.load_extension("httpfs")
    con.execute("SET enable_http_metadata_cache = false")
    west, south, east, north = args.bbox
    where = f"""
        WHERE centroid_lon BETWEEN {west} AND {east}
          AND centroid_lat BETWEEN {south} AND {north}
    """
    start = time.monotonic()
    if args.all_columns:
        rows = con.execute(f"SELECT * FROM read_parquet('{url}') {where}").fetchall()
        columns = [d[0] for d in con.description or []]
        h = columns.index("housing_unit_addresses")
        g = columns.index("group_quarters_addresses")
        cells = len(rows)
        housing = sum(row[h] or 0 for row in rows)
        group_quarters = sum(row[g] or 0 for row in rows)
    else:
        cells, housing, group_quarters = con.execute(
            "SELECT count(*), coalesce(sum(housing_unit_addresses), 0), "
            "coalesce(sum(group_quarters_addresses), 0) "
            f"FROM read_parquet('{url}') {where}"
        ).fetchall()[0]
    seconds = time.monotonic() - start
    server.shutdown()

    size = (root / args.file).stat().st_size
    kind = "every column of" if args.all_columns else "sums over"
    print(f"query: {kind} the cells with centroids in {args.bbox}")
    print(
        f"result: {cells:,} cells, {housing:,} housing-unit addresses, "
        f"{group_quarters:,} group-quarters addresses"
    )
    print(
        f"read: {format_size(stats.bytes)} ({stats.bytes / size:.2%} of {format_size(size)}) "
        f"in {stats.range_gets} range GET requests and {stats.full_gets} other GET requests; "
        f"{stats.heads} HEAD requests"
    )
    print(f"time: {seconds:.2f} s")
    print(f"duckdb {duckdb.__version__}, {os.cpu_count()} CPUs", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
