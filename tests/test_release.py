import pytest

from census_grid.regions import region_for_alias
from census_grid.release import Release, parse_release
from census_grid.sources import counts_source, spatial_source


def test_parse_release_forms():
    assert parse_release("2026-11") == Release(2026, 11)
    assert parse_release("112026") == Release(2026, 11)
    assert parse_release("072027").label == "2027-07"
    assert Release(2026, 11).census_code == "112026"


@pytest.mark.parametrize("value", ["2026-13", "2026-1", "132026", "Nov 2026", ""])
def test_parse_release_rejects(value):
    with pytest.raises(ValueError):
        parse_release(value)


def test_source_urls(tmp_path):
    conus = region_for_alias("CONUS")
    assert spatial_source(tmp_path, conus, 2026).url == (
        "https://www2.census.gov/geo/grids/2026/spatial/conus_2026_grid_gpkg.zip"
    )
    source = counts_source(tmp_path, conus, Release(2027, 7))
    assert source.url == "https://www2.census.gov/geo/grids/2027/data/CONUS_Grid_ACLF_072027.txt"
    assert source.path == tmp_path / "downloads/2027/data/CONUS_Grid_ACLF_072027.txt"
