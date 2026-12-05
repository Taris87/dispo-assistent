"""Setting keys as code: key, type and validation only (RULES.md rule 2, DATA_MODEL 3.13).

Values never live here. Start values come from `config/defaults.yaml`; current values from the
`settings` table. Every key documented in DATA_MODEL 3.13 is defined below, plus the route-cache
TTL that DATA_MODEL 6 and ARCHITECTURE 10 require.

Numbers and booleans are strict (no "30" for 30, no "ja" for true); enumerations accept their
text value, which is how they are stored in JSON. Upper limits are plausibility checks, not domain
values (OPEN_QUESTIONS I112): a typing error like an extra zero must not stop the search.

Each key names the scopes it may have (WP 2.8): only where the worker reads it per vehicle and
tour does a vehicle or tour value have an effect. The tour has its own Takt and gap types
(`tours.search_interval_min`, `tours.gap_types`), N is chosen per vehicle. The Telegram keys are
fixed since the web app decides everything (J65, J82): they show, but cannot be changed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    Strict,
    TypeAdapter,
    ValidationError,
)

from dispo_assistent.settings.schemas import AfterLoadingDay, SettingScope
from dispo_assistent.telegram.schemas import TelegramField
from dispo_assistent.tours.schemas import GapType


class UnknownSettingError(KeyError):
    """The key is not a defined setting."""


class SettingValidationError(ValueError):
    """The value does not fit the key's type or constraints."""


def _unique[T](values: list[T]) -> list[T]:
    if len(values) != len(set(values)):
        raise ValueError("values must be unique")
    return values


class RankWeights(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    detour: float = Field(ge=0, le=1)
    revenue_per_km: float = Field(ge=0, le=1)


StrictBool = Annotated[bool, Strict()]
DAY_MINUTES = 24 * 60


def _whole(lowest: int, highest: int) -> Any:
    return Annotated[int, Strict(), Field(ge=lowest, le=highest)]


def _number(*, above: float | None = None, lowest: float | None = None, highest: float) -> Any:
    return Annotated[float, Strict(), Field(gt=above, ge=lowest, le=highest)]


# The exchange accepts an area radius (`Area.size_km`) of at most 200 km.
AreaRadiusKm = _number(above=0, highest=200)
Weekday = Annotated[int, Strict(), Field(ge=1, le=7)]
WeekdayList = Annotated[list[Weekday], AfterValidator(_unique)]
GapTypeList = Annotated[list[GapType], AfterValidator(_unique)]
FieldList = Annotated[list[TelegramField], AfterValidator(_unique)]


ALL_SCOPES = frozenset(SettingScope)
GLOBAL_ONLY = frozenset({SettingScope.GLOBAL})
NO_TOUR = frozenset({SettingScope.GLOBAL, SettingScope.VEHICLE})


@dataclass(frozen=True)
class SettingDefinition:
    key: str
    description_de: str
    adapter: TypeAdapter[Any]
    scopes: frozenset[SettingScope] = ALL_SCOPES
    changeable: bool = True  # False: shown, but not changed in the web app (J82)

    def validate(self, value: object) -> Any:
        """Return the JSON-ready value or raise SettingValidationError."""
        try:
            checked = self.adapter.validate_python(value)
        except ValidationError as error:
            raise SettingValidationError(f"{self.key}: {error}") from error
        return self.adapter.dump_python(checked, mode="json")

    def problem(self, value: object) -> str | None:
        """A German sentence for the web form when `value` does not fit, else None."""
        try:
            self.adapter.validate_python(value)
        except ValidationError as error:
            return _german(error.errors()[0])
        return None


def german_number(value: float) -> str:
    """12 -> "12", 0.5 -> "0,5" (as the web app shows numbers)."""
    return f"{value:g}".replace(".", ",")


def _german(error: Any) -> str:
    kind, context = error["type"], error.get("ctx", {})
    if kind == "greater_than":
        return f"Bitte einen Wert über {german_number(context['gt'])} eingeben."
    if kind == "greater_than_equal":
        return f"Bitte mindestens {german_number(context['ge'])} eingeben."
    if kind == "less_than_equal":
        return f"Bitte höchstens {german_number(context['le'])} eingeben."
    if kind == "value_error":  # _unique
        return "Bitte jeden Wert nur einmal wählen."
    return "Dieser Wert ist nicht zulässig."


def _define(
    key: str,
    description_de: str,
    type_: Any,
    *,
    scopes: frozenset[SettingScope] = ALL_SCOPES,
    changeable: bool = True,
) -> SettingDefinition:
    return SettingDefinition(
        key=key,
        description_de=description_de,
        adapter=TypeAdapter(type_),
        scopes=scopes,
        changeable=changeable,
    )


_DEFINITIONS: tuple[SettingDefinition, ...] = (
    _define(
        "search.interval_min",
        "Takt der Suche je Haupttour in Minuten",
        _whole(1, DAY_MINUTES),
        scopes=NO_TOUR,
    ),
    _define("search.horizon_days", "Suchhorizont in Tagen", _whole(1, 60)),
    _define(
        "planning.target_days",
        "Planungsziel: Tage im Voraus fest geplant",
        _whole(0, 30),
        scopes=GLOBAL_ONLY,
    ),
    _define(
        "planning.working_days",
        "Einsatztage als ISO-Wochentage 1 bis 7",
        WeekdayList,
        scopes=GLOBAL_ONLY,
    ),
    _define(
        "planning.workday_min",
        "Länge des Arbeitstags ab dem ersten Stopp des Tages in Minuten (Tag auffüllen)",
        _whole(1, DAY_MINUTES),
    ),
    _define(
        "planning.min_remaining_min",
        "Mindest-Restzeit am Tag für eine weitere Tour in Minuten (sonst Prüffall)",
        _whole(0, DAY_MINUTES),
    ),
    _define(
        "gaps.default_types",
        "Standard-Lückentypen neuer Haupttouren",
        GapTypeList,
        scopes=NO_TOUR,
    ),
    _define(
        "gaps.start_buffer_min",
        "Puffer nach dem Ende des Entladefensters, ab dem eine Lücke beginnt, in Minuten",
        _whole(0, DAY_MINUTES),
    ),
    _define("search.area_radius_km", "Radius des Umkreis-Paars in km", AreaRadiusKm),
    _define(
        "corridor.max_distance_km",
        "Höchstabstand zur Lückenlinie in km",
        _number(above=0, highest=200),
    ),
    _define("detour.max_km", "Höchster Umweg in km", _number(lowest=0, highest=1000)),
    _define("detour.max_percent", "Höchster Umweg in Prozent", _number(lowest=0, highest=1000)),
    _define(
        "time.pickup_buffer_min",
        "Zeitpuffer vor Ladeschluss in Minuten",
        _whole(0, DAY_MINUTES),
    ),
    _define(
        "time.delivery_buffer_min",
        "Zeitpuffer vor Lieferschluss in Minuten",
        _whole(0, DAY_MINUTES),
    ),
    _define(
        "notify.results_per_run",
        "Beste N Treffer je Kennzeichen und Suchlauf",
        _whole(1, 50),
        scopes=NO_TOUR,
    ),
    _define(
        "rank.weights",
        "Gewichte der Rangfolge: Umweg und Erlös je km",
        RankWeights,
        scopes=GLOBAL_ONLY,
    ),
    _define("rules.exclude_dangerous_goods", "Gefahrgut ausschließen", StrictBool),
    _define("rules.height_check_cm", "Höhe in cm, ab der geprüft wird", _whole(0, 1000)),
    _define(
        "telegram.fields",
        "Freigegebene Felder in Telegram-Nachrichten",
        FieldList,
        scopes=GLOBAL_ONLY,
        changeable=False,
    ),
    _define(
        "telegram.after_loading_day",
        "Umgang mit Nachrichten nach dem Ladetag",
        AfterLoadingDay,
        scopes=GLOBAL_ONLY,
        changeable=False,
    ),
    _define(
        "routing.cache_ttl_hours",
        "Gültigkeit des Routing-Caches in Stunden",
        _whole(1, 720),
        scopes=GLOBAL_ONLY,
    ),
)

SETTING_DEFINITIONS: Mapping[str, SettingDefinition] = {d.key: d for d in _DEFINITIONS}


def definition_for(key: str) -> SettingDefinition:
    try:
        return SETTING_DEFINITIONS[key]
    except KeyError as error:
        raise UnknownSettingError(key) from error


def validate_setting(key: str, value: object) -> Any:
    """Validate `value` for `key`; returns the JSON-ready value."""
    return definition_for(key).validate(value)
