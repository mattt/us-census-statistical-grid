import pytest
from conftest import FIXTURES

from census_grid.counts import CountFileError, CountTotals, load_counts

SAMPLE = FIXTURES / "PRUSVI_Grid_ACLF_sample.txt"


def test_load_counts(con):
    result = load_counts(con, SAMPLE)
    assert result.rows == 16
    assert result.totals == CountTotals(34839, 42)
    assert result.trailer == result.totals
    row = con.execute("SELECT * FROM counts WHERE grid_id = 'PV_0033_0222'").fetchall()
    assert row == [("PV_0033_0222", 2762, 0, ["PR"], ["72"], 941427, 58573)]


def test_state_lists_keep_leading_zeros(con):
    load_counts(con, FIXTURES / "AK_Grid_ACLF_antimeridian.txt")
    assert con.execute("SELECT DISTINCT state_fips FROM counts").fetchall() == [(["02"],)]


def test_multiple_states_split_on_hyphen(con, tmp_path):
    lines = SAMPLE.read_text().splitlines()
    path = tmp_path / "multi.txt"
    path.write_text("\n".join([lines[0], "CN_1000_2000|5|1|KY-OH|21-39|500000|500000"]) + "\n")
    load_counts(con, path)
    assert con.execute("SELECT state_usps, state_fips FROM counts").fetchall() == [
        (["KY", "OH"], ["21", "39"])
    ]


def test_file_without_trailer(con, tmp_path):
    lines = SAMPLE.read_text().splitlines()
    path = tmp_path / "no_total.txt"
    path.write_text("\n".join(lines[:-1]) + "\n")
    result = load_counts(con, path)
    assert result.trailer is None
    assert result.rows == 16


@pytest.mark.parametrize(
    "bad_row",
    [
        "PV_0033_022|1|0|PR|72|0|0",  # short ID
        "PV_0033_0221|x|0|PR|72|0|0",  # not a number
        "PV_0033_0221||0|PR|72|0|0",  # missing count
    ],
)
def test_rejects_malformed_rows(con, tmp_path, bad_row):
    header = SAMPLE.read_text().splitlines()[0]
    path = tmp_path / "bad.txt"
    path.write_text(f"{header}\n{bad_row}\n")
    with pytest.raises(CountFileError):
        load_counts(con, path)


def test_rejects_unexpected_header(con, tmp_path):
    path = tmp_path / "bad.txt"
    path.write_text("GRID_ID|HOUSING\nPV_0033_0221|1\n")
    with pytest.raises(CountFileError, match="header"):
        load_counts(con, path)


def test_rejects_duplicate_ids(con, tmp_path):
    lines = SAMPLE.read_text().splitlines()
    path = tmp_path / "dup.txt"
    path.write_text("\n".join([lines[0], lines[1], lines[1]]) + "\n")
    with pytest.raises(CountFileError, match="duplicate"):
        load_counts(con, path)
