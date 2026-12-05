"""Candidate enumerations (DATA_MODEL 3.8, 5.2) and the value objects of the evaluation."""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from dispo_assistent.core.schemas import GeoPoint
from dispo_assistent.matching.reasons import CheckStage, Reason
from dispo_assistent.offers.schemas import NormalizedOffer


class CandidateStatus(StrEnum):
    VERWORFEN = "VERWORFEN"
    BEREIT = "BEREIT"
    GEMELDET = "GEMELDET"
    ZURUECKGESTELLT = "ZURUECKGESTELLT"
    UEBERNOMMEN = "UEBERNOMMEN"
    ABGELEHNT = "ABGELEHNT"
    IN_TOUR = "IN_TOUR"
    VERGEBEN = "VERGEBEN"
    ABGELAUFEN = "ABGELAUFEN"
    ZURUECKGEZOGEN = "ZURUECKGEZOGEN"  # J44, J71: the last order taken over was withdrawn


class CandidateOutcome(StrEnum):
    TREFFER = "TREFFER"
    PRUEFFALL = "PRUEFFALL"
    VERWORFEN = "VERWORFEN"


class ExclusionScope(StrEnum):
    """`exclusions.scope` (DATA_MODEL 3.9): "Nur diese Tour" covers every gap of the main tour,
    recalculated ones included (J75); "Alle Fahrzeuge" every gap of every vehicle."""

    TOUR = "TOUR"
    ALLE = "ALLE"


class RejectionScope(StrEnum):
    """`rejection_stats.scope` (DATA_MODEL 3.17): the answer to "Ausschließen?"."""

    TOUR = "TOUR"
    ALLE = "ALLE"
    KEIN_AUSSCHLUSS = "KEIN_AUSSCHLUSS"


class RejectionReason(StrEnum):
    """The optional reason after "Ablehnen" (J30; DATA_MODEL 3.17); OHNE: skipped or not given."""

    PREIS = "PREIS"
    ZEIT = "ZEIT"
    STRECKE = "STRECKE"
    ANBIETER = "ANBIETER"
    SONSTIGES = "SONSTIGES"
    OHNE = "OHNE"


class ExclusionRule(BaseModel):
    """One stored exclusion of an offer: for one main tour or for all vehicles."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scope: ExclusionScope
    tour_id: uuid.UUID | None

    @model_validator(mode="after")
    def _tour_for_tour_scope(self) -> ExclusionRule:
        if (self.scope is ExclusionScope.TOUR) != (self.tour_id is not None):
            raise ValueError("a tour exclusion names its tour, an exclusion for all none")
        return self


class RuleSettings(BaseModel):
    """The setting values the rules use (DATA_MODEL 3.13), read once per gap and search run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    corridor_max_distance_km: float = Field(gt=0)
    detour_max_km: float = Field(ge=0)
    detour_max_percent: float = Field(ge=0)
    pickup_buffer: timedelta
    delivery_buffer: timedelta
    exclude_dangerous_goods: bool
    height_check_cm: int = Field(ge=0)
    workday: timedelta  # C17: length of a working day (J48, J73)
    min_remaining: timedelta  # C18: remainder of the day from which a further tour fits


class WeightLight(StrEnum):
    """Total weight with the further load (J49, J74): green within F.1, red above it."""

    GRUEN = "GRUEN"
    ROT = "ROT"
    UNBEKANNT = "UNBEKANNT"


class WeightCheck(BaseModel):
    """The light with its figures; `None` where a value is unknown."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    light: WeightLight
    total_kg: int | None
    limit_kg: int | None


class OfferForMatching(BaseModel):
    """A stored offer with its points from the postal-code table (`None`: unknown)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    offer_id: uuid.UUID
    offer: NormalizedOffer
    pickup_point: GeoPoint | None
    delivery_point: GeoPoint | None


class CorridorPosition(BaseModel):
    """Where loading and unloading place lie relative to the gap line (PostGIS, ARCHITECTURE 8).

    Distances in metres on the spheroid; fractions from 0 (gap start) to 1 (gap end).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    pickup_distance_m: float = Field(ge=0)
    delivery_distance_m: float = Field(ge=0)
    pickup_fraction: float = Field(ge=0, le=1)
    delivery_fraction: float = Field(ge=0, le=1)


class RouteRequest(BaseModel):
    """The two routes stage 4 needs: the gap alone and the gap through pickup and delivery."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base: tuple[GeoPoint, GeoPoint]
    via: tuple[GeoPoint, GeoPoint, GeoPoint, GeoPoint]


class Assessment(BaseModel):
    """Result of stages 1 to 3. `route_request` is set when stage 4 has to route."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reasons: tuple[Reason, ...]
    discarded_at: CheckStage | None
    corridor_distance_m: int | None
    route_request: RouteRequest | None


class Evaluation(BaseModel):
    """The complete evaluation of one offer for one gap (DATA_MODEL 3.8)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: CandidateOutcome
    reasons: tuple[Reason, ...]
    discarded_at: CheckStage | None
    corridor_distance_m: int | None = None
    detour_m: int | None = None
    detour_s: int | None = None
    approach_m: int | None = None  # gap start (last unloading) -> loading place
    approach_s: int | None = None
    loaded_m: int | None = None
    revenue_per_km_eur: Decimal | None = None
    time_slack_s: int | None = None
    rank_score: Decimal | None = None
    routing_provider: str | None = None
