"""Date line, greeting and initials of the page layout (mockup "Uebersicht")."""

from datetime import UTC, datetime

import pytest

from dispo_assistent.web import pages


def test_date_line_in_berlin_time() -> None:
    # 06:42 UTC is 07:42 in Berlin in winter.
    line = pages.date_line(datetime(2026, 12, 3, 6, 42, tzinfo=UTC))
    assert line == "Donnerstag, 3. Dezember 2026 · Stand 07:42"


@pytest.mark.parametrize(
    ("hour_utc", "expected"),
    [(5, "Guten Morgen"), (10, "Guten Tag"), (17, "Guten Abend"), (2, "Guten Abend")],
)
def test_greeting_follows_the_local_hour(hour_utc: int, expected: str) -> None:
    assert pages.greeting(datetime(2026, 12, 3, hour_utc, 0, tzinfo=UTC)) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [("Admin TEST", "AT"), ("admin", "A"), ("Erika Maria Muster", "EM"), ("<>", "?"), ("", "?")],
)
def test_initials(name: str, expected: str) -> None:
    assert pages.initials(name) == expected


def test_navigation_offers_only_stage_two_pages() -> None:
    labels = [item.label for section in pages.NAVIGATION for item in section.items]
    assert labels == ["Übersicht", "Angebote", "Haupttouren", "Fahrzeuge", "Einstellungen"]
    available = [
        item.href for section in pages.NAVIGATION for item in section.items if item.available
    ]
    # every stage 2 page is there since WP 2.8; Planung and the rest follow with stage 3
    assert available == ["/", "/angebote", "/touren", "/fahrzeuge", "/einstellungen"]


def test_the_phone_bar_holds_overview_and_offers_and_more_holds_the_rest() -> None:
    # J54, ARCHITECTURE 24.4, mockup "Mobil-Uebersicht": "Übersicht", "Angebote", "Mehr"
    assert [item.label for item in pages.bar_items()] == ["Übersicht", "Angebote"]
    assert [item.label for item in pages.more_items()] == [
        "Haupttouren",
        "Fahrzeuge",
        "Einstellungen",
    ]


def test_every_page_is_reachable_on_a_phone_exactly_once() -> None:
    everything = [item for section in pages.NAVIGATION for item in section.items]
    on_phone = [*pages.bar_items(), *pages.more_items()]
    assert sorted(on_phone, key=everything.index) == everything
    assert len(set(on_phone)) == len(on_phone)


def test_the_phone_bar_follows_a_changed_navigation() -> None:
    later = pages.NavItem("Planung", "/planung", "calendar", available=False)
    navigation = (
        pages.NavSection("Disposition", (*pages.NAVIGATION[0].items, later)),
        *pages.NAVIGATION[1:],
    )
    assert [item.href for item in pages.bar_items(navigation)] == ["/", "/angebote"]
    assert later in pages.more_items(navigation)
