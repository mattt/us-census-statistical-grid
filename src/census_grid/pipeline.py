"""The pipeline steps behind each command."""

from __future__ import annotations

import contextlib
import fcntl
import os
import subprocess
import sys
import zipfile
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

import duckdb

from census_grid import checksums, parquet, tiles, verify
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


@contextlib.contextmanager
def _errors(context: str = "") -> Generator[None]:
    """Turn the expected failures of a step into a `PipelineError` with a short message."""
    prefix = f"{context}: " if context else ""
    try:
        yield
    except PipelineError:
        raise
    except zipfile.BadZipFile as error:
        raise PipelineError(f"{prefix}not a valid ZIP archive: {error}") from error
    except subprocess.CalledProcessError as error:
        command = error.cmd[0] if isinstance(error.cmd, list) else error.cmd
        raise PipelineError(f"{prefix}{command} exited with status {error.returncode}") from error
    except (DownloadError, ValueError, duckdb.Error, OSError) as error:
        raise PipelineError(f"{prefix}{error}") from error


@contextlib.contextmanager
def _release_locked(release_dir: Path) -> Generator[None]:
    """Hold an exclusive lock on the release directory.

    The lock is `flock` on the directory itself, so it leaves no file behind,
    and the system releases it when the process ends, also after a crash.
    A second build of the same release waits until the first one ends.
    """
    with _errors(str(release_dir)):
        release_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(release_dir, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            _log(f"waiting for another build in {release_dir} to finish")
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextlib.contextmanager
def _sums_rewritten(settings: Settings) -> Generator[None]:
    """Remove `SHA256SUMS` before a build step, and write it again when the step ends.

    The new file lists every output file in the release directory,
    also those of earlier steps.
    A step that fails can leave some output files new and others old,
    so it leaves no `SHA256SUMS` rather than one that may be wrong.
    The step holds the release directory's lock from the removal to the new file,
    so that two builds cannot write their outputs and lists in turns.
    """
    with _release_locked(settings.release_dir):
        with _errors(checksums.SUMS_NAME):
            checksums.remove_sums(settings.release_dir)
        yield
        with _errors(checksums.SUMS_NAME):
            path = checksums.write_sums(settings.release_dir, settings.release)
        if path is not None:
            _log(f"wrote {path}")


def _sources(settings: Settings, region: Region) -> tuple[Path, Path]:
    with _errors(region.alias):
        gpkg_zip = ensure_downloaded(spatial_source(settings.cache_dir, region, settings.grid_year))
        counts = ensure_downloaded(counts_source(settings.cache_dir, region, settings.release))
    return gpkg_zip, counts


def download(settings: Settings, regions: list[Region]) -> None:
    for region in regions:
        for path in _sources(settings, region):
            print(f"{path}\t{path.stat().st_size}")


def build_parquet(settings: Settings, regions: list[Region]) -> None:
    with _sums_rewritten(settings):
        _build_parquet(settings, regions)


def _build_parquet(settings: Settings, regions: list[Region]) -> None:
    con = connect(settings.work_dir / "duckdb")
    for region in regions:
        gpkg_zip, counts = _sources(settings, region)
        output = settings.region_file(region)
        with (
            _errors(region.alias),
            extracted_member(gpkg_zip, ".gpkg", settings.work_dir) as gpkg,
        ):
            result = parquet.build_region(
                con,
                region,
                settings.release,
                settings.grid_year,
                gpkg,
                counts,
                output,
                sources={
                    "cells": spatial_source(settings.cache_dir, region, settings.grid_year).url,
                    "counts": counts_source(settings.cache_dir, region, settings.release).url,
                },
            )
        _log(
            f"{region.alias}: wrote {result.rows:,} rows in {result.seconds:.1f} s "
            f"(GeoPackage {result.gpkg_rows:,} rows, count file {result.counts.rows:,} rows)"
        )
        print(f"{output}\t{output.stat().st_size}\t{result.rows}")

    region_files = {r: settings.region_file(r) for r in REGIONS}
    missing = [p.name for p in region_files.values() if not p.exists()]
    if missing:
        _log(f"skipping the counts file; missing {', '.join(missing)}")
        return
    output = settings.counts_file()
    with _errors(output.name):
        rows = parquet.build_counts_file(
            con, region_files, settings.release, settings.grid_year, output
        )
    print(f"{output}\t{output.stat().st_size}\t{rows}")


def _region_files(settings: Settings, regions: list[Region]) -> list[tiles.RegionFile]:
    files = []
    for region in regions:
        path = settings.region_file(region)
        if not path.exists():
            raise PipelineError(f"{path} does not exist; run `census-grid build parquet` first")
        with _errors(path.name):
            files.append(tiles.read_region_file(region, path, settings.release, settings.grid_year))
    return files


def build_tiles(
    settings: Settings, regions: list[Region], *, keep_empty: bool, max_zoom: int
) -> None:
    sources = _region_files(settings, regions)
    output = settings.tiles_file(regions)
    with _sums_rewritten(settings), _errors(output.name):
        result = tiles.build_tiles(
            connect(settings.work_dir / "duckdb"),
            sources,
            settings.release,
            settings.grid_year,
            output,
            settings.work_dir,
            keep_empty=keep_empty,
            max_zoom=max_zoom,
        )
    print(f"{result.path}\t{result.path.stat().st_size}\t{result.features}")


def verify_parquet(settings: Settings, regions: list[Region], *, validator: bool) -> bool:
    ok = True
    for region in regions:
        path = settings.region_file(region)
        if not path.exists():
            raise PipelineError(f"{path} does not exist; run `census-grid build parquet` first")
        gpkg_zip, counts = _sources(settings, region)
        with (
            _errors(region.alias),
            extracted_member(gpkg_zip, ".gpkg", settings.work_dir) as gpkg,
        ):
            report = verify.verify_region(
                connect(settings.work_dir / "duckdb"),
                region,
                settings.release,
                settings.grid_year,
                path,
                gpkg,
                counts,
                validator=validator,
            )
        report.print()
        ok = ok and report.ok
    report = counts_file_report(settings, regions)
    report.print()
    return ok and report.ok


def counts_file_report(settings: Settings, regions: list[Region]) -> verify.Report:
    """Check the counts file. A full verification, of all regions, requires it."""
    path = settings.counts_file()
    if not path.exists():
        report = verify.Report(path.name)
        if set(regions) == set(REGIONS):
            report.check(False, f"{path} does not exist; a release needs it")
        else:
            report.note("skipped: it does not exist, and only some regions were checked")
        return report
    region_files = {r: settings.region_file(r) for r in REGIONS}
    missing = [p.name for p in region_files.values() if not p.exists()]
    if missing:
        raise PipelineError(f"cannot check {path.name}; missing {', '.join(missing)}")
    with _errors(path.name):
        return verify.verify_counts_file(
            connect(settings.work_dir / "duckdb"),
            path,
            region_files,
            settings.release,
            settings.grid_year,
        )


def verify_checksums(settings: Settings) -> bool:
    with _errors(checksums.SUMS_NAME):
        report = verify.verify_checksums(settings.release_dir, settings.release)
    report.print()
    return report.ok


def verify_tiles(
    settings: Settings, regions: list[Region], *, keep_empty: bool, max_zoom: int
) -> bool:
    sources = _region_files(settings, regions)
    path = settings.tiles_file(regions)
    if not path.exists():
        raise PipelineError(f"{path} does not exist; run `census-grid build tiles` first")
    expected = tiles.TileSettings(
        release=settings.release.label,
        grid_year=settings.grid_year,
        regions=[r.alias for r in regions],
        keep_empty=keep_empty,
        max_zoom=max_zoom,
    )
    with _errors(path.name):
        report = verify.verify_tiles(connect(settings.work_dir / "duckdb"), path, sources, expected)
    report.print()
    return report.ok
