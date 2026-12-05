"""Setting keys are code (key, type, validation); start values live in config/defaults.yaml."""

from pathlib import Path

import pytest

from dispo_assistent.settings.defaults import DefaultEntry, load_defaults
from dispo_assistent.settings.definitions import (
    SETTING_DEFINITIONS,
    SettingValidationError,
    UnknownSettingError,
    validate_setting,
)

ROOT = Path(__file__).resolve().parents[2]
DEFAULTS = ROOT / "config" / "defaults.yaml"

# DATA_MODEL 3.13, plus the route cache TTL that DATA_MODEL 6 and ARCHITECTURE 10 require and
# the gap start buffer of ARCHITECTURE 6 ("Ende Entladefenster + Puffer", OPEN_QUESTIONS I35).
DOCUMENTED_KEYS = {
    "gaps.start_buffer_min",
    "search.interval_min",
    "search.horizon_days",
    "planning.target_days",
    "planning.working_days",
    "planning.workday_min",  # C17, J73
    "planning.min_remaining_min",  # C18, J73
    "gaps.default_types",
    "search.area_radius_km",
    "corridor.max_distance_km",
    "detour.max_km",
    "detour.max_percent",
    "time.pickup_buffer_min",
    "time.delivery_buffer_min",
    "notify.results_per_run",
    "rank.weights",
    "rules.exclude_dangerous_goods",
    "rules.height_check_cm",
    "telegram.fields",
    "telegram.after_loading_day",
    "routing.cache_ttl_hours",
}


def test_every_documented_key_is_defined_and_nothing_else() -> None:
    assert set(SETTING_DEFINITIONS) == DOCUMENTED_KEYS


def test_definitions_carry_a_german_description() -> None:
    for key, definition in SETTING_DEFINITIONS.items():
        assert definition.key == key
        assert definition.description_de.strip(), key


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("search.interval_min", 30),
        ("search.horizon_days", 7),
        ("planning.working_days", [1, 2, 3, 4, 5]),
        ("gaps.default_types", ["RUECKFAHRT", "ZULADUNG"]),
        ("search.area_radius_km", 50),
        ("search.area_radius_km", 12.5),
        ("rank.weights", {"detour": 0.5, "revenue_per_km": 0.5}),
        ("rules.exclude_dangerous_goods", True),
        ("telegram.fields", ["gap_type", "pickup_location"]),
        ("telegram.after_loading_day", "STEHEN_LASSEN"),
    ],
)
def test_valid_values_pass(key: str, value: object) -> None:
    validate_setting(key, value)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("search.interval_min", 0),
        ("search.interval_min", "30"),
        ("search.horizon_days", -1),
        ("planning.working_days", [0, 8]),
        ("planning.working_days", [1, 1]),
        ("gaps.default_types", ["URLAUB"]),
        ("search.area_radius_km", -5),
        ("rank.weights", {"detour": 0.5}),
        ("rank.weights", {"detour": -1, "revenue_per_km": 2}),
        ("rules.exclude_dangerous_goods", "ja"),
        ("telegram.fields", ["free_text"]),
        ("telegram.after_loading_day", "LOESCHEN"),
        ("notify.results_per_run", 0),
    ],
)
def test_invalid_values_are_rejected(key: str, value: object) -> None:
    with pytest.raises(SettingValidationError):
        validate_setting(key, value)


def test_unknown_key_is_rejected() -> None:
    with pytest.raises(UnknownSettingError):
        validate_setting("search.magic", 1)


def test_defaults_file_covers_every_key_and_nothing_else() -> None:
    defaults = load_defaults(DEFAULTS)
    assert set(defaults) == DOCUMENTED_KEYS
    for entry in defaults.values():
        assert isinstance(entry, DefaultEntry)
        validate_setting(entry.key, entry.value)


def test_placeholders_name_their_open_question() -> None:
    defaults = load_defaults(DEFAULTS)
    for entry in defaults.values():
        if entry.platzhalter:
            assert entry.frage, f"{entry.key}: Platzhalter ohne Fragennummer"
        else:
            assert entry.frage is None or entry.frage.startswith("J"), entry.key


def test_decided_values_match_the_decisions() -> None:
    defaults = load_defaults(DEFAULTS)
    assert defaults["search.horizon_days"].value == 7  # J23
    assert defaults["planning.target_days"].value == 3  # J24
    assert defaults["planning.working_days"].value == [1, 2, 3, 4, 5]  # J24
    assert defaults["telegram.after_loading_day"].value == "STEHEN_LASSEN"  # J35
    assert defaults["rules.exclude_dangerous_goods"].value is True  # C2, bis B6
    for key in ("search.horizon_days", "planning.target_days", "planning.working_days"):
        assert defaults[key].platzhalter is False, key
    for key in (
        "search.interval_min",
        "gaps.default_types",
        "search.area_radius_km",
        "corridor.max_distance_km",
        "detour.max_km",
        "detour.max_percent",
        "time.pickup_buffer_min",
        "time.delivery_buffer_min",
        "notify.results_per_run",
        "rank.weights",
        "rules.height_check_cm",
        "telegram.fields",
    ):
        assert defaults[key].platzhalter is True, key


def test_defaults_loader_rejects_unknown_or_missing_keys(tmp_path: Path) -> None:
    broken = tmp_path / "defaults.yaml"
    broken.write_text("settings:\n  search.magic:\n    value: 1\n    platzhalter: false\n", "utf-8")
    with pytest.raises(UnknownSettingError):
        load_defaults(broken)
    incomplete = tmp_path / "incomplete.yaml"
    incomplete.write_text(
        "settings:\n  search.horizon_days:\n    value: 7\n    platzhalter: false\n", "utf-8"
    )
    with pytest.raises(SettingValidationError, match="missing"):
        load_defaults(incomplete)


def test_defaults_loader_rejects_placeholder_without_question(tmp_path: Path) -> None:
    text = (DEFAULTS).read_text("utf-8").replace("frage: C11", "frage: null", 1)
    broken = tmp_path / "defaults.yaml"
    broken.write_text(text, "utf-8")
    with pytest.raises(SettingValidationError, match="frage"):
        load_defaults(broken)


# --- WP 2.8: where a value may deviate, what the web app may change (J82) -------------------------

ALL_SCOPES = {"GLOBAL", "VEHICLE", "TOUR"}
# What the worker reads per vehicle and tour (rules, search, gaps); the tour has its own Takt
# and its own gap types, N is chosen per vehicle; the rest is read for all vehicles at once.
EXPECTED_SCOPES = {
    "search.interval_min": {"GLOBAL", "VEHICLE"},
    "search.horizon_days": ALL_SCOPES,
    "search.area_radius_km": ALL_SCOPES,
    "corridor.max_distance_km": ALL_SCOPES,
    "detour.max_km": ALL_SCOPES,
    "detour.max_percent": ALL_SCOPES,
    "time.pickup_buffer_min": ALL_SCOPES,
    "time.delivery_buffer_min": ALL_SCOPES,
    "gaps.start_buffer_min": ALL_SCOPES,
    "gaps.default_types": {"GLOBAL", "VEHICLE"},
    "rules.exclude_dangerous_goods": ALL_SCOPES,
    "rules.height_check_cm": ALL_SCOPES,
    "planning.workday_min": ALL_SCOPES,
    "planning.min_remaining_min": ALL_SCOPES,
    "notify.results_per_run": {"GLOBAL", "VEHICLE"},
    "planning.target_days": {"GLOBAL"},
    "planning.working_days": {"GLOBAL"},
    "rank.weights": {"GLOBAL"},
    "routing.cache_ttl_hours": {"GLOBAL"},
    "telegram.fields": {"GLOBAL"},
    "telegram.after_loading_day": {"GLOBAL"},
}


def test_every_key_names_the_scopes_it_may_have() -> None:
    assert set(EXPECTED_SCOPES) == DOCUMENTED_KEYS
    for key, definition in SETTING_DEFINITIONS.items():
        assert {scope.value for scope in definition.scopes} == EXPECTED_SCOPES[key], key


def test_only_the_telegram_keys_are_fixed_since_j65() -> None:
    fixed = {key for key, definition in SETTING_DEFINITIONS.items() if not definition.changeable}
    assert fixed == {"telegram.fields", "telegram.after_loading_day"}


@pytest.mark.parametrize("key", sorted(DOCUMENTED_KEYS))
def test_no_key_accepts_an_empty_value(key: str) -> None:
    # An empty value only ever removes a vehicle or tour value (I113); it is never a value.
    with pytest.raises(SettingValidationError):
        validate_setting(key, None)


# Plausibility limits (validation, not domain values; OPEN_QUESTIONS I112): a typing error like
# an extra zero must not stop the search or flood the dashboard.
@pytest.mark.parametrize(
    ("key", "highest"),
    [
        ("search.interval_min", 1440),
        ("search.horizon_days", 60),
        ("planning.target_days", 30),
        ("planning.workday_min", 1440),
        ("planning.min_remaining_min", 1440),
        ("gaps.start_buffer_min", 1440),
        ("corridor.max_distance_km", 200),
        ("detour.max_km", 1000),
        ("detour.max_percent", 1000),
        ("time.pickup_buffer_min", 1440),
        ("time.delivery_buffer_min", 1440),
        ("notify.results_per_run", 50),
        ("rules.height_check_cm", 1000),
        ("routing.cache_ttl_hours", 720),
    ],
)
def test_plausibility_limits(key: str, highest: int) -> None:
    validate_setting(key, highest)
    with pytest.raises(SettingValidationError):
        validate_setting(key, highest + 1)


# --- German messages for the web form (WP 2.8) ---------------------------------------------------


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("search.interval_min", 0, "Bitte mindestens 1 eingeben."),
        ("search.interval_min", 1441, "Bitte höchstens 1440 eingeben."),
        ("corridor.max_distance_km", 0, "Bitte einen Wert über 0 eingeben."),
        ("corridor.max_distance_km", 200.5, "Bitte höchstens 200 eingeben."),
        ("rank.weights", {"detour": 1.5, "revenue_per_km": 0.5}, "Bitte höchstens 1 eingeben."),
        ("planning.working_days", [1, 1], "Bitte jeden Wert nur einmal wählen."),
        ("planning.working_days", [], None),
        ("rules.exclude_dangerous_goods", "ja", "Dieser Wert ist nicht zulässig."),
        ("detour.max_percent", 12.5, None),
    ],
)
def test_a_problem_is_a_german_sentence(key: str, value: object, message: str | None) -> None:
    assert SETTING_DEFINITIONS[key].problem(value) == message


def test_numbers_in_problems_use_a_decimal_comma() -> None:
    from dispo_assistent.settings.definitions import german_number

    assert german_number(0.5) == "0,5"
    assert german_number(200.0) == "200"
    assert german_number(12) == "12"
