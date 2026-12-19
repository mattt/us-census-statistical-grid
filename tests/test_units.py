import importlib.util
from pathlib import Path

import pytest

from census_grid.units import format_size


@pytest.mark.parametrize(
    ("size", "text"),
    [
        (0, "0 B"),
        (999, "999 B"),
        (1_000, "1.00 kB"),
        (62_605, "62.6 kB"),
        (457_331, "457 kB"),
        (999_499, "999 kB"),
        (999_600, "1.00 MB"),
        (12_350, "12.4 kB"),
        (12_349, "12.3 kB"),
        (1_005, "1.01 kB"),
        (99_950, "100 kB"),
        (99_949, "99.9 kB"),
        (999_500, "1.00 MB"),
        (1_582_490, "1.58 MB"),
        (44_533_993, "44.5 MB"),
        (212_300_303, "212 MB"),
        (1_520_523_607, "1.52 GB"),
    ],
)
def test_format_size(size, text):
    assert format_size(size) == text


def test_negative_size_is_an_error():
    with pytest.raises(ValueError):
        format_size(-1)


def _script_format_size():
    path = Path(__file__).parents[1] / "scripts" / "query_over_http.py"
    spec = importlib.util.spec_from_file_location("query_over_http", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.format_size


def test_the_query_script_formats_sizes_the_same_way():
    script_format_size = _script_format_size()
    sizes = [0, 999, 1_000, 1_005, 12_350, 99_950, 999_500, 999_950, 212_300_303]
    sizes += [10**k * m - 50 for k in range(3, 13) for m in (1, 2, 5, 10)]
    for size in sizes:
        assert script_format_size(size) == format_size(size), size
