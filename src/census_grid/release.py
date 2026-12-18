"""Address Count Listing File releases, such as November 2026."""

from __future__ import annotations

import re
from dataclasses import dataclass

DEFAULT_RELEASE = "2026-11"


@dataclass(frozen=True)
class Release:
    """A release of the Address Count Listing Files.

    The Census Bureau names a release by its benchmark month and year,
    as `MMYYYY`, such as `112026` for November 2026.
    The outputs of this pipeline name it as `YYYY-MM`, such as `2026-11`.
    """

    year: int
    month: int

    @property
    def label(self) -> str:
        """The release as `YYYY-MM`, used in output file names."""
        return f"{self.year:04d}-{self.month:02d}"

    @property
    def census_code(self) -> str:
        """The release as `MMYYYY`, used in the Census Bureau's file names."""
        return f"{self.month:02d}{self.year:04d}"

    def __str__(self) -> str:
        return self.label


def parse_release(value: str) -> Release:
    """Parse a release given as `YYYY-MM` (`2026-11`) or `MMYYYY` (`112026`)."""
    if match := re.fullmatch(r"(\d{4})-(\d{2})", value):
        year, month = int(match.group(1)), int(match.group(2))
    elif match := re.fullmatch(r"(\d{2})(\d{4})", value):
        month, year = int(match.group(1)), int(match.group(2))
    else:
        raise ValueError(f"invalid release {value!r}; expected YYYY-MM, such as {DEFAULT_RELEASE}")
    if not 1 <= month <= 12:
        raise ValueError(f"invalid release {value!r}; the month must be from 01 to 12")
    return Release(year, month)
