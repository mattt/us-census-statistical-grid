"""The pipeline steps behind each command."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import duckdb

from census_grid import parquet, tiles
from census_grid.counts import CountFileError
from census_grid.db import connect
from census_grid.regions import REGIONS, Region
from census_grid.release import Release
from census_grid.sources import (
    DownloadError,
    counts_source,
    ensure_downloaded,
    extracted_member,
    spatial_source,
)


class PipelineError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    release: Release
    grid_year: int
    cache_dir: Path
    output_dir: Path

    @property
    def work_dir(self) -> Path:
        """Intermediate files; each step removes its own when it ends."""
        return self.cache_dir / "work"

    @property
    def release_dir(self) -> Path:
        """The outputs of one release, such as `output/2026-11/`."""
        return self.output_dir / self.release.label

    def region_file(self, region: Region) -> Path:
        return self.release_dir / parquet.region_parquet_name(self.release, region)

    def counts_file(self) -> Path:
        return self.release_dir / parquet.counts_parquet_name(self.release)

    def tiles_file(self, regions: list[Region]) -> Path:
        return self.release_dir / tiles.tiles_name(self.release, regions)


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _sources(settings: Settings, region: Region) -> tuple[Path, Path]:
    try:
        gpkg_zip = ensure_downloaded(spatial_source(settings.cache_dir, region, settings.grid_year))
        counts = ensure_downloaded(counts_source(settings.cache_dir, region, settings.release))
    except DownloadError as error:
        raise PipelineError(str(error)) from error
    return gpkg_zip, counts


def download(settings: Settings, regions: list[Region]) -> None:
    for region in regions:
        for path in _sources(settings, region):
            print(f"{path}\t{path.stat().st_size}")


def build_parquet(settings: Settings, regions: list[Region]) -> None:
    con = connect(settings.work_dir / "duckdb")
    for region in regions:
        gpkg_zip, counts = _sources(settings, region)
        output = settings.region_file(region)
        try:
            with extracted_member(gpkg_zip, ".gpkg", settings.work_dir) as gpkg:
                result = parquet.build_region(
                    con,
                    region,
                    settings.release,
                    gpkg,
                    counts,
                    output,
                    sources={
                        "cells": spatial_source(settings.cache_dir, region, settings.grid_year).url,
                        "counts": counts_source(settings.cache_dir, region, settings.release).url,
                    },
                )
        except (CountFileError, ValueError, duckdb.Error, OSError) as error:
            raise PipelineError(f"{region.alias}: {error}") from error
        _log(
            f"{region.alias}: wrote {result.rows:,} rows in {result.seconds:.1f} s "
            f"(GeoPackage {result.gpkg_rows:,} rows, count file {result.counts.rows:,} rows)"
        )
        print(f"{output}\t{output.stat().st_size}\t{result.rows}")

    region_files = [settings.region_file(r) for r in REGIONS]
    missing = [p.name for p in region_files if not p.exists()]
    if missing:
        _log(f"skipping the counts file; missing {', '.join(missing)}")
        return
    output = settings.counts_file()
    rows = parquet.build_counts_file(con, region_files, output)
    print(f"{output}\t{output.stat().st_size}\t{rows}")


def _region_files(settings: Settings, regions: list[Region]) -> list[tiles.RegionFile]:
    files = []
    for region in regions:
        path = settings.region_file(region)
        if not path.exists():
            raise PipelineError(f"{path} does not exist; run `census-grid build parquet` first")
        files.append(tiles.read_region_file(region, path))
    return files


def build_tiles(
    settings: Settings, regions: list[Region], *, keep_empty: bool, max_zoom: int | None
) -> None:
    sources = _region_files(settings, regions)
    output = settings.tiles_file(regions)
    try:
        result = tiles.build_tiles(
            connect(settings.work_dir / "duckdb"),
            sources,
            settings.release,
            output,
            settings.work_dir,
            keep_empty=keep_empty,
            max_zoom=tiles.MAX_ZOOM if max_zoom is None else max_zoom,
        )
    except (
        FileNotFoundError,
        ValueError,
        duckdb.Error,
        subprocess.CalledProcessError,
    ) as error:
        raise PipelineError(str(error)) from error
    print(f"{result.path}\t{result.path.stat().st_size}\t{result.features}")


def verify_parquet(settings: Settings, regions: list[Region], *, validator: bool) -> bool:
    from census_grid import verify

    ok = True
    for region in regions:
        path = settings.region_file(region)
        if not path.exists():
            raise PipelineError(f"{path} does not exist; run `census-grid build parquet` first")
        gpkg_zip, counts = _sources(settings, region)
        with extracted_member(gpkg_zip, ".gpkg", settings.work_dir) as gpkg:
            report = verify.verify_region(
                connect(settings.work_dir / "duckdb"),
                region,
                path,
                gpkg,
                counts,
                validator=validator,
            )
        report.print()
        ok = ok and report.ok
    counts_file = settings.counts_file()
    if counts_file.exists():
        report = verify.verify_counts_file(
            connect(settings.work_dir / "duckdb"),
            counts_file,
            [settings.region_file(r) for r in REGIONS],
        )
        report.print()
        ok = ok and report.ok
    return ok


def verify_tiles(settings: Settings, regions: list[Region]) -> bool:
    from census_grid import verify

    sources = _region_files(settings, regions)
    path = settings.tiles_file(regions)
    if not path.exists():
        raise PipelineError(f"{path} does not exist; run `census-grid build tiles` first")
    report = verify.verify_tiles(connect(settings.work_dir / "duckdb"), path, sources)
    report.print()
    return report.ok
