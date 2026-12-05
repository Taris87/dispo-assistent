"""Chooses the routing provider from the technical configuration."""

from __future__ import annotations

from dispo_assistent.core.config import Settings
from dispo_assistent.routing.mock import NoRoutingProvider
from dispo_assistent.routing.ors import OrsProvider
from dispo_assistent.routing.protocols import RoutingProvider


def build_routing_provider(config: Settings) -> RoutingProvider:
    """ORS when ORS_API_KEY is set; otherwise no route is available, lines stay empty, nothing
    is estimated and the worker retries at every Takt (RULES.md rule 4)."""
    if config.ors_api_key is None:
        return NoRoutingProvider()
    return OrsProvider.create(base_url=config.ors_base_url, api_key=config.ors_api_key)


async def close_routing_provider(provider: RoutingProvider) -> None:
    """Release the HTTP client of a provider that has one."""
    if isinstance(provider, OrsProvider):
        await provider.aclose()
