"""Contract of the `FreightSearch` port (ARCHITECTURE 12, 18).

Every implementation runs this suite: today the mock, from stage 4 the real client against
recorded responses. The suite also guards RULES.md rule 1: the exchange adapter offers searching
and looking up only.
"""

import importlib
import inspect
import pkgutil
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import pytest

import dispo_assistent.exchange
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.exchange.protocols import FreightSearch
from dispo_assistent.exchange.schemas import MAX_RESULTS_PER_PAGE, FreightOfferSearch

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
READ_ONLY_OPERATIONS = {"find_offers", "lookup_offer"}
# Name parts that would suggest a writing operation (booking, contacting, publishing, quoting).
WRITE_WORDS = frozenset(
    {
        "accept",
        "book",
        "booking",
        "contact",
        "create",
        "delete",
        "modify",
        "negotiate",
        "post",
        "publish",
        "put",
        "quote",
        "send",
        "update",
        "withdraw",
    }
)
_NAME_PARTS = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")

Implementation = Callable[[], FreightSearch]


def mock_search() -> FreightSearch:
    return MockFreightSearch(FixedClock(NOW), ROOT / "fixtures" / "exchange" / "freight-offers")


IMPLEMENTATIONS = [pytest.param(mock_search, id="mock")]


@pytest.fixture(params=IMPLEMENTATIONS)
def search(request: pytest.FixtureRequest) -> FreightSearch:
    factory: Implementation = request.param
    return factory()


def test_implements_the_port(search: FreightSearch) -> None:
    assert isinstance(search, FreightSearch)
    assert search.provider in {"mock", "exchange"}
    assert search.deep_link_hosts


def test_offers_no_operation_besides_search_and_lookup(search: FreightSearch) -> None:
    operations = {
        name
        for name, member in inspect.getmembers(type(search), callable)
        if not name.startswith("_")
    }
    assert operations == READ_ONLY_OPERATIONS


def test_the_port_itself_declares_only_read_operations() -> None:
    operations = {
        name
        for name, member in inspect.getmembers(FreightSearch, inspect.isfunction)
        if not name.startswith("_")
    }
    assert operations == READ_ONLY_OPERATIONS


def test_no_public_name_in_the_exchange_package_suggests_writing() -> None:
    names: set[str] = set()
    for module_info in pkgutil.walk_packages(
        dispo_assistent.exchange.__path__, dispo_assistent.exchange.__name__ + "."
    ):
        module = importlib.import_module(module_info.name)
        for name, member in vars(module).items():
            if name.startswith("_") or getattr(member, "__module__", None) != module.__name__:
                continue
            names.add(name)
            if inspect.isclass(member):
                names.update(attr for attr in vars(member) if not attr.startswith("_"))
    offending = sorted(
        name for name in names if {part.lower() for part in _NAME_PARTS.findall(name)} & WRITE_WORDS
    )
    assert names
    assert offending == []


async def test_search_pages_are_consistent(
    search: FreightSearch, freight_profile: Callable[..., FreightOfferSearch]
) -> None:
    profile = freight_profile()
    seen: list[str] = []
    page_number = 0
    while True:
        page = await search.find_offers(profile, page_number)
        assert page.page == page_number
        assert len(page.offers) <= MAX_RESULTS_PER_PAGE
        for offer in page.offers:
            assert offer.public_id == offer.payload["id"]
            assert offer.fetched_at.tzinfo is not None
        seen.extend(offer.public_id for offer in page.offers)
        if not page.has_more:
            break
        page_number += 1
    assert seen
    assert len(seen) == len(set(seen))


async def test_deep_links_use_https_and_a_declared_host(
    search: FreightSearch, freight_profile: Callable[..., FreightOfferSearch]
) -> None:
    page = await search.find_offers(freight_profile(), 0)
    links = [offer.payload["deeplink"] for offer in page.offers if "deeplink" in offer.payload]
    assert links
    for link in links:
        parts = urlsplit(link)
        assert parts.scheme == "https"
        assert parts.hostname in search.deep_link_hosts


async def test_lookup_finds_what_the_search_returned(
    search: FreightSearch, freight_profile: Callable[..., FreightOfferSearch]
) -> None:
    page = await search.find_offers(freight_profile(), 0)
    first = page.offers[0]
    found = await search.lookup_offer(first.public_id)
    assert found is not None
    assert found.public_id == first.public_id
    assert await search.lookup_offer("MOCK-does-not-exist") is None


async def test_negative_pages_are_refused(
    search: FreightSearch, freight_profile: Callable[..., FreightOfferSearch]
) -> None:
    with pytest.raises(ValueError, match="page"):
        await search.find_offers(freight_profile(), -1)
