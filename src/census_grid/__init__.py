"""Convert the U.S. Census Bureau Statistical Grid to GeoParquet and PMTiles."""

__version__ = "0.1.0"


def main() -> None:
    from census_grid.cli import main as cli_main

    raise SystemExit(cli_main())
