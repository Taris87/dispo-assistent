"""Database-free parts of the settings service and the default entry comments."""

from dispo_assistent.settings.defaults import DefaultEntry
from dispo_assistent.settings.definitions import SETTING_DEFINITIONS
from dispo_assistent.settings.service import SettingsService, as_plain


def test_keys_and_descriptions_come_from_the_definitions() -> None:
    assert SettingsService.keys() == list(SETTING_DEFINITIONS)
    assert SettingsService.describe("search.horizon_days") == "Suchhorizont in Tagen"
    assert as_plain({"a": 1}) == {"a": 1}


def test_default_entry_comment_names_the_open_question_for_placeholders() -> None:
    placeholder = DefaultEntry(
        key="search.interval_min", value=30, platzhalter=True, frage="C11", kommentar=None
    )
    decided = DefaultEntry(
        key="search.horizon_days", value=7, platzhalter=False, frage="J23", kommentar=None
    )
    assert (
        placeholder.comment == "Startwert aus config/defaults.yaml (Platzhalter, offene Frage C11)"
    )
    assert decided.comment == "Startwert aus config/defaults.yaml"
