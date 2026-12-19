import hashlib
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from conftest import GRID_YEAR, RELEASE

from census_grid import pipeline, verify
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


def _failed(report) -> list[str]:
    return [message for ok, message in report.checks if not ok]


def _passed(report) -> list[str]:
    return [message for ok, message in report.checks if ok]


def test_verify_passes_for_the_written_file(release_dir):
    write_sums(release_dir, RELEASE)
    report = verify_checksums(release_dir, RELEASE)
    assert _failed(report) == []
    assert _passed(report)[-2:] == [
        "grid_2026-11.pmtiles: SHA-256 matches",
        "grid_2026-11_as.parquet: SHA-256 matches",
    ]


def test_verify_fails_for_a_changed_file(release_dir):
    write_sums(release_dir, RELEASE)
    (release_dir / "grid_2026-11_as.parquet").write_bytes(b"changed")
    failed = _failed(verify_checksums(release_dir, RELEASE))
    assert len(failed) == 1
    assert failed[0].startswith("grid_2026-11_as.parquet: SHA-256 is")


def test_verify_compares_names_before_it_reads_any_file(release_dir, monkeypatch):
    write_sums(release_dir, RELEASE)
    (release_dir / "grid_2026-11.pmtiles").unlink()
    (release_dir / "grid_2026-11_gucnmi.parquet").write_bytes(b"new region")
    read = []
    monkeypatch.setattr(verify, "sha256", lambda path: read.append(path) or "")
    assert _failed(verify_checksums(release_dir, RELEASE)) == [
        f"{SUMS_NAME} lists files that are not output files here: grid_2026-11.pmtiles",
        f"output files that {SUMS_NAME} does not list: grid_2026-11_gucnmi.parquet",
    ]
    assert read == []


def test_verify_fails_without_output_files(tmp_path):
    (tmp_path / SUMS_NAME).write_bytes(b"")
    assert _failed(verify_checksums(tmp_path, RELEASE)) == [
        f"{tmp_path} has output files of release 2026-11"
    ]
    # A file that is not an output, with a matching line, does not count.
    (tmp_path / "notes.txt").write_bytes(b"notes")
    (tmp_path / SUMS_NAME).write_text(f"{_digest(b'notes')}  notes.txt\n")
    assert not verify_checksums(tmp_path, RELEASE).ok


def test_verify_fails_for_an_empty_file_beside_outputs(release_dir):
    (release_dir / SUMS_NAME).write_bytes(b"")
    assert _failed(verify_checksums(release_dir, RELEASE)) == [
        f"output files that {SUMS_NAME} does not list: "
        "grid_2026-11.pmtiles, grid_2026-11_as.parquet"
    ]


def test_verify_fails_for_a_repeated_line(release_dir):
    write_sums(release_dir, RELEASE)
    path = release_dir / SUMS_NAME
    path.write_bytes(path.read_bytes() * 2)
    assert _failed(verify_checksums(release_dir, RELEASE)) == [
        f"{SUMS_NAME} lists files more than once: grid_2026-11.pmtiles, grid_2026-11_as.parquet"
    ]


def test_verify_fails_without_the_file(release_dir):
    assert _failed(verify_checksums(release_dir, RELEASE)) == [f"{SUMS_NAME} exists"]


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        (b"not a digest  grid_2026-11_gucnmi.parquet\n", "line 3 is not a SHA-256 digest"),
        (
            b"%s  ../grid_2026-11_gucnmi.parquet\n",
            "line 3: '../grid_2026-11_gucnmi.parquet' is not",
        ),
        (b"%s  grid_2026-11_gucnmi.parquet\r\n", "line 3: 'grid_2026-11_gucnmi.parquet\\r' has"),
        (b"%s  a\r%s  grid_2026-11_gucnmi.parquet\n", "line 3: 'a\\r"),
        (b"%s  a\x0b%s  grid_2026-11_gucnmi.parquet\n", "line 3: 'a\\x0b"),
        (b"\xff\n", "not UTF-8"),
    ],
)
def test_verify_fails_for_a_bad_line_after_good_ones(release_dir, line, problem):
    """Each bad line follows a complete list, so only the bad line can fail the check."""
    write_sums(release_dir, RELEASE)
    digest = _digest(b"region").encode()
    line = line.replace(b"%s", digest)
    with (release_dir / SUMS_NAME).open("ab") as f:
        f.write(line)
    failed = _failed(verify_checksums(release_dir, RELEASE))
    assert len(failed) == 1
    assert failed[0].startswith(f"{SUMS_NAME}: {problem}"), failed


def test_write_refuses_a_name_with_a_control_character(release_dir):
    (release_dir / "grid_2026-11_as\n.parquet").write_bytes(b"region")
    with pytest.raises(ValueError, match="control character"):
        write_sums(release_dir, RELEASE)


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


def test_a_second_build_step_waits_for_the_first(release_dir, capsys):
    """A build step that finds the lock held waits, and keeps the other step's list intact."""
    settings = _settings(release_dir)
    first_inside = threading.Event()
    first_may_end = threading.Event()

    def first_step():
        with pipeline._sums_rewritten(settings):
            first_inside.set()
            first_may_end.wait(timeout=10)
            (release_dir / "grid_2026-11_ak.parquet").write_bytes(b"first")

    def second_step():
        with pipeline._sums_rewritten(settings):
            (release_dir / "grid_2026-11_prusvi.parquet").write_bytes(b"second")

    first = threading.Thread(target=first_step)
    first.start()
    assert first_inside.wait(timeout=10)
    second = threading.Thread(target=second_step)
    second.start()
    deadline = time.monotonic() + 10
    while "waiting for another build" not in capsys.readouterr().err:
        assert time.monotonic() < deadline, "the second step did not wait"
        time.sleep(0.01)
    assert not (release_dir / "grid_2026-11_prusvi.parquet").exists()
    first_may_end.set()
    first.join(timeout=10)
    second.join(timeout=10)
    report = verify_checksums(release_dir, RELEASE)
    assert _failed(report) == []
    assert "grid_2026-11_prusvi.parquet: SHA-256 matches" in _passed(report)
    assert "grid_2026-11_ak.parquet: SHA-256 matches" in _passed(report)


def test_the_committed_file_lists_the_seven_parquet_files():
    names = [name for _, name in parse_sums(COMMITTED.read_bytes())]
    expected = [region_parquet_name(RELEASE, r) for r in REGIONS] + [counts_parquet_name(RELEASE)]
    assert sorted(names) == sorted(expected)
