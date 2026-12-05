"""Chooses the Freight Exchange search from the technical configuration (EXCHANGE_PROVIDER)."""

from __future__ import annotations

from dispo_assistent.core.clock import Clock
from dispo_assistent.core.config import Settings
from dispo_assistent.core.errors import NotConfiguredError
from dispo_assistent.core.localtime import local_date
from dispo_assistent.exchange.mock import MockFreightSearch, shift_days_for
from dispo_assistent.exchange.protocols import FreightSearch


def build_freight_search(config: Settings, clock: Clock) -> FreightSearch:
    """The mock until the exchange operator approves the real client (stage 4); `official` is
    refused until then.

    The mock moves its fixture dates so that the reference day is today (Europe/Berlin).
    """
    if config.exchange_provider == "mock":
        return MockFreightSearch(clock, shift_days=shift_days_for(local_date(clock.now())))
    raise NotConfiguredError(
        "EXCHANGE_PROVIDER=official needs the stage-4 client and the exchange's written approval"
    )
