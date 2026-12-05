"""Parsing of GeoNames postal-code exports (https://download.geonames.org/export/zip/).

Format: tab separated, twelve columns: country code, postal code, place name, admin name 1,
admin code 1, admin name 2, admin code 2, admin name 3, admin code 3, latitude, longitude,
accuracy. Licence CC BY 4.0; see data/postal_codes/README.md.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

COLUMN_COUNTRY = 0
COLUMN_POSTAL_CODE = 1
COLUMN_CITY = 2
COLUMN_LATITUDE = 9
COLUMN_LONGITUDE = 10
MIN_COLUMNS = 11


@dataclass(frozen=True)
class PostalCodeRecord:
    country: str
    postal_code: str
    city: str
    latitude: float
    longitude: float

    @property
    def region(self) -> str:
        """The two-digit Leitregion (DATA_MODEL 3.14)."""
        return self.postal_code[:2]


def parse_geonames(lines: Iterable[str], *, country: str = "DE") -> Iterator[PostalCodeRecord]:
    """Yield records for `country`; blank, short or unparseable rows are skipped."""
    for line in lines:
        parts = line.rstrip("\r\n").split("\t")
        if len(parts) < MIN_COLUMNS or parts[COLUMN_COUNTRY] != country:
            continue
        try:
            latitude = float(parts[COLUMN_LATITUDE])
            longitude = float(parts[COLUMN_LONGITUDE])
        except ValueError:
            continue
        postal_code = parts[COLUMN_POSTAL_CODE].strip()
        city = parts[COLUMN_CITY].strip()
        if not postal_code or not city:
            continue
        yield PostalCodeRecord(
            country=country,
            postal_code=postal_code,
            city=city,
            latitude=latitude,
            longitude=longitude,
        )
