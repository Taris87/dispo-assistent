"""Telegram enumerations: action sources and results, notifications (DATA_MODEL 3.11, 3.12).

Roles and the action catalogue live in `dispo_assistent.persons.schemas` since WP 2.1 (J61)."""

from __future__ import annotations

from enum import StrEnum


class ActionSource(StrEnum):
    """Where an admin action came from (DATA_MODEL 3.12; ARCHITECTURE 11.4)."""

    TELEGRAM = "TELEGRAM"
    WEB = "WEB"


class ActionResult(StrEnum):
    APPLIED = "APPLIED"
    DUPLICATE = "DUPLICATE"
    DENIED = "DENIED"
    INVALID_STATE = "INVALID_STATE"


class NotificationKind(StrEnum):
    TOUR_KOPF = "TOUR_KOPF"
    TREFFER = "TREFFER"
    PRUEFFALL = "PRUEFFALL"
    FREIER_TAG = "FREIER_TAG"
    WOCHE = "WOCHE"


class NotificationStatus(StrEnum):
    PENDING = "PENDING"
    SENT = "SENT"
    EDITED = "EDITED"
    FAILED = "FAILED"


class TelegramField(StrEnum):
    """Fields a message may show (ARCHITECTURE 9); the released list lives in `telegram.fields`."""

    GAP_TYPE = "gap_type"
    PICKUP_LOCATION = "pickup_location"
    DELIVERY_LOCATION = "delivery_location"
    PICKUP_WINDOW = "pickup_window"
    DELIVERY_WINDOW = "delivery_window"
    WEIGHT_KG = "weight_kg"
    LOADING_METERS = "loading_meters"
    BODY_TYPE = "body_type"
    PRICE = "price"
    REVENUE_PER_KM = "revenue_per_km"
    DETOUR_KM = "detour_km"
    ROUTING_SOURCE = "routing_source"
    REVIEW_HINTS = "review_hints"
    OFFER_REFERENCE = "offer_reference"
    APPROACH_KM = "approach_km"  # J47: unloading place -> new loading place, in /status
