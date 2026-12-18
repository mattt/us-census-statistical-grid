"""The six grid regions of the Census Bureau Statistical Grid."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Region:
    """A grid region, with its own grid and its own Albers projection.

    `alias` is the name in the Census Bureau's file names, such as `CONUS`.
    `prefix` is the first two characters of each `GRID_ID` in the region,
    such as `CN`.
    """

    alias: str
    prefix: str
    name: str

    @property
    def slug(self) -> str:
        """The lowercase alias, used in file names."""
        return self.alias.lower()


REGIONS: tuple[Region, ...] = (
    Region("AK", "AK", "Alaska"),
    Region("AS", "AS", "American Samoa"),
    Region("CONUS", "CN", "Contiguous United States"),
    Region("GUCNMI", "GC", "Guam and the Commonwealth of the Northern Mariana Islands"),
    Region("HIMOI", "HM", "Hawaii and Minor Outlying Islands (Midway Atoll)"),
    Region("PRUSVI", "PV", "Puerto Rico and the U.S. Virgin Islands"),
)

_BY_ALIAS = {region.alias: region for region in REGIONS}
_BY_PREFIX = {region.prefix: region for region in REGIONS}


def region_for_alias(alias: str) -> Region:
    """Return the region for an alias such as `conus` or `PRUSVI`.

    Raises `ValueError` for an unknown alias.
    """
    try:
        return _BY_ALIAS[alias.upper()]
    except KeyError:
        known = ", ".join(r.alias for r in REGIONS)
        raise ValueError(f"unknown region {alias!r}; expected one of {known}") from None


def region_for_prefix(prefix: str) -> Region:
    """Return the region for a `GRID_ID` prefix such as `CN`."""
    try:
        return _BY_PREFIX[prefix]
    except KeyError:
        raise ValueError(f"unknown GRID_ID prefix {prefix!r}") from None
