"""Source file locations, the download cache, and size-verified downloads."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_cache_path

from census_grid import __version__
from census_grid.regions import Region
from census_grid.release import Release
from census_grid.units import format_size

BASE_URL = "https://www2.census.gov/geo/grids"
CACHE_DIR_ENV = "CENSUS_GRID_CACHE_DIR"
USER_AGENT = f"census-grid/{__version__}"
_CHUNK = 1 << 20


def default_cache_dir() -> Path:
    """Return the cache directory from `CENSUS_GRID_CACHE_DIR`,
    or the platform's user cache directory."""
    if value := os.environ.get(CACHE_DIR_ENV):
        return Path(value).expanduser()
    return user_cache_path("census-grid", appauthor=False)


@dataclass(frozen=True)
class Source:
    """One file on the Census Bureau's server and its place in the cache."""

    url: str
    path: Path

    @property
    def manifest(self) -> Path:
        return self.path.with_name(self.path.name + ".json")


def spatial_source(cache_dir: Path, region: Region, grid_year: int) -> Source:
    """The zipped GeoPackage of a region's grid cells."""
    name = f"{region.slug}_{grid_year}_grid_gpkg.zip"
    rel = f"{grid_year}/spatial/{name}"
    return Source(f"{BASE_URL}/{rel}", cache_dir / "downloads" / rel)


def counts_source(cache_dir: Path, region: Region, release: Release) -> Source:
    """The Address Count Listing File of a region for a release."""
    name = f"{region.alias}_Grid_ACLF_{release.census_code}.txt"
    rel = f"{release.year}/data/{name}"
    return Source(f"{BASE_URL}/{rel}", cache_dir / "downloads" / rel)


class DownloadError(Exception):
    pass


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def ensure_downloaded(source: Source) -> Path:
    """Download a source once and return its path in the cache.

    The download goes to a temporary file, and becomes the cached file only
    when its size equals the server's `Content-Length`.
    A manifest beside the file records that size,
    so later runs reuse the file without the network
    if its size still matches.
    """
    if source.path.exists() and source.manifest.exists():
        expected = _manifest_size(source.manifest)
        actual = source.path.stat().st_size
        if actual == expected:
            return source.path
        _log(f"cached {source.path.name} is {actual} bytes, expected {expected}; downloading again")

    source.path.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(source.url, headers={"User-Agent": USER_AGENT})
    _log(f"downloading {source.url}")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            length = response.headers.get("Content-Length")
            if length is None:
                raise DownloadError(f"{source.url}: the server sent no Content-Length")
            expected = int(length)
            with tempfile.NamedTemporaryFile(
                dir=source.path.parent,
                prefix=source.path.name,
                suffix=".part",
                delete=False,
            ) as part:
                part_path = Path(part.name)
                try:
                    shutil.copyfileobj(response, part, _CHUNK)
                except BaseException:
                    part_path.unlink(missing_ok=True)
                    raise
    except OSError as error:
        raise DownloadError(f"{source.url}: {error}") from error

    actual = part_path.stat().st_size
    if actual != expected:
        part_path.unlink(missing_ok=True)
        raise DownloadError(f"{source.url}: received {actual} bytes, expected {expected}")
    # Remove the old manifest first, so that a failure between the two renames
    # leaves a file without a manifest, which the next run downloads again.
    source.manifest.unlink(missing_ok=True)
    try:
        part_path.replace(source.path)
    except BaseException:
        part_path.unlink(missing_ok=True)
        raise
    _write_atomically(source.manifest, json.dumps({"url": source.url, "size": expected}) + "\n")
    _log(f"saved {source.path} ({format_size(expected)})")
    return source.path


def _manifest_size(manifest: Path) -> int | None:
    """Return the size that a manifest records, or None if the manifest is unreadable."""
    try:
        size = json.loads(manifest.read_text())["size"]
    except OSError, ValueError, KeyError, TypeError:
        return None
    return size if isinstance(size, int) else None


def _write_atomically(path: Path, text: str) -> None:
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, prefix=path.name, suffix=".tmp", delete=False
    ) as f:
        f.write(text)
    staged = Path(f.name)
    try:
        staged.replace(path)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def extracted_member(archive: Path, suffix: str, work_dir: Path) -> Generator[Path]:
    """Extract the one member of `archive` that ends with `suffix`
    into a temporary directory, and remove it on exit."""
    work_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work_dir, prefix="extract-") as tmp:
        with zipfile.ZipFile(archive) as zf:
            members = [
                info
                for info in zf.infolist()
                if info.filename.endswith(suffix) and not info.is_dir()
            ]
            if len(members) != 1:
                names = [info.filename for info in zf.infolist()]
                raise DownloadError(f"{archive.name}: expected one {suffix} file, found {names}")
            member = members[0]
            # Write to a fixed name so that member paths cannot leave the directory.
            target = Path(tmp) / Path(member.filename).name
            with zf.open(member) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst, _CHUNK)
        yield target
