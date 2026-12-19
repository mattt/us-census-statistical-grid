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
