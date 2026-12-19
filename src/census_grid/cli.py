"""The `census-grid` command-line interface."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from census_grid import __version__
from census_grid.grid import CELL_ZOOM, MAX_ZOOM
from census_grid.regions import REGIONS, Region, region_for_alias
from census_grid.release import DEFAULT_RELEASE, Release, parse_release
from census_grid.sources import CACHE_DIR_ENV, default_cache_dir

OUTPUT_DIR_ENV = "CENSUS_GRID_OUTPUT_DIR"
DEFAULT_OUTPUT_DIR = "output"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_CHECK_FAILED = 3
EXIT_INTERRUPTED = 130

REGION_HELP = "regions to process, by alias (default: all): " + ", ".join(r.alias for r in REGIONS)


def _release(value: str) -> Release:
    try:
        return parse_release(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _region(value: str) -> Region:
    try:
        return region_for_alias(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _common(parser: argparse.ArgumentParser, *, regions: bool = True, sources: bool = True) -> None:
    parser.add_argument(
        "--release",
        type=_release,
        default=parse_release(DEFAULT_RELEASE),
        help=f"address count release, as YYYY-MM (default: {DEFAULT_RELEASE})",
    )
    if sources:
        _source_options(parser)
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        help=f"directory for the outputs (default: ${OUTPUT_DIR_ENV}, or ./{DEFAULT_OUTPUT_DIR})",
    )
    if regions:
        parser.add_argument("regions", nargs="*", type=_region, metavar="REGION", help=REGION_HELP)


def _source_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--grid-year",
        type=int,
        help="year of the grid's spatial files (default: the release's year)",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        help=f"directory for downloads and intermediate files (default: ${CACHE_DIR_ENV}, "
        f"or {default_cache_dir()})",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="census-grid",
        description="Convert the U.S. Census Bureau Statistical Grid to GeoParquet and PMTiles.",
        epilog="Examples:\n"
        "  census-grid download PRUSVI\n"
        "  census-grid build parquet PRUSVI\n"
        "  census-grid build tiles\n"
        "  census-grid verify parquet --release 2026-11\n"
        "  census-grid verify checksums",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    download = commands.add_parser("download", help="download the source files into the cache")
    _common(download)

    build = commands.add_parser("build", help="build outputs")
    build_commands = build.add_subparsers(dest="target", metavar="TARGET", required=True)
    build_parquet = build_commands.add_parser(
        "parquet",
        help="build a GeoParquet file per region, and the counts file when all regions exist",
    )
    _common(build_parquet)
    build_tiles = build_commands.add_parser(
        "tiles", help="build one PMTiles archive from the regions' GeoParquet files"
    )
    _common(build_tiles)
    _tile_options(build_tiles)

    verify = commands.add_parser("verify", help="check built outputs against the sources")
    verify_commands = verify.add_subparsers(dest="target", metavar="TARGET", required=True)
    verify_parquet = verify_commands.add_parser(
        "parquet", help="check each region's GeoParquet file against its source files"
    )
    _common(verify_parquet)
    verify_parquet.add_argument(
        "--skip-validator",
        action="store_true",
        help="skip the external GeoParquet validator (gpio check spec)",
    )
    verify_tiles = verify_commands.add_parser(
        "tiles", help="check the PMTiles archive against the GeoParquet files"
    )
    _common(verify_tiles)
    _tile_options(verify_tiles, note="as given to `build tiles`")
    verify_checksums = verify_commands.add_parser(
        "checksums",
        help="check the release's output files against its SHA256SUMS file",
    )
    _common(verify_checksums, regions=False, sources=False)
    return parser


def _tile_options(parser: argparse.ArgumentParser, note: str = "") -> None:
    suffix = f", {note}" if note else ""
    parser.add_argument(
        "--keep-empty",
        action="store_true",
        help=f"keep cells and blocks that have no addresses of either kind{suffix}",
    )
    parser.add_argument(
        "--max-zoom",
        type=int,
        default=MAX_ZOOM,
        help=f"maximum zoom level, from {CELL_ZOOM} (default: {MAX_ZOOM}){suffix}",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "max_zoom", MAX_ZOOM) < CELL_ZOOM:
        parser.error(f"--max-zoom must be at least {CELL_ZOOM}, the first zoom level of cells")

    from census_grid import pipeline

    regions: list[Region] = getattr(args, "regions", None) or list(REGIONS)
    # Keep the canonical region order and drop repeats.
    regions = [r for r in REGIONS if r in regions]
    settings = pipeline.Settings(
        release=args.release,
        grid_year=getattr(args, "grid_year", None) or args.release.year,
        cache_dir=(getattr(args, "cache_dir", None) or default_cache_dir()).expanduser(),
        output_dir=(
            args.output_dir or Path(os.environ.get(OUTPUT_DIR_ENV) or DEFAULT_OUTPUT_DIR)
        ).expanduser(),
    )
    try:
        match (args.command, getattr(args, "target", None)):
            case ("download", _):
                pipeline.download(settings, regions)
                return EXIT_OK
            case ("build", "parquet"):
                pipeline.build_parquet(settings, regions)
                return EXIT_OK
            case ("build", "tiles"):
                pipeline.build_tiles(
                    settings,
                    regions,
                    keep_empty=args.keep_empty,
                    max_zoom=args.max_zoom,
                )
                return EXIT_OK
            case ("verify", "parquet"):
                ok = pipeline.verify_parquet(settings, regions, validator=not args.skip_validator)
                return EXIT_OK if ok else EXIT_CHECK_FAILED
            case ("verify", "checksums"):
                ok = pipeline.verify_checksums(settings)
                return EXIT_OK if ok else EXIT_CHECK_FAILED
            case ("verify", "tiles"):
                ok = pipeline.verify_tiles(
                    settings, regions, keep_empty=args.keep_empty, max_zoom=args.max_zoom
                )
                return EXIT_OK if ok else EXIT_CHECK_FAILED
            case _:
                parser.error("unknown command")
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    except pipeline.PipelineError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_USAGE
