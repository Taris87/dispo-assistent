"""Offer enumerations (DATA_MODEL 4.7) and the normalised offer the domain core works with."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from dispo_assistent.core.schemas import Location
from dispo_assistent.exchange.schemas import Provider


class DataQualityFlag(StrEnum):
    COMPLETE = "COMPLETE"
    MISSING_WEIGHT = "MISSING_WEIGHT"
    MISSING_LDM = "MISSING_LDM"
    MISSING_DIMENSIONS = "MISSING_DIMENSIONS"
    MISSING_PRICE = "MISSING_PRICE"
    MISSING_DATES = "MISSING_DATES"
    MISSING_LOCATION = "MISSING_LOCATION"
    CONTRADICTORY = "CONTRADICTORY"
    UNPARSEABLE_FIELD = "UNPARSEABLE_FIELD"
    CURRENCY_UNKNOWN = "CURRENCY_UNKNOWN"
    POSTAL_CODE_PARTIAL = "POSTAL_CODE_PARTIAL"
    POSTAL_CODE_UNKNOWN = "POSTAL_CODE_UNKNOWN"


class NormalizedOffer(BaseModel):
    """An offer in fixed units (DATA_MODEL 3.6). `None` means unknown (RULES.md rule 3).

    Points are not part of it: they come from the postal-code table when the offer is stored.
    `unparseable_fields` names the raw fields behind UNPARSEABLE_FIELD, without their content.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: Provider
    public_id: str = Field(min_length=1)
    public_id_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    deep_link: str | None
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    pickup_location: Location | None
    delivery_location: Location | None
    pickup_window_start: AwareDatetime | None
    pickup_window_end: AwareDatetime | None
    delivery_window_start: AwareDatetime | None
    delivery_window_end: AwareDatetime | None
    weight_kg: int | None = Field(ge=0)
    loading_meters: Decimal | None = Field(ge=0, max_digits=5, decimal_places=2)
    length_cm: int | None = None
    width_cm: int | None = None
    height_cm: int | None = None
    pallets: int | None = None
    pieces: int | None = None
    required_body_types: tuple[str, ...]
    required_equipment: tuple[str, ...]
    dangerous_goods: bool | None
    price_amount: Decimal | None = Field(gt=0, max_digits=12, decimal_places=2)
    price_currency: str | None = Field(pattern=r"^[A-Z]{3}$")
    provider_company_ref: str | None = None
    free_text: str | None
    data_quality: tuple[DataQualityFlag, ...] = Field(min_length=1)
    unparseable_fields: tuple[str, ...]
    fetched_at: AwareDatetime
    retention_until: AwareDatetime
    normalizer_version: str = Field(min_length=1)
