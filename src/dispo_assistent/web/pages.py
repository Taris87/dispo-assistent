"""What every page of the web app shows around its content: navigation, date line, greeting
(layout after mockup "Uebersicht", J68)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from dispo_assistent.core.localtime import LOCAL_TIMEZONE

WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
MONTHS = (
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
)


@dataclass(frozen=True)
class NavItem:
    label: str
    href: str
    icon: str
    # Pages of later work packages show as "folgt" instead of a link that leads nowhere.
    available: bool


@dataclass(frozen=True)
class NavSection:
    title: str
    items: tuple[NavItem, ...]


# Stage 2 pages only; Planung, Auswertungen and Systemprotokoll come with stage 3.
NAVIGATION = (
    NavSection(
        "Disposition",
        (
            NavItem("Übersicht", "/", "grid", available=True),
            NavItem("Angebote", "/angebote", "inbox", available=True),
            NavItem("Haupttouren", "/touren", "route", available=True),
        ),
    ),
    NavSection(
        "Verwaltung",
        (
            NavItem("Fahrzeuge", "/fahrzeuge", "truck", available=True),
            NavItem("Einstellungen", "/einstellungen", "sliders", available=True),
        ),
    ),
)


# The navigation bar at the bottom of a phone (J54, ARCHITECTURE 24.4, "Mobil-Uebersicht"):
# "Übersicht" and "Angebote", then "Mehr" with every other page, which opens the PC layout.
BAR = ("/", "/angebote")


def bar_items(navigation: tuple[NavSection, ...] = NAVIGATION) -> tuple[NavItem, ...]:
    return tuple(item for section in navigation for item in section.items if item.href in BAR)


def more_items(navigation: tuple[NavSection, ...] = NAVIGATION) -> tuple[NavItem, ...]:
    return tuple(item for section in navigation for item in section.items if item.href not in BAR)


def date_line(instant: datetime) -> str:
    """„Donnerstag, 3. Dezember 2026 · Stand 07:42“ in Berlin time."""
    local = instant.astimezone(LOCAL_TIMEZONE)
    weekday, month = WEEKDAYS[local.weekday()], MONTHS[local.month - 1]
    return f"{weekday}, {local.day}. {month} {local.year} · Stand {local:%H:%M}"


def greeting(instant: datetime) -> str:
    hour = instant.astimezone(LOCAL_TIMEZONE).hour
    if 5 <= hour < 11:
        return "Guten Morgen"
    if 11 <= hour < 18:
        return "Guten Tag"
    return "Guten Abend"


def initials(display_name: str) -> str:
    letters = [word[0] for word in display_name.split() if word[:1].isalnum()]
    return "".join(letters[:2]).upper() or "?"
