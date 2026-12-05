"""Reason-code catalogue (DATA_MODEL 4.4): every code with severity, check stage and German text.

The catalogue is code; `docs/REASON_CODES.md` is generated from it
(`uv run python scripts/generate_reason_codes.py`). A candidate stores its reasons as
`{code, severity, message_de, values}`. `values` holds limits, vehicle values and computed
figures, never offer content such as free text or places (OPEN_QUESTIONS I44).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ReasonSeverity(StrEnum):
    """exclusion -> discarded; review -> review case (Prüffall); info -> hint only."""

    EXCLUSION = "exclusion"
    REVIEW = "review"
    INFO = "info"


class CheckStage(IntEnum):
    """Check stages of ARCHITECTURE 8 (3u, unknown vehicle values, belongs to stage 3)."""

    EXCLUSION = 0
    COMPLETENESS = 1
    CORRIDOR = 2
    HARD_RULES = 3
    ROUTING = 4
    RANKING = 5

    @property
    def label_de(self) -> str:
        return _STAGE_LABELS[self]


_STAGE_LABELS: Mapping[CheckStage, str] = {
    CheckStage.EXCLUSION: "0 Ausschluss",
    CheckStage.COMPLETENESS: "1 Vollständigkeit",
    CheckStage.CORRIDOR: "2 Korridor (PostGIS)",
    CheckStage.HARD_RULES: "3 Hart ohne Routing",
    CheckStage.ROUTING: "4 Routing (ORS)",
    CheckStage.RANKING: "5 Rangfolge",
}


class ReasonCode(StrEnum):
    EXCLUDED_BY_ADMIN = "EXCLUDED_BY_ADMIN"
    ALREADY_NOTIFIED_UNCHANGED = "ALREADY_NOTIFIED_UNCHANGED"
    ALREADY_TAKEN = "ALREADY_TAKEN"
    CORRIDOR_DISTANCE_EXCEEDED = "CORRIDOR_DISTANCE_EXCEEDED"
    CORRIDOR_WRONG_DIRECTION = "CORRIDOR_WRONG_DIRECTION"
    VEH_PAYLOAD_EXCEEDED = "VEH_PAYLOAD_EXCEEDED"
    VEH_TOTAL_WEIGHT_EXCEEDED = "VEH_TOTAL_WEIGHT_EXCEEDED"
    VEH_LOADING_METERS_EXCEEDED = "VEH_LOADING_METERS_EXCEEDED"
    VEH_LENGTH_EXCEEDED = "VEH_LENGTH_EXCEEDED"
    VEH_WIDTH_EXCEEDED = "VEH_WIDTH_EXCEEDED"
    VEH_HEIGHT_EXCEEDED = "VEH_HEIGHT_EXCEEDED"
    VEH_BODY_TYPE_MISMATCH = "VEH_BODY_TYPE_MISMATCH"
    VEH_EQUIPMENT_MISSING = "VEH_EQUIPMENT_MISSING"
    VEH_LOADING_METHOD_UNSUPPORTED = "VEH_LOADING_METHOD_UNSUPPORTED"
    VEH_COUNTRY_NOT_ALLOWED = "VEH_COUNTRY_NOT_ALLOWED"
    OFFER_EXPIRED = "OFFER_EXPIRED"
    OFFER_EXCLUDED_BY_RULE = "OFFER_EXCLUDED_BY_RULE"
    DETOUR_EXCEEDED = "DETOUR_EXCEEDED"
    TIME_PICKUP_UNREACHABLE = "TIME_PICKUP_UNREACHABLE"
    TIME_DELIVERY_UNREACHABLE = "TIME_DELIVERY_UNREACHABLE"
    TIME_NEXT_STOP_UNREACHABLE = "TIME_NEXT_STOP_UNREACHABLE"
    DATA_MISSING_WEIGHT = "DATA_MISSING_WEIGHT"
    DATA_MISSING_LOADING_METERS = "DATA_MISSING_LOADING_METERS"
    DATA_MISSING_DIMENSIONS = "DATA_MISSING_DIMENSIONS"
    DATA_MISSING_LOCATION = "DATA_MISSING_LOCATION"
    DATA_MISSING_DATES = "DATA_MISSING_DATES"
    DATA_MISSING_PRICE = "DATA_MISSING_PRICE"
    DATA_MISSING_EQUIPMENT_INFO = "DATA_MISSING_EQUIPMENT_INFO"
    DATA_MISSING_VEHICLE_PAYLOAD = "DATA_MISSING_VEHICLE_PAYLOAD"
    DATA_MISSING_VEHICLE_DIMENSIONS = "DATA_MISSING_VEHICLE_DIMENSIONS"
    DATA_MISSING_VEHICLE_EQUIPMENT = "DATA_MISSING_VEHICLE_EQUIPMENT"
    DATA_MISSING_VEHICLE_TZGM = "DATA_MISSING_VEHICLE_TZGM"
    DATA_CONTRADICTORY = "DATA_CONTRADICTORY"
    REQUIREMENT_UNCLEAR = "REQUIREMENT_UNCLEAR"
    HEIGHT_REQUIRES_CHECK = "HEIGHT_REQUIRES_CHECK"
    ROUTE_UNAVAILABLE = "ROUTE_UNAVAILABLE"
    TIME_TIGHT = "TIME_TIGHT"
    TIME_WORKDAY_EXCEEDED = "TIME_WORKDAY_EXCEEDED"
    TIME_WORKDAY_SHORT = "TIME_WORKDAY_SHORT"
    PRICE_IMPLAUSIBLE = "PRICE_IMPLAUSIBLE"
    SYSTEM_ERROR = "SYSTEM_ERROR"

    @property
    def severity(self) -> ReasonSeverity:
        return _CATALOGUE[self].severity

    @property
    def stage(self) -> CheckStage | None:
        return _CATALOGUE[self].stage

    @property
    def message_de(self) -> str:
        return _CATALOGUE[self].message_de


@dataclass(frozen=True)
class _Entry:
    severity: ReasonSeverity
    stage: CheckStage | None
    message_de: str


_X = ReasonSeverity.EXCLUSION
_R = ReasonSeverity.REVIEW
_S = CheckStage

_CATALOGUE: Mapping[ReasonCode, _Entry] = {
    ReasonCode.EXCLUDED_BY_ADMIN: _Entry(
        _X, _S.EXCLUSION, "Vom Admin ausgeschlossen (diese Tour oder alle Fahrzeuge)"
    ),
    ReasonCode.ALREADY_NOTIFIED_UNCHANGED: _Entry(
        _X, _S.EXCLUSION, "Bereits bewertet oder gemeldet, Angebot unverändert"
    ),
    ReasonCode.ALREADY_TAKEN: _Entry(_X, _S.EXCLUSION, "An ein anderes Kennzeichen vergeben"),
    ReasonCode.CORRIDOR_DISTANCE_EXCEEDED: _Entry(
        _X, _S.CORRIDOR, "Lade- oder Entladeort zu weit von der Lückenlinie"
    ),
    ReasonCode.CORRIDOR_WRONG_DIRECTION: _Entry(
        _X, _S.CORRIDOR, "Entladeort liegt in Fahrtrichtung nicht hinter dem Ladeort"
    ),
    ReasonCode.VEH_PAYLOAD_EXCEEDED: _Entry(_X, _S.HARD_RULES, "Gewicht über der freien Nutzlast"),
    ReasonCode.VEH_TOTAL_WEIGHT_EXCEEDED: _Entry(
        _X, _S.HARD_RULES, "Gesamtgewicht mit der weiteren Ladung über F.1 (Ampel rot)"
    ),
    ReasonCode.VEH_LOADING_METERS_EXCEEDED: _Entry(
        _X, _S.HARD_RULES, "Lademeter über der freien Kapazität"
    ),
    ReasonCode.VEH_LENGTH_EXCEEDED: _Entry(_X, _S.HARD_RULES, "Länge über dem Innenmaß"),
    ReasonCode.VEH_WIDTH_EXCEEDED: _Entry(_X, _S.HARD_RULES, "Breite über dem Innenmaß"),
    ReasonCode.VEH_HEIGHT_EXCEEDED: _Entry(_X, _S.HARD_RULES, "Höhe über dem Innenmaß"),
    ReasonCode.VEH_BODY_TYPE_MISMATCH: _Entry(_X, _S.HARD_RULES, "Aufbau passt nicht"),
    ReasonCode.VEH_EQUIPMENT_MISSING: _Entry(
        _X, _S.HARD_RULES, "Geforderte Ausstattung fehlt am Fahrzeug"
    ),
    ReasonCode.VEH_LOADING_METHOD_UNSUPPORTED: _Entry(
        _X,
        _S.HARD_RULES,
        "Verladeart nicht möglich (z. B. Kran übers Dach, seitlich ohne geeigneten Aufbau)",
    ),
    ReasonCode.VEH_COUNTRY_NOT_ALLOWED: _Entry(
        _X, _S.HARD_RULES, "Land nicht in der Länderliste des Fahrzeugs"
    ),
    ReasonCode.OFFER_EXPIRED: _Entry(_X, _S.HARD_RULES, "Angebot abgelaufen: Ladefenster vorbei"),
    ReasonCode.OFFER_EXCLUDED_BY_RULE: _Entry(
        _X, _S.HARD_RULES, "Durch Einstellung ausgeschlossen (z. B. Gefahrgut)"
    ),
    ReasonCode.DETOUR_EXCEEDED: _Entry(_X, _S.ROUTING, "Umweg über der Grenze"),
    ReasonCode.TIME_PICKUP_UNREACHABLE: _Entry(
        _X, _S.ROUTING, "Ladefenster mit Puffer nicht erreichbar"
    ),
    ReasonCode.TIME_DELIVERY_UNREACHABLE: _Entry(
        _X, _S.ROUTING, "Lieferfenster mit Puffer nicht erreichbar"
    ),
    ReasonCode.TIME_NEXT_STOP_UNREACHABLE: _Entry(
        _X, _S.ROUTING, "Nächster fester Stopp der Haupttour mit Puffer nicht erreichbar"
    ),
    ReasonCode.DATA_MISSING_WEIGHT: _Entry(_R, _S.COMPLETENESS, "Gewicht im Angebot fehlt"),
    ReasonCode.DATA_MISSING_LOADING_METERS: _Entry(
        _R, _S.COMPLETENESS, "Lademeter im Angebot fehlen"
    ),
    ReasonCode.DATA_MISSING_DIMENSIONS: _Entry(_R, _S.COMPLETENESS, "Maße im Angebot fehlen"),
    ReasonCode.DATA_MISSING_LOCATION: _Entry(
        _R, _S.COMPLETENESS, "Lade- oder Entladeort fehlt oder ist für das Routing zu ungenau"
    ),
    ReasonCode.DATA_MISSING_DATES: _Entry(
        _R, _S.COMPLETENESS, "Zeitangabe fehlt (Lade- oder Lieferzeitraum, Beginn der Lücke)"
    ),
    ReasonCode.DATA_MISSING_PRICE: _Entry(_R, _S.COMPLETENESS, "Preis im Angebot fehlt"),
    ReasonCode.DATA_MISSING_EQUIPMENT_INFO: _Entry(
        _R, _S.COMPLETENESS, "Angaben zum geforderten Fahrzeug fehlen"
    ),
    ReasonCode.DATA_MISSING_VEHICLE_PAYLOAD: _Entry(
        _R, _S.HARD_RULES, "Nutzlast des Fahrzeugs unbekannt"
    ),
    ReasonCode.DATA_MISSING_VEHICLE_DIMENSIONS: _Entry(
        _R, _S.HARD_RULES, "Innenmaße oder Lademeter des Fahrzeugs unbekannt"
    ),
    ReasonCode.DATA_MISSING_VEHICLE_EQUIPMENT: _Entry(
        _R, _S.HARD_RULES, "Ausstattung oder Aufbau des Fahrzeugs unbekannt"
    ),
    ReasonCode.DATA_MISSING_VEHICLE_TZGM: _Entry(
        _R, _S.ROUTING, "Technisch zulässige Gesamtmasse (F.1) unbekannt, kein Routing"
    ),
    ReasonCode.DATA_CONTRADICTORY: _Entry(
        _R, _S.COMPLETENESS, "Angaben im Angebot widersprechen sich"
    ),
    ReasonCode.REQUIREMENT_UNCLEAR: _Entry(
        _R, _S.HARD_RULES, "Kran-, ADR-, Hebebühnen- oder Aufbauanforderung unklar"
    ),
    ReasonCode.HEIGHT_REQUIRES_CHECK: _Entry(_R, _S.HARD_RULES, "Höhe im Prüfbereich"),
    ReasonCode.ROUTE_UNAVAILABLE: _Entry(_R, _S.ROUTING, "Kein Routing-Ergebnis"),
    ReasonCode.TIME_TIGHT: _Entry(_R, _S.ROUTING, "Erreichbar, aber innerhalb des Zeitpuffers"),
    ReasonCode.TIME_WORKDAY_EXCEEDED: _Entry(
        _R,
        _S.ROUTING,
        "Entladen erst nach Ende des Arbeitstags (Überstunden, Disponent entscheidet)",
    ),
    ReasonCode.TIME_WORKDAY_SHORT: _Entry(
        _R, _S.ROUTING, "Vom Arbeitstag bleibt weniger als die Mindest-Restzeit"
    ),
    ReasonCode.PRICE_IMPLAUSIBLE: _Entry(
        _R, _S.RANKING, "Erlös je km außerhalb des Plausibilitätsbands"
    ),
    ReasonCode.SYSTEM_ERROR: _Entry(_R, None, "Bewertung mehrfach fehlgeschlagen"),
}


class Reason(BaseModel):
    """One finding on a candidate, stored in `candidates.reason_codes` (DATA_MODEL 3.8)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: ReasonCode
    severity: ReasonSeverity
    message_de: str = Field(min_length=1)
    values: dict[str, Any] = Field(default_factory=dict)


def reason(code: ReasonCode, **values: Any) -> Reason:
    """A finding for `code` with its catalogue severity and text."""
    return Reason(code=code, severity=code.severity, message_de=code.message_de, values=values)


_SEVERITY_DE: Mapping[ReasonSeverity, str] = {
    ReasonSeverity.EXCLUSION: "verworfen",
    ReasonSeverity.REVIEW: "Prüffall",
    ReasonSeverity.INFO: "Hinweis",
}


def catalogue_markdown() -> str:
    """The content of `docs/REASON_CODES.md`."""
    lines = [
        "# Reason Codes",
        "",
        (
            "Generiert aus `src/dispo_assistent/matching/reasons.py` mit "
            "`uv run python scripts/generate_reason_codes.py`. Nicht von Hand ändern."
        ),
        "",
        (
            "Schwere: `exclusion` → verworfen, `review` → Prüffall, `info` → Hinweis. "
            "Prüfstufen nach ARCHITECTURE §8; Stufe 3 umfasst 3u (Fahrzeugwert unbekannt)."
        ),
        "",
        "| Code | Schwere | Wirkung | Prüfstufe | Bedeutung |",
        "|---|---|---|---|---|",
    ]
    for code in ReasonCode:
        stage = code.stage.label_de if code.stage is not None else "-"
        lines.append(
            f"| `{code.value}` | {code.severity.value} | {_SEVERITY_DE[code.severity]} "
            f"| {stage} | {code.message_de} |"
        )
    return "\n".join(lines) + "\n"
