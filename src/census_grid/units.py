"""Sizes in units for people to read."""

from __future__ import annotations

_UNITS = ("B", "kB", "MB", "GB", "TB")


def format_size(size: int) -> str:
    """Format a size in bytes with decimal units and three significant figures.

    A kilobyte is 1,000 bytes, as in `212 MB` for 212,300,303 bytes.
    Sizes under 1,000 bytes are exact, as in `512 B`.
    """
    if size < 0:
        raise ValueError(f"size must not be negative: {size}")
    if size < 1000:
        return f"{size} B"
    value = float(size)
    for unit in _UNITS[1:]:
        value /= 1000
        # Round first, so that 999,950 bytes become 1.00 MB, not 1000 kB.
        digits = 0 if value >= 99.95 else 1 if value >= 9.995 else 2
        if round(value, digits) < 1000 or unit == _UNITS[-1]:
            return f"{value:.{digits}f} {unit}"
    raise AssertionError("unreachable")
