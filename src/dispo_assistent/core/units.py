"""Unit conversions with fixed units (DATA_MODEL: weight kg as integer)."""

from __future__ import annotations

from decimal import Decimal

_KG_PER_TONNE = Decimal(1000)


def tonnes_to_kg(tonnes: Decimal) -> int:
    """Exact conversion; refuses values that are negative, not finite or not whole kilograms."""
    if not tonnes.is_finite() or tonnes < 0:
        raise ValueError(f"tonnes must be a finite, non-negative number, got {tonnes}")
    kilograms = tonnes * _KG_PER_TONNE
    if kilograms != kilograms.to_integral_value():
        raise ValueError(f"tonnes value {tonnes} is not a whole number of kilograms")
    return int(kilograms)
