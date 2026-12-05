"""The settings form of the web app (WP 2.8): which key shows where, how values read and show,
and what an empty field means (I113)."""

from __future__ import annotations

import pytest
from starlette.datastructures import ImmutableMultiDict

from dispo_assistent.settings.definitions import SETTING_DEFINITIONS
from dispo_assistent.settings.schemas import SettingScope
from dispo_assistent.web.settings_form import (
    EMPTY_GLOBAL,
    GROUPS,
    NOT_A_CHOICE,
    NOT_DECIMAL,
    NOT_WHOLE,
    OWN,
    SPEC_BY_KEY,
    SPECS,
    Kind,
    display,
    editable,
    input_value,
    minutes_text,
    parse_settings_form,
    submitted_value,
)
from dispo_assistent.worker.setting_changes import SettingChange
from dispo_assistent.worker.setting_preview import PREVIEW_KEYS


def form(*pairs: tuple[str, str]) -> ImmutableMultiDict[str, str]:
    return ImmutableMultiDict(pairs)


def parse(
    scope: SettingScope, *keys: str, pairs: tuple[tuple[str, str], ...] = ()
) -> tuple[list[SettingChange], dict[str, str]]:
    return parse_settings_form(form(*pairs), scope, [SPEC_BY_KEY[key] for key in keys])


def test_every_key_has_one_field_in_a_known_group() -> None:
    assert [spec.key for spec in SPECS] == list(SPEC_BY_KEY)
    assert set(SPEC_BY_KEY) == set(SETTING_DEFINITIONS)
    assert {spec.group for spec in SPECS} == {group.id for group in GROUPS}
    assert {spec.key for spec in SPECS if spec.preview} == set(PREVIEW_KEYS)
    assert all(spec.group == "suche" for spec in SPECS if spec.preview)
    fixed = {spec.key for spec in SPECS if spec.kind is Kind.FIXED}
    assert fixed == {"telegram.fields", "telegram.after_loading_day"}


def test_only_changeable_keys_in_their_scopes_are_editable() -> None:
    corridor, days, n = (
        SPEC_BY_KEY[key]
        for key in ("corridor.max_distance_km", "planning.working_days", "notify.results_per_run")
    )
    assert editable(corridor, SettingScope.TOUR)
    assert not editable(days, SettingScope.VEHICLE)
    assert editable(n, SettingScope.VEHICLE) and not editable(n, SettingScope.TOUR)
    assert not editable(SPEC_BY_KEY["telegram.fields"], SettingScope.GLOBAL)


@pytest.mark.parametrize(
    ("minutes", "text"), [(30, "30 min"), (60, "1 h"), (90, "1 h 30 min"), (480, "8 h")]
)
def test_minutes_read_like_a_clock(minutes: int, text: str) -> None:
    assert minutes_text(minutes) == text


@pytest.mark.parametrize(
    ("key", "value", "shown"),
    [
        ("gaps.start_buffer_min", 90, "1 h 30 min"),
        ("corridor.max_distance_km", 12.5, "12,5 km"),
        ("notify.results_per_run", 3, "3"),
        ("rules.exclude_dangerous_goods", True, "ja"),
        ("rules.exclude_dangerous_goods", False, "nein"),
        ("planning.working_days", [1, 2, 3, 4, 5], "Mo, Di, Mi, Do, Fr"),
        ("planning.working_days", [], "keine"),
        ("gaps.default_types", ["RUECKFAHRT", "ZULADUNG"], "Rückfahrt, Zuladung"),
        ("gaps.default_types", [], "keine"),
        ("rank.weights", {"detour": 0.5, "revenue_per_km": 0.5}, "Umweg 0,5 · Erlös je km 0,5"),
        ("telegram.fields", ["gap_type", "price"], "2 Felder freigegeben"),
        ("telegram.after_loading_day", "STEHEN_LASSEN", "stehen lassen"),
        ("telegram.after_loading_day", "ANDERS", "ANDERS"),
    ],
)
def test_values_show_in_german(key: str, value: object, shown: str) -> None:
    assert display(SPEC_BY_KEY[key], value) == shown


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("corridor.max_distance_km", 12.5, "12,5"),
        ("corridor.max_distance_km", None, ""),
        ("rules.exclude_dangerous_goods", False, "nein"),
        ("planning.working_days", [1, 5], ["1", "5"]),
        ("gaps.default_types", None, []),
        (
            "rank.weights",
            {"detour": 0.25, "revenue_per_km": 0.75},
            {"detour": "0,25", "revenue_per_km": "0,75"},
        ),
        ("telegram.fields", ["gap_type"], ""),
    ],
)
def test_values_for_the_inputs(key: str, value: object, expected: object) -> None:
    assert input_value(SPEC_BY_KEY[key], value) == expected


def test_typed_values_come_back_as_typed() -> None:
    typed = form(
        ("detour.max_km", "1x"),
        ("planning.working_days", "1"),
        ("planning.working_days", "3"),
        ("rank.weights.detour", "0,3"),
    )
    assert submitted_value(SPEC_BY_KEY["detour.max_km"], typed) == "1x"
    assert submitted_value(SPEC_BY_KEY["planning.working_days"], typed) == ["1", "3"]
    assert submitted_value(SPEC_BY_KEY["rank.weights"], typed) == {
        "detour": "0,3",
        "revenue_per_km": "",
    }


def test_numbers_lists_and_choices_are_read() -> None:
    changes, errors = parse(
        SettingScope.GLOBAL,
        "search.interval_min",
        "corridor.max_distance_km",
        "rules.exclude_dangerous_goods",
        "planning.working_days",
        "gaps.default_types",
        "rank.weights",
        "telegram.fields",
        pairs=(
            ("search.interval_min", " 1.440 "),
            ("corridor.max_distance_km", "12,5"),
            ("rules.exclude_dangerous_goods", "nein"),
            ("planning.working_days", "5"),
            ("planning.working_days", "1"),
            ("gaps.default_types", "ZULADUNG"),
            ("gaps.default_types", "RUECKFAHRT"),
            ("rank.weights.detour", "0.4"),
            ("rank.weights.revenue_per_km", "0,6"),
        ),
    )
    assert errors == {}
    assert changes == [
        SettingChange("search.interval_min", 1440),
        SettingChange("corridor.max_distance_km", 12.5),
        SettingChange("rules.exclude_dangerous_goods", False),
        SettingChange("planning.working_days", [1, 5]),
        SettingChange("gaps.default_types", ["RUECKFAHRT", "ZULADUNG"]),
        SettingChange("rank.weights", {"detour": 0.4, "revenue_per_km": 0.6}),
    ]


def test_an_empty_list_is_a_value() -> None:
    changes, errors = parse(SettingScope.GLOBAL, "planning.working_days")
    assert (changes, errors) == ([SettingChange("planning.working_days", [])], {})


@pytest.mark.parametrize(
    ("key", "pairs", "message"),
    [
        ("search.interval_min", (("search.interval_min", "2,5"),), NOT_WHOLE),
        ("search.interval_min", (("search.interval_min", "-3"),), NOT_WHOLE),
        ("corridor.max_distance_km", (("corridor.max_distance_km", "1e3"),), NOT_DECIMAL),
        ("corridor.max_distance_km", (), EMPTY_GLOBAL),
        (
            "rules.exclude_dangerous_goods",
            (("rules.exclude_dangerous_goods", "vielleicht"),),
            NOT_A_CHOICE,
        ),
        ("planning.working_days", (("planning.working_days", "8"),), NOT_A_CHOICE),
        ("gaps.default_types", (("gaps.default_types", "URLAUB"),), NOT_A_CHOICE),
        ("rank.weights", (("rank.weights.detour", "0,5"),), NOT_DECIMAL),
    ],
)
def test_what_cannot_be_read_is_named(
    key: str, pairs: tuple[tuple[str, str], ...], message: str
) -> None:
    changes, errors = parse(SettingScope.GLOBAL, key, pairs=pairs)
    assert (changes, errors) == ([], {key: message})


def test_for_a_vehicle_an_empty_field_takes_the_own_value_back() -> None:
    changes, errors = parse(
        SettingScope.VEHICLE,
        "detour.max_km",
        "rules.exclude_dangerous_goods",
        "gaps.default_types",
        "corridor.max_distance_km",
        pairs=(("gaps.default_types", "RUECKFAHRT"), ("corridor.max_distance_km", "20")),
    )
    assert errors == {}
    assert changes == [
        SettingChange("detour.max_km", remove=True),
        SettingChange("rules.exclude_dangerous_goods", remove=True),
        SettingChange("gaps.default_types", remove=True),  # without "eigene Auswahl"
        SettingChange("corridor.max_distance_km", 20.0),
    ]
    own, _ = parse(
        SettingScope.VEHICLE,
        "gaps.default_types",
        pairs=(("gaps.default_types" + OWN, "ja"),),
    )
    assert own == [SettingChange("gaps.default_types", [])]
