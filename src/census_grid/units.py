"""Sizes in units for people to read."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

_UNITS = ("B", "kB", "MB", "GB", "TB")


def format_size(size: int) -> str:
    """Format a size in bytes with decimal units and three significant figures.

    A kilobyte is 1,000 bytes, as in `212 MB` for 212,300,303 bytes.
    Sizes under 1,000 bytes are exact, as in `512 B`.
    The arithmetic is decimal, and ties round up: 12,350 bytes are `12.4 kB`.
    """
    if size < 0:
        raise ValueError(f"size must not be negative: {size}")
    if size < 1000:
        return f"{size} B"
    value = Decimal(size)
    for unit in _UNITS[1:]:
        value /= 1000
        # Choose the digits from the rounded value, so that 999,950 bytes become 1.00 MB.
        digits = 0 if value >= Decimal("99.95") else 1 if value >= Decimal("9.995") else 2
        rounded = value.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
        if rounded < 1000 or unit == _UNITS[-1]:
            return f"{rounded} {unit}"
    raise AssertionError("unreachable")
