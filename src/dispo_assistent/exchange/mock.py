"""Mock of the Freight Exchange search, fed by invented fixtures (ARCHITECTURE 12, J9).

Each file in `fixtures/exchange/freight-offers/` is one freight offer exactly as it appears in the
`payload` list of a Find Freight Offers response. Ids start with `MOCK-`, deep links
point to `mock.exchange.test`, and like the real search the offers carry no contact person.

What the mock evaluates of a search (assumption, OPEN_QUESTIONS I29): the loading-date interval,
the bounds on the creation time, sorting and paging. It ignores start and destination areas,
weight, length and vehicle properties, so that every scenario reaches the corridor filter and the
hard rules. The real search returns fewer offers; the local rules must hold either way.

Fixture dates are written for the reference week starting `FIXTURE_REFERENCE_DATE`. With
`shift_days` the mock moves every date by whole days, so the scenarios stay current in dev.
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from dispo_assistent.core.clock import Clock
from dispo_assistent.core.errors import InvalidResponse
from dispo_assistent.exchange.schemas import (
    MAX_RESULTS_PER_PAGE,
    FreightOfferSearch,
    OfferPage,
    Provider,
    RawOffer,
    search_request_body,
)

DEFAULT_FIXTURES_DIR = Path("fixtures") / "exchange" / "freight-offers"
FIXTURE_REFERENCE_DATE = date(2026, 12, 7)  # Monday of the reference week ("D0")
MOCK_ID_PREFIX = "MOCK-"
MOCK_DEEP_LINK_HOST = "mock.exchange.test"


def shift_days_for(today: date) -> int:
    """Days to move the fixtures so that the reference day becomes `today`."""
    return (today - FIXTURE_REFERENCE_DATE).days


def load_fixture_offers(directory: Path = DEFAULT_FIXTURES_DIR) -> list[dict[str, Any]]:
    """All fixture offers in file-name order; refuses files that a mock must not serve."""
    offers: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in sorted(directory.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise InvalidResponse(f"{path.name}: not valid JSON") from error
        if not isinstance(payload, dict):
            raise InvalidResponse(f"{path.name}: a freight offer must be a JSON object")
        public_id = payload.get("id")
        if not isinstance(public_id, str) or not public_id.startswith(MOCK_ID_PREFIX):
            raise InvalidResponse(
                f"{path.name}: id must be a string starting with {MOCK_ID_PREFIX}"
            )
        if public_id in seen:
            raise InvalidResponse(f"{path.name}: duplicate id {public_id}")
        seen.add(public_id)
        offers.append(payload)
    return offers


def _parse_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _parse_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _format_datetime(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _loading_places(payload: dict[str, Any]) -> list[dict[str, Any]]:
    places = payload.get("loadingPlaces")
    if not isinstance(places, list):
        return []
    return [place for place in places if isinstance(place, dict)]


def shift_offer_dates(payload: dict[str, Any], days: int) -> dict[str, Any]:
    """A copy with loading dates and creation time moved by `days`; unparseable values stay."""
    shifted = copy.deepcopy(payload)
    if days == 0:
        return shifted
    delta = timedelta(days=days)
    for place in _loading_places(shifted):
        for key in ("earliestLoadingDate", "latestLoadingDate"):
            parsed = _parse_date(place.get(key))
            if parsed is not None:
                place[key] = (parsed + delta).isoformat()
    created = _parse_datetime(shifted.get("creationDateTime"))
    if created is not None:
        shifted["creationDateTime"] = _format_datetime(created + delta)
    return shifted


def _first_loading_dates(payload: dict[str, Any]) -> tuple[date | None, date | None]:
    """Earliest and latest date of the first place; a single known date stands for both."""
    places = _loading_places(payload)
    if not places:
        return None, None
    earliest = _parse_date(places[0].get("earliestLoadingDate"))
    latest = _parse_date(places[0].get("latestLoadingDate"))
    return earliest or latest, latest or earliest


def _matches(payload: dict[str, Any], profile: FreightOfferSearch) -> bool:
    created = _parse_datetime(payload.get("creationDateTime"))
    if created is not None:
        if created > profile.inclusive_right_upper_bound_date_time:
            return False
        lower = profile.exclusive_left_lower_bound_date_time
        if lower is not None and created <= lower:
            return False
    if profile.loading_date is not None:
        earliest, latest = _first_loading_dates(payload)
        if earliest is not None and latest is not None:
            interval = profile.loading_date
            if latest < interval.start or earliest > interval.end:
                return False
    return True


def _sort_value(payload: dict[str, Any], field: str) -> str | None:
    if field == "creationDateTime":
        created = _parse_datetime(payload.get("creationDateTime"))
        return _format_datetime(created) if created is not None else None
    earliest, _ = _first_loading_dates(payload)
    return earliest.isoformat() if earliest is not None else None


def _sorted(offers: list[dict[str, Any]], field: str, ascending: bool) -> list[dict[str, Any]]:
    """Stable sort by `field`; offers without a value come last in either direction."""
    known = [offer for offer in offers if _sort_value(offer, field) is not None]
    unknown = [offer for offer in offers if _sort_value(offer, field) is None]
    known.sort(key=lambda offer: str(_sort_value(offer, field)), reverse=not ascending)
    return known + unknown


class MockFreightSearch:
    """Serves the fixture offers through the `FreightSearch` port. Read-only like the port."""

    def __init__(
        self, clock: Clock, directory: Path = DEFAULT_FIXTURES_DIR, *, shift_days: int = 0
    ) -> None:
        self._clock = clock
        self._offers = [
            shift_offer_dates(offer, shift_days) for offer in load_fixture_offers(directory)
        ]
        self.sent_requests: list[dict[str, Any]] = []

    @property
    def provider(self) -> Provider:
        return Provider.MOCK

    @property
    def deep_link_hosts(self) -> frozenset[str]:
        return frozenset({MOCK_DEEP_LINK_HOST})

    async def find_offers(self, profile: FreightOfferSearch, page: int) -> OfferPage:
        self.sent_requests.append(search_request_body(profile, page))
        hits = sorted(
            (offer for offer in self._offers if _matches(offer, profile)),
            key=lambda offer: str(offer["id"]),
        )
        # Default order of the real search: ascending by loading date.
        steps = [(s.field, s.ascending) for s in profile.sortings or ()] or [("loadingDate", True)]
        for field, ascending in reversed(steps):
            hits = _sorted(hits, field, ascending)
        start = page * MAX_RESULTS_PER_PAGE
        fetched_at = self._clock.now()
        return OfferPage(
            page=page,
            offers=tuple(
                RawOffer.from_payload(copy.deepcopy(offer), fetched_at)
                for offer in hits[start : start + MAX_RESULTS_PER_PAGE]
            ),
            has_more=start + MAX_RESULTS_PER_PAGE < len(hits),
        )

    async def lookup_offer(self, public_id: str) -> RawOffer | None:
        for offer in self._offers:
            if offer["id"] == public_id:
                return RawOffer.from_payload(copy.deepcopy(offer), self._clock.now())
        return None
