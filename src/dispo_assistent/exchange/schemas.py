"""Freight exchange structures, read-only subset of a REST/JSON search interface.

Only what searching and looking up freight offers needs: the search filter (request body of
`POST /freight-exchange/3/freight-offers/search`) and the raw offers of a response. Field names
follow the published API exactly; Python attributes are snake_case with the API name as alias.
Nothing here can publish, change, withdraw or quote an offer (RULES.md rule 1).

A raw offer stays the unchanged JSON object of the response. Normalisation (module `offers`)
reads it field by field, so one bad field never discards the whole offer.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    model_validator,
)

from dispo_assistent.core.errors import InvalidResponse
from dispo_assistent.vehicles.schemas import BodyType, Equipment

# Server-side upper bound of `maxResults` (Find Freight Offers); also the lookup limit of ids.
MAX_RESULTS_PER_PAGE = 30
# Upper bound of a public offer id ("Public ID": alphanumeric, <= 30 characters).
MAX_PUBLIC_ID_LENGTH = 30


class Provider(StrEnum):
    """Source of offers and search runs (DATA_MODEL 3.5, 3.6)."""

    MOCK = "mock"
    EXCHANGE = "exchange"


class VehicleBody(StrEnum):
    """Schema "Vehicle Body": the currently accepted values."""

    BOX = "BOX"
    CAR_TRANSPORTER = "CAR_TRANSPORTER"
    CHASSIS = "CHASSIS"
    COIL_WELL = "COIL_WELL"
    CURTAIN_SIDER = "CURTAIN_SIDER"
    DRAWER = "DRAWER"
    DUMP_TRAILER = "DUMP_TRAILER"
    EXTENDABLE_TRAILER = "EXTENDABLE_TRAILER"
    FLATBED = "FLATBED"
    INLOADER = "INLOADER"
    JUMBO = "JUMBO"
    LOW_LOADER = "LOW_LOADER"
    MEGA = "MEGA"
    MOVING_FLOOR = "MOVING_FLOOR"
    MOVING_FLOOR_FILL_MATERIAL = "MOVING_FLOOR_FILL_MATERIAL"
    PLATFORM = "PLATFORM"
    REFRIGERATOR = "REFRIGERATOR"
    SEMI_TRAILER_WITH_INCLINED_TABLE = "SEMI_TRAILER_WITH_INCLINED_TABLE"
    SILO = "SILO"
    SPECIAL_TRUCK = "SPECIAL_TRUCK"
    SWAP_BODY_TRUCK = "SWAP_BODY_TRUCK"
    TANK = "TANK"
    TAUTLINER = "TAUTLINER"
    THERMO = "THERMO"
    TIPPER_ROLL_OFF = "TIPPER_ROLL_OFF"
    TRACTOR_UNIT = "TRACTOR_UNIT"
    VAN_CAR = "VAN_CAR"


class VehicleType(StrEnum):
    """Schema "Vehicle Type": the values listed by the documentation."""

    TRAILER = "TRAILER"
    VEHICLE_UP_TO_12_T = "VEHICLE_UP_TO_12_T"
    VEHICLE_UP_TO_3_5_T = "VEHICLE_UP_TO_3_5_T"
    VEHICLE_UP_TO_7_5_T = "VEHICLE_UP_TO_7_5_T"
    WAGGON_AND_DRAG = "WAGGON_AND_DRAG"


class VehicleEquipment(StrEnum):
    """Schema "Vehicle Equipment": the values listed by the documentation."""

    ACCESS_RAMP = "ACCESS_RAMP"
    ADR_EQUIPMENT_SET = "ADR_EQUIPMENT_SET"
    A_PLATE = "A_PLATE"
    CUSTOMS_SEAL_STRING = "CUSTOMS_SEAL_STRING"
    ESCORT_VEHICLE_TYPE_3 = "ESCORT_VEHICLE_TYPE_3"
    ESCORT_VEHICLE_TYPE_4 = "ESCORT_VEHICLE_TYPE_4"
    FIXED_LOADING_CRANE = "FIXED_LOADING_CRANE"
    MEAT_HOOK = "MEAT_HOOK"
    PARTITION_WALL = "PARTITION_WALL"
    PORTABLE_FORKLIFT = "PORTABLE_FORKLIFT"
    PORTABLE_PUMP_TRUCK = "PORTABLE_PUMP_TRUCK"
    SATELLITE_TRACKING = "SATELLITE_TRACKING"
    SECOND_DRIVER = "SECOND_DRIVER"
    TAIL_LIFT = "TAIL_LIFT"
    TARPAULIN_COVER = "TARPAULIN_COVER"
    WOOD_STANCHIONS = "WOOD_STANCHIONS"


class LoadingType(StrEnum):
    """Schema "Loading Place": first place LOADING, last place UNLOADING."""

    LOADING = "LOADING"
    UNLOADING = "UNLOADING"


# OPEN_QUESTIONS I26: exchange body -> own catalogue; every other documented body is OTHER.
BODY_TO_OWN: Mapping[VehicleBody, BodyType] = {
    VehicleBody.BOX: BodyType.BOX,
    VehicleBody.CURTAIN_SIDER: BodyType.CURTAIN,
    VehicleBody.TAUTLINER: BodyType.CURTAIN,
    VehicleBody.VAN_CAR: BodyType.PANEL_VAN,
    VehicleBody.FLATBED: BodyType.FLATBED,
    VehicleBody.PLATFORM: BodyType.FLATBED,
}

# OPEN_QUESTIONS I26: exchange equipment -> own catalogue; other values are kept as written.
EQUIPMENT_TO_OWN: Mapping[VehicleEquipment, Equipment] = {
    VehicleEquipment.TAIL_LIFT: Equipment.TAIL_LIFT,
    VehicleEquipment.FIXED_LOADING_CRANE: Equipment.LOADING_CRANE,
    VehicleEquipment.ADR_EQUIPMENT_SET: Equipment.ADR,
    VehicleEquipment.ACCESS_RAMP: Equipment.RAMP,
    VehicleEquipment.PORTABLE_PUMP_TRUCK: Equipment.PALLET_JACK,
}

# Schema "Money": the currently accepted ISO-4217 codes.
# fmt: off
ACCEPTED_CURRENCIES: frozenset[str] = frozenset(
    {
        "ALL", "AMD", "AZN", "BAM", "BGN", "BYN", "CHF", "CZK", "DKK", "EUR", "GBP", "GEL", "HRK",
        "HUF", "ISK", "KZT", "MDL", "MKD", "NOK", "PLN", "RON", "RSD", "RUB", "SEK", "TRY", "UAH",
        "USD",
    }
)
# fmt: on


# Amounts with two decimals ("Tons", "Metres"): Decimal inside, JSON number on the wire.
TwoDecimals = Annotated[
    Decimal,
    Field(ge=0, le=Decimal("99.99"), decimal_places=2),
    PlainSerializer(float, return_type=float, when_used="json"),
]


class _ApiModel(BaseModel):
    """Frozen, strict about unknown keys, filled and dumped by the API field names."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
    )


class GeoCoordinate(_ApiModel):
    longitude: float = Field(ge=-180, le=180)
    latitude: float = Field(ge=-90, le=90)


class Address(_ApiModel):
    object_type: Literal["address"] = Field(default="address", alias="objectType")
    country: str = Field(pattern=r"^[A-Z]{2}$")
    postal_code: str | None = Field(default=None, alias="postalCode", min_length=1)
    city: str | None = Field(default=None, max_length=100)
    geo_coordinate: GeoCoordinate | None = Field(default=None, alias="geoCoordinate")


class Area(_ApiModel):
    address: Address
    size_km: int = Field(ge=0, le=200)


class AreaSearch(_ApiModel):
    """Start or destination as a radius around an address ("Area search sub filter")."""

    object_type: Literal["areaSearch"] = Field(default="areaSearch", alias="objectType")
    area: Area


class PostalCodeArea(_ApiModel):
    country: str = Field(pattern=r"^[A-Z]{2}$")
    postal_codes: tuple[str, ...] = Field(alias="postalCodes", min_length=1)


class PostalCodeAreasArray(_ApiModel):
    """Start or destination as countries with postal-code prefixes ("Postal Code Areas Array")."""

    object_type: Literal["postalCodeAreasArray"] = Field(
        default="postalCodeAreasArray", alias="objectType"
    )
    postal_code_areas: tuple[PostalCodeArea, ...] = Field(alias="postalCodeAreas", min_length=1)


LocationSearch = Annotated[AreaSearch | PostalCodeAreasArray, Field(discriminator="object_type")]


class DateInterval(_ApiModel):
    """Loading date as an inclusive interval ("Date Interval"); individual dates are not used."""

    object_type: Literal["dateInterval"] = Field(default="dateInterval", alias="objectType")
    start: date
    end: date

    @model_validator(mode="after")
    def _start_not_after_end(self) -> DateInterval:
        if self.start > self.end:
            raise ValueError("start must not be after end")
        return self


class MetreRange(_ApiModel):
    inclusive_minimum: TwoDecimals | None = Field(default=None, alias="inclusiveMinimum")
    inclusive_maximum: TwoDecimals | None = Field(default=None, alias="inclusiveMaximum")


class TonRange(_ApiModel):
    inclusive_minimum: TwoDecimals | None = Field(default=None, alias="inclusiveMinimum")
    inclusive_maximum: TwoDecimals | None = Field(default=None, alias="inclusiveMaximum")


class VehicleProperties(_ApiModel):
    body: tuple[VehicleBody, ...] = Field(min_length=1)
    type: tuple[VehicleType, ...] = Field(min_length=1)
    equipment: tuple[VehicleEquipment, ...] | None = None


class SortingStep(_ApiModel):
    ascending: bool = True
    field: Literal["loadingDate", "creationDateTime"]


class FreightOfferSearch(_ApiModel):
    """The search profile as the exchange receives it, without paging (Find Freight Offers).

    `inclusive_right_upper_bound_date_time` is mandatory: the instant of the first request of a
    search, kept for all its pages. Paging (`firstResult`, `maxResults`) is added per page by
    `search_request_body`.
    """

    sortings: tuple[SortingStep, ...] | None = None
    exclusive_left_lower_bound_date_time: AwareDatetime | None = Field(
        default=None, alias="exclusiveLeftLowerBoundDateTime"
    )
    inclusive_right_upper_bound_date_time: AwareDatetime = Field(
        alias="inclusiveRightUpperBoundDateTime"
    )
    start_location: LocationSearch = Field(alias="startLocation")
    destination_location: LocationSearch = Field(alias="destinationLocation")
    loading_date: DateInterval | None = Field(default=None, alias="loadingDate")
    length_range_m: MetreRange | None = Field(default=None, alias="lengthRange_m")
    weight_range_t: TonRange | None = Field(default=None, alias="weightRange_t")
    vehicle_properties: VehicleProperties | None = Field(default=None, alias="vehicleProperties")


def search_request_body(profile: FreightOfferSearch, page: int) -> dict[str, Any]:
    """The JSON body of one search page; `page` counts from 0."""
    if page < 0:
        raise ValueError("page must not be negative")
    body = profile.model_dump(mode="json", exclude_none=True)
    body["firstResult"] = page * MAX_RESULTS_PER_PAGE
    body["maxResults"] = MAX_RESULTS_PER_PAGE
    return body


class RawOffer(BaseModel):
    """One freight offer as delivered: the unchanged JSON object plus the time of retrieval."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_id: str = Field(min_length=1, max_length=MAX_PUBLIC_ID_LENGTH)
    payload: dict[str, Any]
    fetched_at: AwareDatetime

    @classmethod
    def from_payload(cls, payload: object, fetched_at: AwareDatetime) -> RawOffer:
        """Wrap one element of a response's `payload` list; it needs at least a string `id`."""
        if not isinstance(payload, dict):
            raise InvalidResponse("a freight offer must be a JSON object")
        public_id = payload.get("id")
        if not isinstance(public_id, str) or not 0 < len(public_id) <= MAX_PUBLIC_ID_LENGTH:
            raise InvalidResponse("a freight offer needs a string id of 1 to 30 characters")
        return cls(public_id=public_id, payload=payload, fetched_at=fetched_at)


class OfferPage(BaseModel):
    """One page of search results; `has_more` tells whether a next page may hold offers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    page: int = Field(ge=0)
    offers: tuple[RawOffer, ...] = Field(max_length=MAX_RESULTS_PER_PAGE)
    has_more: bool
