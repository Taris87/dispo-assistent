"""Start values from `config/defaults.yaml` (ARCHITECTURE 15). Read once at first start, never
again. Every placeholder names the open question it waits for (RULES.md rule 2)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from dispo_assistent.settings.definitions import (
    SETTING_DEFINITIONS,
    SettingValidationError,
    UnknownSettingError,
    validate_setting,
)

DEFAULT_DEFAULTS_PATH = Path("config") / "defaults.yaml"


@dataclass(frozen=True)
class DefaultEntry:
    key: str
    value: Any
    platzhalter: bool
    frage: str | None
    kommentar: str | None

    @property
    def comment(self) -> str:
        """Comment stored with the seeded setting row."""
        base = "Startwert aus config/defaults.yaml"
        if self.platzhalter:
            return f"{base} (Platzhalter, offene Frage {self.frage})"
        return base


def load_defaults(path: Path = DEFAULT_DEFAULTS_PATH) -> Mapping[str, DefaultEntry]:
    """Parse and validate the defaults file: every defined key, no unknown key, valid values."""
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not isinstance(document.get("settings"), dict):
        raise SettingValidationError(f"{path}: expected a mapping under 'settings'")
    raw: dict[str, Any] = document["settings"]

    unknown = sorted(set(raw) - set(SETTING_DEFINITIONS))
    if unknown:
        raise UnknownSettingError(", ".join(unknown))
    missing = sorted(set(SETTING_DEFINITIONS) - set(raw))
    if missing:
        raise SettingValidationError(f"{path}: missing keys: {', '.join(missing)}")

    entries: dict[str, DefaultEntry] = {}
    for key in SETTING_DEFINITIONS:
        item = raw[key]
        if not isinstance(item, dict) or "value" not in item or "platzhalter" not in item:
            raise SettingValidationError(f"{key}: needs 'value' and 'platzhalter'")
        platzhalter = item["platzhalter"]
        if not isinstance(platzhalter, bool):
            raise SettingValidationError(f"{key}: 'platzhalter' must be true or false")
        frage = item.get("frage")
        if platzhalter and not frage:
            raise SettingValidationError(f"{key}: platzhalter needs 'frage' (OPEN_QUESTIONS)")
        value = validate_setting(key, item["value"])
        entries[key] = DefaultEntry(
            key=key,
            value=value,
            platzhalter=platzhalter,
            frage=str(frage) if frage else None,
            kommentar=item.get("kommentar"),
        )
    return entries
