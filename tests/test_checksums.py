import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import GRID_YEAR, RELEASE

from census_grid import pipeline
from census_grid.checksums import SUMS_NAME, parse_sums, write_sums
from census_grid.cli import EXIT_CHECK_FAILED, EXIT_OK, main
from census_grid.parquet import counts_parquet_name, region_parquet_name
from census_grid.regions import REGIONS
from census_grid.verify import verify_checksums

COMMITTED = Path(__file__).parents[1] / "checksums" / "2026-11-parquet.sha256"


@pytest.fixture
def release_dir(tmp_path: Path) -> Path:
    """A release directory with two output files and two files that are not outputs."""
    directory = tmp_path / "output" / RELEASE.label
    directory.mkdir(parents=True)
    (directory / "grid_2026-11_as.parquet").write_bytes(b"region")
    (directory / "grid_2026-11.pmtiles").write_bytes(b"tiles")
    (directory / "grid_2026-11_ak.parquet.tmp").write_bytes(b"partial")
    (directory / "notes.txt").write_text("not an output")
    return directory


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_write_lists_each_output_file_with_its_digest(release_dir):
    path = release_dir / SUMS_NAME
    assert write_sums(release_dir, RELEASE) == path
    assert path.read_text() == (
        f"{_digest(b'tiles')}  grid_2026-11.pmtiles\n"
        f"{_digest(b'region')}  grid_2026-11_as.parquet\n"
    )


def test_write_without_output_files_removes_the_file(tmp_path):
    (tmp_path / SUMS_NAME).write_text("old\n")
    assert write_sums(tmp_path, RELEASE) is None
    assert not (tmp_path / SUMS_NAME).exists()


@pytest.mark.parametrize("command", [["sha256sum", "--check"], ["shasum", "-a", "256", "--check"]])
def test_checksum_tools_read_the_file(release_dir, command):
    if shutil.which(command[0]) is None:
        pytest.skip(f"{command[0]} is not installed")
    write_sums(release_dir, RELEASE)
    result = subprocess.run([*command, SUMS_NAME], cwd=release_dir, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    (release_dir / "grid_2026-11_as.parquet").write_bytes(b"changed")
    result = subprocess.run([*command, SUMS_NAME], cwd=release_dir, capture_output=True)
    assert result.returncode != 0


def test_verify_passes_for_the_written_file(release_dir):
    write_sums(release_dir, RELEASE)
    report = verify_checksums(release_dir, RELEASE)
    assert report.ok, report.checks


def test_verify_fails_for_a_changed_file(release_dir):
    write_sums(release_dir, RELEASE)
    (release_dir / "grid_2026-11_as.parquet").write_bytes(b"changed")
    report = verify_checksums(release_dir, RELEASE)
    failed = [message for ok, message in report.checks if not ok]
    assert len(failed) == 1
    assert failed[0].startswith("grid_2026-11_as.parquet: SHA-256 is")


def test_verify_fails_for_a_missing_or_unlisted_file(release_dir):
    write_sums(release_dir, RELEASE)
    (release_dir / "grid_2026-11.pmtiles").unlink()
    (release_dir / "grid_2026-11_gucnmi.parquet").write_bytes(b"new region")
    failed = [m for ok, m in verify_checksums(release_dir, RELEASE).checks if not ok]
    assert failed == [
        "grid_2026-11.pmtiles: listed, but it does not exist",
        f"output files that {SUMS_NAME} does not list: grid_2026-11_gucnmi.parquet",
    ]


def test_verify_fails_without_the_file_or_for_a_malformed_line(release_dir):
    assert not verify_checksums(release_dir, RELEASE).ok
    (release_dir / SUMS_NAME).write_text("not a digest  grid_2026-11_as.parquet\n")
    assert not verify_checksums(release_dir, RELEASE).ok


def test_verify_checksums_command(release_dir, capsys):
    write_sums(release_dir, RELEASE)
    output_dir = ["-o", str(release_dir.parent)]
    assert main(["verify", "checksums", *output_dir]) == EXIT_OK
    (release_dir / "grid_2026-11_as.parquet").write_bytes(b"changed")
    assert main(["verify", "checksums", *output_dir]) == EXIT_CHECK_FAILED
    assert "FAIL grid_2026-11_as.parquet" in capsys.readouterr().out


def _settings(release_dir: Path) -> pipeline.Settings:
    return pipeline.Settings(
        release=RELEASE,
        grid_year=GRID_YEAR,
        cache_dir=release_dir.parent / "cache",
        output_dir=release_dir.parent,
    )


def test_a_build_step_rewrites_the_file(release_dir):
    (release_dir / SUMS_NAME).write_text("stale\n")
    with pipeline._sums_rewritten(_settings(release_dir)):
        assert not (release_dir / SUMS_NAME).exists()
        (release_dir / "grid_2026-11_as.parquet").write_bytes(b"rebuilt")
    assert verify_checksums(release_dir, RELEASE).ok


def test_a_failed_build_step_leaves_no_file(release_dir):
    write_sums(release_dir, RELEASE)
    with pytest.raises(pipeline.PipelineError), pipeline._sums_rewritten(_settings(release_dir)):
        (release_dir / "grid_2026-11_as.parquet").write_bytes(b"half rebuilt")
        raise pipeline.PipelineError("the step failed")
    assert not (release_dir / SUMS_NAME).exists()


def test_the_committed_file_lists_the_seven_parquet_files():
    names = [name for _, name in parse_sums(COMMITTED.read_text())]
    expected = [region_parquet_name(RELEASE, r) for r in REGIONS] + [counts_parquet_name(RELEASE)]
    assert sorted(names) == sorted(expected)
