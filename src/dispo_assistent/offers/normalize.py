"""Normalisation of raw freight exchange offers into fixed units (DATA_MODEL 3.6).

Pure: no database, no network, no clock. The time of retrieval comes with the raw offer.

Every field is read on its own. A missing field becomes `None` with its MISSING_* flag; a field
that is present but unreadable becomes `None` with UNPARSEABLE_FIELD and its path in
`unparseable_fields`. One bad field never discards the offer. The assumptions behind the mapping
are recorded in OPEN_QUESTIONS I24 to I28.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from dispo_assistent.core.localtime import end_of_local_day, local_date
from dispo_assistent.core.schemas import Location, LocationPrecision
from dispo_assistent.core.units import tonnes_to_kg
from dispo_assistent.exchange.schemas import (
    ACCEPTED_CURRENCIES,
    BODY_TO_OWN,
    EQUIPMENT_TO_OWN,
    LoadingType,
    Provider,
    RawOffer,
    VehicleBody,
    VehicleEquipment,
)
from dispo_assistent.offers.schemas import DataQualityFlag, NormalizedOffer
from dispo_assistent.vehicles.schemas import BodyType, Equipment

NORMALIZER_VERSION = "exchange-v3/1"

# I27: dates and times of a loading place are local time of its country. Only countries with a
# single time zone on the European mainland are listed; elsewhere the window stays unknown.
COUNTRY_TIME_ZONES: Mapping[str, str] = {
    "AD": "Europe/Andorra", "AL": "Europe/Tirane", "AT": "Europe/Vienna",
    "BA": "Europe/Sarajevo", "BE": "Europe/Brussels", "BG": "Europe/Sofia",
    "BY": "Europe/Minsk", "CH": "Europe/Zurich", "CZ": "Europe/Prague",
    "DE": "Europe/Berlin", "DK": "Europe/Copenhagen", "EE": "Europe/Tallinn",
    "ES": "Europe/Madrid", "FI": "Europe/Helsinki", "FR": "Europe/Paris",
    "GB": "Europe/London", "GI": "Europe/Gibraltar", "GR": "Europe/Athens",
    "HR": "Europe/Zagreb", "HU": "Europe/Budapest", "IE": "Europe/Dublin",
    "IT": "Europe/Rome", "LI": "Europe/Vaduz", "LT": "Europe/Vilnius",
    "LU": "Europe/Luxembourg", "LV": "Europe/Riga", "MC": "Europe/Monaco",
    "MD": "Europe/Chisinau", "ME": "Europe/Podgorica", "MK": "Europe/Skopje",
    "NL": "Europe/Amsterdam", "NO": "Europe/Oslo", "PL": "Europe/Warsaw",
    "PT": "Europe/Lisbon", "RO": "Europe/Bucharest", "RS": "Europe/Belgrade",
    "SE": "Europe/Stockholm", "SI": "Europe/Ljubljana", "SK": "Europe/Bratislava",
    "SM": "Europe/San_Marino", "TR": "Europe/Istanbul", "UA": "Europe/Kyiv",
    "VA": "Europe/Vatican",
}  # fmt: skip

_MAX_DEEP_LINK_LENGTH = 100  # "deeplink": <= 100 characters
_MAX_CITY_LENGTH = 100  # "Address.city": <= 100 characters
_TWO_DECIMALS = Decimal("0.01")
_MAX_TONNES_OR_METRES = Decimal("99.99")
_MIN_PRICE = Decimal("0.01")
_MAX_PRICE = Decimal("999999999.99")
_COUNTRY = re.compile(r"[A-Z]{2}")
_DE_POSTAL_CODE = re.compile(r"\d{5}")
_DE_POSTAL_AREA = re.compile(r"\d{1,4}")
_FOREIGN_POSTAL_CODE = re.compile(r"[A-Z0-9][A-Z0-9 -]{1,9}")
_TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


@dataclass
class _Findings:
    flags: set[DataQualityFlag] = field(default_factory=set)
    unparseable: list[str] = field(default_factory=list)

    def missing(self, *flags: DataQualityFlag) -> None:
        self.flags.update(flags)

    def unreadable(self, path: str) -> None:
        self.flags.add(DataQualityFlag.UNPARSEABLE_FIELD)
        if path not in self.unparseable:
            self.unparseable.append(path)


@dataclass(frozen=True)
class _Place:
    location: Location | None
    window_start: datetime | None
    window_end: datetime | None
    last_date: date | None


_UNKNOWN_PLACE = _Place(None, None, None, None)


def _ordered(flags: set[DataQualityFlag]) -> tuple[DataQualityFlag, ...]:
    """Flags in catalogue order; COMPLETE only when nothing else applies."""
    flags = flags - {DataQualityFlag.COMPLETE}
    if not flags:
        return (DataQualityFlag.COMPLETE,)
    return tuple(flag for flag in DataQualityFlag if flag in flags)


def _two_decimals(value: object, minimum: Decimal, maximum: Decimal) -> Decimal | None:
    """A JSON number with at most two decimals within the bounds, else None."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = Decimal(str(value))
    if not number.is_finite() or not minimum <= number <= maximum:
        return None
    if number != number.quantize(_TWO_DECIMALS):
        return None
    return number.quantize(_TWO_DECIMALS)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _weight_kg(payload: Mapping[str, Any], findings: _Findings) -> int | None:
    value = payload.get("weight_t")
    if value is None:
        findings.missing(DataQualityFlag.MISSING_WEIGHT)
        return None
    tonnes = _two_decimals(value, Decimal(0), _MAX_TONNES_OR_METRES)
    if tonnes is None:
        findings.unreadable("weight_t")
        return None
    return tonnes_to_kg(tonnes)


def _loading_meters(payload: Mapping[str, Any], findings: _Findings) -> Decimal | None:
    """I24: `length_m` is the loading length in metres, i.e. the loading meters."""
    value = payload.get("length_m")
    if value is None:
        findings.missing(DataQualityFlag.MISSING_LDM)
        return None
    metres = _two_decimals(value, Decimal(0), _MAX_TONNES_OR_METRES)
    if metres is None:
        findings.unreadable("length_m")
    return metres


def _price(payload: Mapping[str, Any], findings: _Findings) -> tuple[Decimal | None, str | None]:
    price = payload.get("price")
    if price is None:
        findings.missing(DataQualityFlag.MISSING_PRICE)
        return None, None
    if not isinstance(price, dict):
        findings.unreadable("price")
        return None, None
    amount = _two_decimals(price.get("amount"), _MIN_PRICE, _MAX_PRICE)
    if amount is None:
        findings.unreadable("price.amount")
        return None, None
    currency = price.get("currency")
    if not isinstance(currency, str) or currency not in ACCEPTED_CURRENCIES:
        findings.missing(DataQualityFlag.CURRENCY_UNKNOWN)
        return amount, None
    return amount, currency


def _deep_link(
    payload: Mapping[str, Any], hosts: frozenset[str], findings: _Findings
) -> str | None:
    """Only `https`, no credentials, no port, host on the source's allow list (SECURITY 4.8)."""
    link = payload.get("deeplink")
    if link is None:
        return None
    allowed = {host.lower() for host in hosts}
    if isinstance(link, str) and len(link) <= _MAX_DEEP_LINK_LENGTH:
        parts = urlsplit(link)
        try:
            port = parts.port
        except ValueError:
            port = -1
        if (
            parts.scheme == "https"
            and parts.username is None
            and parts.password is None
            and port is None
            and (parts.hostname or "") in allowed
        ):
            return link
    findings.unreadable("deeplink")
    return None


def _location(address: object, path: str, findings: _Findings) -> Location | None:
    if address is None:
        findings.missing(DataQualityFlag.MISSING_LOCATION)
        return None
    if not isinstance(address, dict):
        findings.unreadable(path)
        return None
    country = address.get("country")
    postal_code = address.get("postalCode")
    if country is None or postal_code is None or postal_code == "":
        findings.missing(DataQualityFlag.MISSING_LOCATION)
        return None
    if not isinstance(country, str) or not _COUNTRY.fullmatch(country):
        findings.unreadable(f"{path}.country")
        return None
    if not isinstance(postal_code, str):
        findings.unreadable(f"{path}.postalCode")
        return None
    postal_code = postal_code.strip()
    precision = LocationPrecision.POSTAL_CODE
    if country == "DE":
        if _DE_POSTAL_AREA.fullmatch(postal_code):
            precision = LocationPrecision.POSTAL_AREA
            findings.missing(DataQualityFlag.POSTAL_CODE_PARTIAL)
        elif not _DE_POSTAL_CODE.fullmatch(postal_code):
            findings.unreadable(f"{path}.postalCode")
            return None
    elif not _FOREIGN_POSTAL_CODE.fullmatch(postal_code):
        findings.unreadable(f"{path}.postalCode")
        return None
    city = address.get("city")
    if city is not None and (not isinstance(city, str) or len(city) > _MAX_CITY_LENGTH):
        findings.unreadable(f"{path}.city")
        city = None
    if isinstance(city, str):
        city = city.strip() or None
    return Location(country=country, postal_code=postal_code, city=city, precision=precision)


def _date(place: Mapping[str, Any], key: str, path: str, findings: _Findings) -> date | None:
    value = place.get(key)
    if value is None:
        return None
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    findings.unreadable(f"{path}.{key}")
    return None


def _time(place: Mapping[str, Any], key: str, path: str, findings: _Findings) -> time | None:
    value = place.get(key)
    if value is None:
        return None
    if isinstance(value, str) and _TIME.fullmatch(value):
        return time.fromisoformat(value)
    findings.unreadable(f"{path}.{key}")
    return None


def _time_zone(address: object) -> ZoneInfo | None:
    country = address.get("country") if isinstance(address, dict) else None
    name = COUNTRY_TIME_ZONES.get(country) if isinstance(country, str) else None
    return ZoneInfo(name) if name is not None else None


def _place(place: object, index: int, role: LoadingType, findings: _Findings) -> _Place:
    path = f"loadingPlaces[{index}]"
    if not isinstance(place, dict):
        findings.unreadable(path)
        findings.missing(DataQualityFlag.MISSING_LOCATION, DataQualityFlag.MISSING_DATES)
        return _UNKNOWN_PLACE
    loading_type = place.get("loadingType")
    if loading_type is not None and loading_type != role:
        findings.missing(DataQualityFlag.CONTRADICTORY)
    location = _location(place.get("address"), f"{path}.address", findings)

    earliest = _date(place, "earliestLoadingDate", path, findings)
    latest = _date(place, "latestLoadingDate", path, findings)
    earliest, latest = earliest or latest, latest or earliest  # a single date stands for both
    start_time = _time(place, "startTime", path, findings)
    end_time = _time(place, "endTime", path, findings)
    if earliest is None or latest is None:
        findings.missing(DataQualityFlag.MISSING_DATES)
        return _Place(location, None, None, None)
    tz = _time_zone(place.get("address"))
    if tz is None:
        findings.unreadable(f"{path}.timezone")
        return _Place(location, None, None, latest)
    start = datetime.combine(earliest, start_time or time(0), tzinfo=tz).astimezone(UTC)
    if end_time is None:
        end = end_of_local_day(latest, tz)  # without a time the whole day counts
    else:
        end = datetime.combine(latest, end_time, tzinfo=tz).astimezone(UTC)
    if start > end:
        findings.missing(DataQualityFlag.CONTRADICTORY)
    return _Place(location, start, end, latest)


def _places(payload: Mapping[str, Any], findings: _Findings) -> tuple[_Place, _Place]:
    """Pickup is the first loading place, delivery the last; places in between are ignored."""
    places = payload.get("loadingPlaces")
    if not isinstance(places, list):
        if places is not None:
            findings.unreadable("loadingPlaces")
        findings.missing(DataQualityFlag.MISSING_LOCATION, DataQualityFlag.MISSING_DATES)
        return _UNKNOWN_PLACE, _UNKNOWN_PLACE
    pickup = _UNKNOWN_PLACE
    delivery = _UNKNOWN_PLACE
    if places:
        pickup = _place(places[0], 0, LoadingType.LOADING, findings)
    if len(places) >= 2:
        last = len(places) - 1
        delivery = _place(places[last], last, LoadingType.UNLOADING, findings)
    if len(places) < 2:
        findings.missing(DataQualityFlag.MISSING_LOCATION, DataQualityFlag.MISSING_DATES)
    if (
        pickup.window_start is not None
        and delivery.window_end is not None
        and delivery.window_end <= pickup.window_start
    ):
        findings.missing(DataQualityFlag.CONTRADICTORY)
    return pickup, delivery


def _vehicle_requirements(
    payload: Mapping[str, Any], findings: _Findings
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    properties = payload.get("vehicleProperties")
    if not isinstance(properties, dict):
        findings.unreadable("vehicleProperties")
        return (), ()

    bodies: set[str] = set()
    body = properties.get("body")
    if not isinstance(body, list) or not body:
        findings.unreadable("vehicleProperties.body")
    else:
        for value in body:
            if isinstance(value, str) and value in VehicleBody:
                bodies.add(BODY_TO_OWN.get(VehicleBody(value), BodyType.OTHER))
            else:
                findings.unreadable("vehicleProperties.body")
                if isinstance(value, str):
                    bodies.add(BodyType.OTHER)

    equipment: set[str] = set()
    required = properties.get("equipment")
    if required is not None and not isinstance(required, list):
        findings.unreadable("vehicleProperties.equipment")
    for value in required if isinstance(required, list) else ():
        if not isinstance(value, str):
            findings.unreadable("vehicleProperties.equipment")
        elif value in VehicleEquipment:
            documented = VehicleEquipment(value)
            equipment.add(EQUIPMENT_TO_OWN.get(documented, documented.value))
        else:
            findings.unreadable("vehicleProperties.equipment")
            equipment.add(value)
    return tuple(sorted(bodies)), tuple(sorted(equipment))


def _free_text(payload: Mapping[str, Any], findings: _Findings) -> str | None:
    """Description and public remark; stored as given and escaped only on output (rule 9)."""
    parts: list[str] = []
    for key in ("freightDescription", "publicRemark"):
        value = payload.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            findings.unreadable(key)
            continue
        if value.strip():
            parts.append(value.strip())
    return "\n".join(parts) or None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _content_hash(fields: Mapping[str, Any]) -> str:
    """SHA-256 over the decision-relevant fields (I32); free text and links do not count."""
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return _sha256(canonical)


def normalize_offer(
    raw: RawOffer, *, source: Provider, deep_link_hosts: frozenset[str]
) -> NormalizedOffer:
    """The normalised offer; never raises for bad content, only flags it."""
    payload = raw.payload
    findings = _Findings()

    pickup, delivery = _places(payload, findings)
    weight_kg = _weight_kg(payload, findings)
    loading_meters = _loading_meters(payload, findings)
    price_amount, price_currency = _price(payload, findings)
    bodies, equipment = _vehicle_requirements(payload, findings)
    deep_link = _deep_link(payload, deep_link_hosts, findings)
    free_text = _free_text(payload, findings)
    dangerous_goods = True if Equipment.ADR in equipment else None  # I25

    loading_day = pickup.last_date or local_date(raw.fetched_at)  # I28
    decisive: dict[str, Any] = {
        "pickup_location": pickup.location.model_dump(mode="json") if pickup.location else None,
        "delivery_location": (
            delivery.location.model_dump(mode="json") if delivery.location else None
        ),
        "pickup_window": [_iso(pickup.window_start), _iso(pickup.window_end)],
        "delivery_window": [_iso(delivery.window_start), _iso(delivery.window_end)],
        "weight_kg": weight_kg,
        "loading_meters": str(loading_meters) if loading_meters is not None else None,
        "dimensions_cm": [None, None, None],
        "pallets": None,
        "pieces": None,
        "required_body_types": list(bodies),
        "required_equipment": list(equipment),
        "dangerous_goods": dangerous_goods,
        "price_amount": str(price_amount) if price_amount is not None else None,
        "price_currency": price_currency,
    }
    return NormalizedOffer(
        source=source,
        public_id=raw.public_id,
        public_id_hash=_sha256(raw.public_id),
        deep_link=deep_link,
        content_hash=_content_hash(decisive),
        pickup_location=pickup.location,
        delivery_location=delivery.location,
        pickup_window_start=pickup.window_start,
        pickup_window_end=pickup.window_end,
        delivery_window_start=delivery.window_start,
        delivery_window_end=delivery.window_end,
        weight_kg=weight_kg,
        loading_meters=loading_meters,
        required_body_types=bodies,
        required_equipment=equipment,
        dangerous_goods=dangerous_goods,
        price_amount=price_amount,
        price_currency=price_currency,
        free_text=free_text,
        data_quality=_ordered(findings.flags),
        unparseable_fields=tuple(findings.unparseable),
        fetched_at=raw.fetched_at,
        retention_until=end_of_local_day(loading_day),
        normalizer_version=NORMALIZER_VERSION,
    )


def mark_unknown_postal_codes(
    offer: NormalizedOffer, *, pickup: bool, delivery: bool
) -> NormalizedOffer:
    """Add POSTAL_CODE_UNKNOWN when a postal code is not in the postal-code table."""
    if not (pickup or delivery):
        return offer
    flags = set(offer.data_quality) | {DataQualityFlag.POSTAL_CODE_UNKNOWN}
    return offer.model_copy(update={"data_quality": _ordered(flags)})
