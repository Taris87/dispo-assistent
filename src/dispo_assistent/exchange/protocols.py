"""Ports per exchange interface (ARCHITECTURE 12). Read-only: search and look up, nothing else."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from dispo_assistent.exchange.schemas import FreightOfferSearch, OfferPage, Provider, RawOffer


@runtime_checkable
class FreightSearch(Protocol):
    """Freight Exchange search: find foreign offers and look one up by its public id.

    Implementations: `MockFreightSearch` (fixtures) and, from stage 4 and only with the exchange's
    approval, the real client. Both run against the same contract tests.
    """

    @property
    def provider(self) -> Provider:
        """Which source the offers come from."""
        ...

    @property
    def deep_link_hosts(self) -> frozenset[str]:
        """Hosts this source's deep links may point to; links to other hosts are dropped."""
        ...

    async def find_offers(self, profile: FreightOfferSearch, page: int) -> OfferPage:
        """One page (counted from 0) of at most 30 offers matching `profile`."""
        ...

    async def lookup_offer(self, public_id: str) -> RawOffer | None:
        """The offer with this public id, or None if the source does not (or no longer) know it."""
        ...
