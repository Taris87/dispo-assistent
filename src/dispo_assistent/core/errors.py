"""Typed adapter errors (ARCHITECTURE 16).

Adapters for the exchange and routing raise only these. The worker logs them and retries at the next
Takt; an adapter error never discards an offer.
"""

from __future__ import annotations


class AdapterError(Exception):
    """Base class of every failure of an external provider or its stand-in."""


class ProviderUnavailable(AdapterError):  # noqa: N818 - name from ARCHITECTURE 16
    """The provider could not be reached or answered with a server error."""


class RateLimited(AdapterError):  # noqa: N818 - name from ARCHITECTURE 16
    """The provider refused the call because a call limit was reached."""


class ResultUnknown(ProviderUnavailable):
    """No answer in time after the request went out: the provider may have carried it out.

    A sent message whose answer timed out may already be in the group, so it is never sent again
    automatically (seen in the Telegram test group on 02.12.2026, OPEN_QUESTIONS I61).
    """


class InvalidResponse(AdapterError):  # noqa: N818 - name from ARCHITECTURE 16
    """The provider answered, but the answer does not have the documented structure."""


class NotConfiguredError(AdapterError):
    """The provider is not configured or not approved for use (e.g. the exchange, unapproved)."""
