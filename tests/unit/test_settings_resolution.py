"""Settings scope resolution: global -> vehicle -> tour, highest version wins (DATA_MODEL 3.13)."""

from uuid import UUID

import pytest

from dispo_assistent.settings.resolve import SettingRow, reaches, resolve
from dispo_assistent.settings.schemas import SettingScope

VEHICLE = UUID("018f0000-0000-7000-8000-000000000001")
OTHER_VEHICLE = UUID("018f0000-0000-7000-8000-000000000002")
TOUR = UUID("018f0000-0000-7000-8000-000000000011")

KEY = "search.interval_min"


def row(
    scope: SettingScope, value: object, version: int, scope_id: UUID | None = None
) -> SettingRow:
    return SettingRow(key=KEY, scope=scope, scope_id=scope_id, value=value, version=version)


def test_global_value_is_used_when_nothing_more_specific_exists() -> None:
    rows = [row(SettingScope.GLOBAL, 30, 1)]
    found = resolve(rows, vehicle_id=VEHICLE, tour_id=TOUR)
    assert found is not None
    assert (found.value, found.version, found.scope) == (30, 1, SettingScope.GLOBAL)


def test_vehicle_scope_overrides_global() -> None:
    rows = [row(SettingScope.GLOBAL, 30, 1), row(SettingScope.VEHICLE, 15, 2, VEHICLE)]
    found = resolve(rows, vehicle_id=VEHICLE)
    assert found is not None
    assert (found.value, found.scope) == (15, SettingScope.VEHICLE)


def test_tour_scope_overrides_vehicle_and_global() -> None:
    rows = [
        row(SettingScope.GLOBAL, 30, 1),
        row(SettingScope.VEHICLE, 15, 2, VEHICLE),
        row(SettingScope.TOUR, 5, 3, TOUR),
    ]
    found = resolve(rows, vehicle_id=VEHICLE, tour_id=TOUR)
    assert found is not None
    assert (found.value, found.scope, found.version) == (5, SettingScope.TOUR, 3)


def test_highest_version_wins_within_a_scope_regardless_of_order() -> None:
    rows = [
        row(SettingScope.GLOBAL, 30, 4),
        row(SettingScope.GLOBAL, 20, 2),
        row(SettingScope.GLOBAL, 10, 9),
    ]
    found = resolve(rows)
    assert found is not None
    assert (found.value, found.version) == (10, 9)


def test_specific_scope_wins_even_with_a_lower_version_than_global() -> None:
    rows = [row(SettingScope.GLOBAL, 30, 9), row(SettingScope.VEHICLE, 15, 2, VEHICLE)]
    found = resolve(rows, vehicle_id=VEHICLE)
    assert found is not None
    assert found.value == 15


def test_rows_for_other_vehicles_or_tours_are_ignored() -> None:
    rows = [
        row(SettingScope.GLOBAL, 30, 1),
        row(SettingScope.VEHICLE, 15, 2, OTHER_VEHICLE),
        row(SettingScope.TOUR, 5, 3, UUID("018f0000-0000-7000-8000-0000000000ff")),
    ]
    found = resolve(rows, vehicle_id=VEHICLE, tour_id=TOUR)
    assert found is not None
    assert found.scope == SettingScope.GLOBAL


def test_vehicle_rows_are_ignored_when_no_vehicle_is_asked_for() -> None:
    rows = [row(SettingScope.GLOBAL, 30, 1), row(SettingScope.VEHICLE, 15, 2, VEHICLE)]
    found = resolve(rows)
    assert found is not None
    assert found.scope == SettingScope.GLOBAL


def test_no_rows_means_unknown() -> None:
    assert resolve([]) is None
    assert resolve([row(SettingScope.VEHICLE, 15, 2, VEHICLE)]) is None


# A version without a value (JSON null) removes a vehicle or tour value again (WP 2.8, I113):
# the next scope applies, as if the specific value had never been set.


def test_a_removed_tour_value_falls_back_to_the_vehicle_value() -> None:
    rows = [
        row(SettingScope.GLOBAL, 30, 1),
        row(SettingScope.VEHICLE, 15, 2, VEHICLE),
        row(SettingScope.TOUR, 5, 3, TOUR),
        row(SettingScope.TOUR, None, 4, TOUR),
    ]
    found = resolve(rows, vehicle_id=VEHICLE, tour_id=TOUR)
    assert found is not None
    assert (found.value, found.scope) == (15, SettingScope.VEHICLE)


def test_a_removed_vehicle_value_falls_back_to_the_global_value() -> None:
    rows = [
        row(SettingScope.GLOBAL, 30, 1),
        row(SettingScope.VEHICLE, 15, 2, VEHICLE),
        row(SettingScope.VEHICLE, None, 3, VEHICLE),
    ]
    found = resolve(rows, vehicle_id=VEHICLE, tour_id=TOUR)
    assert found is not None
    assert (found.value, found.scope) == (30, SettingScope.GLOBAL)


def test_a_value_set_again_after_its_removal_applies() -> None:
    rows = [
        row(SettingScope.GLOBAL, 30, 1),
        row(SettingScope.TOUR, None, 2, TOUR),
        row(SettingScope.TOUR, 10, 3, TOUR),
    ]
    found = resolve(rows, vehicle_id=VEHICLE, tour_id=TOUR)
    assert found is not None
    assert (found.value, found.scope) == (10, SettingScope.TOUR)


def test_a_removal_marks_itself() -> None:
    assert row(SettingScope.TOUR, None, 2, TOUR).removed
    assert not row(SettingScope.TOUR, 0, 2, TOUR).removed


# The preview needs to know whether a change in one scope reaches a tour (WP 2.8): a more
# specific value of the tour or its vehicle keeps applying.
@pytest.mark.parametrize(
    ("change", "effective", "reached"),
    [
        (SettingScope.GLOBAL, SettingScope.GLOBAL, True),
        (SettingScope.GLOBAL, SettingScope.VEHICLE, False),
        (SettingScope.GLOBAL, SettingScope.TOUR, False),
        (SettingScope.VEHICLE, SettingScope.GLOBAL, True),
        (SettingScope.VEHICLE, SettingScope.VEHICLE, True),
        (SettingScope.VEHICLE, SettingScope.TOUR, False),
        (SettingScope.TOUR, SettingScope.GLOBAL, True),
        (SettingScope.TOUR, SettingScope.TOUR, True),
    ],
)
def test_a_change_reaches_a_tour_unless_a_more_specific_value_applies(
    change: SettingScope, effective: SettingScope, reached: bool
) -> None:
    assert reaches(change, effective) is reached
