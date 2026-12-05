"""Value objects shared by several modules (DATA_MODEL 4.1)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class LocationPrecision(StrEnum):
    POSTAL_CODE = "POSTAL_CODE"
    POSTAL_AREA = "POSTAL_AREA"  # only an area such as 00xxx: too coarse for routing
    CITY = "CITY"


class GeoPoint(BaseModel):
    """A WGS 84 position (SRID 4326), e.g. the centre of a postal code from `postal_codes`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    longitude: float = Field(ge=-180, le=180)
    latitude: float = Field(ge=-90, le=90)


class Location(BaseModel):
    """A place at postal-code precision. No street, no house number (data minimisation)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    country: str = Field(pattern=r"^[A-Z]{2}$")
    postal_code: str = Field(min_length=1, max_length=16)
    city: str | None = None
    precision: LocationPrecision = LocationPrecision.POSTAL_CODE
