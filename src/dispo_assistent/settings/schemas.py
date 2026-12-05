"""Settings enumerations (DATA_MODEL 3.13)."""

from __future__ import annotations

from enum import StrEnum


class SettingScope(StrEnum):
    GLOBAL = "GLOBAL"
    VEHICLE = "VEHICLE"
    TOUR = "TOUR"


class AfterLoadingDay(StrEnum):
    STEHEN_LASSEN = "STEHEN_LASSEN"
    KUERZEN = "KUERZEN"
