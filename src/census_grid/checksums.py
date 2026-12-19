"""The `SHA256SUMS` file of a release directory.

The file has one line for each output file, in the format that
`sha256sum --check` and `shasum -a 256 --check` read:
the hexadecimal SHA-256 digest, two spaces, and the file name.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path

from census_grid.release import Release

SUMS_NAME = "SHA256SUMS"

_LINE = re.compile(r"([0-9a-f]{64}) [ *](.+)")
_OUTPUT_SUFFIXES = (".parquet", ".pmtiles")


def output_files(release_dir: Path, release: Release) -> list[Path]:
    """The release's output files in `release_dir`, sorted by name.

    Temporary files of a build that is still running, or that stopped,
    have other names, and are not output files.
    """
    if not release_dir.is_dir():
        return []
    prefix = f"grid_{release.label}"
    return sorted(
        path
        for path in release_dir.iterdir()
        if path.is_file() and path.name.startswith(prefix) and path.suffix in _OUTPUT_SUFFIXES
    )


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def name_problem(name: str) -> str | None:
    """Say why `name` cannot be a line's file name, or return None.

    A name must be one file in the release directory,
    without control characters, which the checksum tools read differently.
    """
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in name):
        return f"{name!r} has a control character"
    if "/" in name or "\\" in name or name in (".", ".."):
        return f"{name!r} is not a file in the release directory"
    return None


def format_sums(files: list[Path]) -> str:
    for path in files:
        if problem := name_problem(path.name):
            raise ValueError(f"cannot list {problem}")
    return "".join(f"{sha256(path)}  {path.name}\n" for path in files)


def parse_sums(data: bytes) -> list[tuple[str, str]]:
    """Return the (digest, file name) pairs of a `SHA256SUMS` file.

    Lines end with LF only, as the checksum tools read them;
    a CR or another control character in a line is an error.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"not UTF-8: {error}") from None
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    entries = []
    for number, line in enumerate(lines, start=1):
        match = _LINE.fullmatch(line)
        if match is None:
            raise ValueError(f"line {number} is not a SHA-256 digest and a file name: {line!r}")
        if problem := name_problem(match.group(2)):
            raise ValueError(f"line {number}: {problem}")
        entries.append((match.group(1), match.group(2)))
    return entries


def write_sums(release_dir: Path, release: Release) -> Path | None:
    """Write `SHA256SUMS` for the output files in `release_dir`.

    Without output files, remove it instead, and return None.
    """
    path = release_dir / SUMS_NAME
    files = output_files(release_dir, release)
    if not files:
        path.unlink(missing_ok=True)
        return None
    text = format_sums(files)
    with tempfile.NamedTemporaryFile(
        "w", dir=release_dir, prefix=f".{SUMS_NAME}.", suffix=".tmp", delete=False
    ) as staged:
        staged.write(text)
    try:
        os.replace(staged.name, path)
    except BaseException:
        Path(staged.name).unlink(missing_ok=True)
        raise
    return path


def remove_sums(release_dir: Path) -> None:
    (release_dir / SUMS_NAME).unlink(missing_ok=True)
