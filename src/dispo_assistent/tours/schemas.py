"""Tour, stop and gap enumerations and value objects (DATA_MODEL 3.2 to 3.4, 4.2, 5.1, 5.3)."""

from __future__ import annotations

import uuid
from decimal import Decimal
from enum import StrEnum

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NaiveDatetime,
    field_validator,
    model_validator,
)

from dispo_assistent.core.schemas import GeoPoint, Location


class TourStatus(StrEnum):
    AKTIV = "AKTIV"
    VOLL = "VOLL"
    ABGESCHLOSSEN = "ABGESCHLOSSEN"
    STORNIERT = "STORNIERT"


class TourSource(StrEnum):
    EXCHANGE_LOOKUP = "EXCHANGE_LOOKUP"
    DIALOG = "DIALOG"
    TRANSPORT_ORDER = "TRANSPORT_ORDER"


class StopType(StrEnum):
    PICKUP = "PICKUP"
    DELIVERY = "DELIVERY"


class StopOrigin(StrEnum):
    HAUPTTOUR = "HAUPTTOUR"
    ZWISCHENTOUR = "ZWISCHENTOUR"


class GapType(StrEnum):
    RUECKFAHRT = "RUECKFAHRT"
    ZULADUNG = "ZULADUNG"
    ANFAHRT = "ANFAHRT"
    ZWISCHEN_AUFTRAEGEN = "ZWISCHEN_AUFTRAEGEN"
    FREIER_TAG = "FREIER_TAG"


class GapStatus(StrEnum):
    OFFEN = "OFFEN"
    BELEGT = "BELEGT"
    ERSETZT = "ERSETZT"
    ABGELAUFEN = "ABGELAUFEN"


class StartChoice(StrEnum):
    STANDORT = "STANDORT"
    LETZTER_ENTLADEORT = "LETZTER_ENTLADEORT"
    HEIMAT = "HEIMAT"


class GapTarget(StrEnum):
    """Where a RUECKFAHRT ends (ARCHITECTURE 6)."""

    NAECHSTE_TOUR = "NAECHSTE_TOUR"
    HEIMAT = "HEIMAT"


class ReturnChoice(StrEnum):
    """How the admin wants the way back planned (J43); None on the tour: not chosen yet, the
    search goes on as with KOMPLETT ("gesucht wird immer")."""

    KOMPLETT = "KOMPLETT"  # with orders all the way: after each order the search goes on
    EIN_AUFTRAG = "EIN_AUFTRAG"  # one order: after the first one the way back is planned
    KEIN_AUFTRAG = "KEIN_AUFTRAG"  # no order: the way back is not searched


class GapSkipReason(StrEnum):
    """Why a wanted gap was not derived; reported, never silently dropped."""

    NOT_IN_STAGE_1 = "NOT_IN_STAGE_1"  # gap type follows in a later stage
    NO_DELIVERY_STOP = "NO_DELIVERY_STOP"
    START_POINT_UNKNOWN = "START_POINT_UNKNOWN"
    NEXT_TOUR_UNKNOWN = "NEXT_TOUR_UNKNOWN"  # tour times unknown, the order of tours is open
    NO_TARGET = "NO_TARGET"  # neither a next tour nor a home location
    TARGET_POINT_UNKNOWN = "TARGET_POINT_UNKNOWN"
    RETURN_NOT_WANTED = "RETURN_NOT_WANTED"  # J43: "kein Auftrag" on the way back
    RETURN_FILLED = "RETURN_FILLED"  # J43, J44: "nur ein Auftrag" and one is taken


class StopPlan(BaseModel):
    """A stop of a main tour as the domain core sees it. `None` means unknown.

    Stops of an order taken into the tour carry the origin ZWISCHENTOUR and their candidate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    sequence: int = Field(ge=1)
    stop_type: StopType
    location: Location | None  # unknown only for a provisional order (OrderStop)
    point: GeoPoint | None
    window_start: AwareDatetime | None
    window_end: AwareDatetime | None
    load_change_kg: int | None = None
    load_change_ldm: Decimal | None = None
    origin: StopOrigin = StopOrigin.HAUPTTOUR
    candidate_id: uuid.UUID | None = None


class OrderStop(BaseModel):
    """Loading or unloading place of an order as the offer gave it when it was taken."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    location: Location | None
    point: GeoPoint | None
    window_start: AwareDatetime | None
    window_end: AwareDatetime | None


class OrderPlan(BaseModel):
    """An order of a tour: an offer taken over with "Übernehme ich" (J44). `None` is unknown."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidate_id: uuid.UUID
    pickup: OrderStop
    delivery: OrderStop
    weight_kg: int | None
    loading_meters: Decimal | None


class TourPlan(BaseModel):
    """A main tour with its stops in order of `sequence`.

    `orders` are the orders planned provisionally after the tour, in the order they were taken
    (J44); orders taken into the tour are part of `stops`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: uuid.UUID
    vehicle_id: uuid.UUID
    status: TourStatus
    gap_types: tuple[GapType, ...] | None
    stops: tuple[StopPlan, ...] = Field(min_length=1)
    return_choice: ReturnChoice | None = None
    orders: tuple[OrderPlan, ...] = ()

    @field_validator("stops")
    @classmethod
    def _ordered_unique_sequences(cls, stops: tuple[StopPlan, ...]) -> tuple[StopPlan, ...]:
        ordered = tuple(sorted(stops, key=lambda stop: stop.sequence))
        if len({stop.sequence for stop in ordered}) != len(ordered):
            raise ValueError("stop sequences must be unique")
        return ordered


class GapDraft(BaseModel):
    """A derived gap before it is stored (DATA_MODEL 3.4); the line comes from routing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    gap_type: GapType
    target: GapTarget
    start_location: Location
    end_location: Location
    start_point: GeoPoint
    end_point: GeoPoint
    earliest_start: AwareDatetime | None
    latest_end: AwareDatetime | None
    free_kg: int | None
    free_ldm: Decimal | None


class SkippedGap(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    gap_type: GapType
    reason: GapSkipReason


class GapDerivation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    gaps: tuple[GapDraft, ...] = ()
    skipped: tuple[SkippedGap, ...] = ()


class GapPlan(BaseModel):
    """A stored gap as the domain core sees it (DATA_MODEL 3.4). `None` means unknown, except
    `latest_end`, where None means "no deadline" (RUECKFAHRT home)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: uuid.UUID
    tour_id: uuid.UUID | None
    vehicle_id: uuid.UUID
    gap_type: GapType
    status: GapStatus
    start_location: Location
    end_location: Location
    start_point: GeoPoint
    end_point: GeoPoint
    earliest_start: AwareDatetime | None
    latest_end: AwareDatetime | None
    free_kg: int | None
    free_ldm: Decimal | None


# --- input of the web app (WP 2.3) ---------------------------------------------------------------

# Plausibility limits of the tour form (validation, no business values; like I74 for vehicles).
TOUR_WEIGHT_KG_BOUNDS = (1, 100_000)
TOUR_LOADING_METERS_BOUNDS = (Decimal("0.01"), Decimal("99.99"))
SOURCE_REF_MAX_LENGTH = 64
SOURCE_REF_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9 ._/:#-]*$"
RESERVED_SOURCE_REF_PREFIX = "SEED:"  # the seed finds its tours by this prefix
# Gap types a tour can choose; FREIER_TAG belongs to days without a tour (J57), not to a tour.
TOUR_GAP_TYPES = (
    GapType.RUECKFAHRT,
    GapType.ZULADUNG,
    GapType.ANFAHRT,
    GapType.ZWISCHEN_AUFTRAEGEN,
)


class PlaceInput(BaseModel):
    """A stop's place as typed: country and postal code, the city only to pick among several
    places of one postal code. The worker resolves it in `postal_codes` (no free coordinates)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    country: str = Field(pattern=r"^[A-Z]{2}$")
    postal_code: str = Field(min_length=1, max_length=16)
    city: str | None = Field(default=None, max_length=80)


class StopInput(BaseModel):
    """A loading or unloading stop with its time window; `None` means unknown."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    place: PlaceInput
    window_start: AwareDatetime | None = None
    window_end: AwareDatetime | None = None

    @model_validator(mode="after")
    def _window_in_order(self) -> StopInput:
        if (
            self.window_start is not None
            and self.window_end is not None
            and self.window_end < self.window_start
        ):
            raise ValueError("the window must not end before it starts")
        return self


class TourInput(BaseModel):
    """A main tour from the web app: one loading and one unloading stop with the load between
    them (OPEN_QUESTIONS I77). `None` means unknown (RULES.md rule 3)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    vehicle_id: uuid.UUID
    source: TourSource
    source_ref: str | None = Field(
        default=None, max_length=SOURCE_REF_MAX_LENGTH, pattern=SOURCE_REF_PATTERN
    )
    pickup: StopInput
    delivery: StopInput
    weight_kg: int | None = Field(
        default=None, ge=TOUR_WEIGHT_KG_BOUNDS[0], le=TOUR_WEIGHT_KG_BOUNDS[1]
    )
    loading_meters: Decimal | None = Field(
        default=None,
        ge=TOUR_LOADING_METERS_BOUNDS[0],
        le=TOUR_LOADING_METERS_BOUNDS[1],
        max_digits=4,
        decimal_places=2,
    )

    @model_validator(mode="after")
    def _unloading_after_loading(self) -> TourInput:
        loaded = self.pickup.window_start
        unloaded = self.delivery.window_end
        if loaded is not None and unloaded is not None and unloaded < loaded:
            raise ValueError("the unloading must not end before the loading starts")
        return self


class StopDraft(BaseModel):
    """A stop of a main tour before its place is resolved: sequence, type, window, load change."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sequence: int = Field(ge=1)
    stop_type: StopType
    place: PlaceInput
    window_start: AwareDatetime | None
    window_end: AwareDatetime | None
    load_change_kg: int | None
    load_change_ldm: Decimal | None


def stop_drafts(data: TourInput) -> tuple[StopDraft, StopDraft]:
    """Loading (+load) and unloading (-load) stop of the tour; an unknown load stays unknown."""
    minus_kg = -data.weight_kg if data.weight_kg is not None else None
    minus_ldm = -data.loading_meters if data.loading_meters is not None else None
    return (
        StopDraft(
            sequence=1,
            stop_type=StopType.PICKUP,
            place=data.pickup.place,
            window_start=data.pickup.window_start,
            window_end=data.pickup.window_end,
            load_change_kg=data.weight_kg,
            load_change_ldm=data.loading_meters,
        ),
        StopDraft(
            sequence=2,
            stop_type=StopType.DELIVERY,
            place=data.delivery.place,
            window_start=data.delivery.window_start,
            window_end=data.delivery.window_end,
            load_change_kg=minus_kg,
            load_change_ldm=minus_ldm,
        ),
    )


class StopSeed(BaseModel):
    """A stop of an invented seed tour; times are local Europe/Berlin of the reference week."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sequence: int = Field(ge=1)
    stop_type: StopType
    location: Location
    window_start: NaiveDatetime | None = None
    window_end: NaiveDatetime | None = None
    load_change_kg: int | None = None
    load_change_ldm: Decimal | None = Field(default=None, max_digits=5, decimal_places=2)


class TourSeed(BaseModel):
    """An invented main tour from `fixtures/tours/*.yaml` (RULES.md rule 5)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(pattern=r"^T-\d{2}$")
    vehicle_plate: str = Field(min_length=3)
    gap_types: tuple[GapType, ...] | None = None
    stops: tuple[StopSeed, ...] = Field(min_length=2)

    @field_validator("stops")
    @classmethod
    def _unique_sequences(cls, stops: tuple[StopSeed, ...]) -> tuple[StopSeed, ...]:
        if len({stop.sequence for stop in stops}) != len(stops):
            raise ValueError("stop sequences must be unique")
        return tuple(sorted(stops, key=lambda stop: stop.sequence))
