"""Routing profile from the vehicle (ARCHITECTURE 13, OPEN_QUESTIONS F.1 / B11)."""

from __future__ import annotations

from dispo_assistent.routing.schemas import ProfileKind, RoutingProfile
from dispo_assistent.vehicles.schemas import VehicleProfile

# Legal boundary named in ARCHITECTURE 13: up to 3.5 t technically permissible total mass (F.1)
# the van profile, above it the truck profile. A vehicle class, not a tunable business value.
VAN_PROFILE_MAX_TZGM_KG = 3500


def profile_for(vehicle: VehicleProfile) -> RoutingProfile | None:
    """The profile for the vehicle, or None while F.1 is unknown (then: review case)."""
    if vehicle.tzgm_kg is None:
        return None
    if vehicle.tzgm_kg <= VAN_PROFILE_MAX_TZGM_KG:
        return RoutingProfile(kind=ProfileKind.VAN)
    return RoutingProfile(kind=ProfileKind.TRUCK, weight_kg=vehicle.tzgm_kg)
