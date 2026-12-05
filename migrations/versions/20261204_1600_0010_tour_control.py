"""Tour control: admin action TAKT_FORTSETZEN (WP 2.7, J81)

Revision ID: 0010_tour_control
Revises: 0009_rejections
Create Date: 2026-12-04 16:00:00

Additions only, no existing row is rebuilt:

- admin action TAKT_FORTSETZEN ("Wieder im Takt suchen", J81: VOLL -> AKTIV) for `permissions`
  and `admin_actions`; its permission rows come from the bootstrap (ADMIN allowed).

"Weiter suchen", "Voll", "Mehr anzeigen" and stopping or resuming the search of a gap exist as
actions since 0001 and 0003; the one-time search of "Weiter suchen" is a `jobs` row of type
SUCHLAUF (0001), and the candidate statuses are unchanged. The downgrade never deletes or
rewrites data the old schema cannot hold (J69): it refuses while an admin action uses the new
action. Only its permission rows, which the bootstrap writes again, are removed. Value lists are
written out, so later changes to the code do not change this revision.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_tour_control"
down_revision: str | None = "0009_rejections"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACTIONS_BEFORE = (
    "UEBERNEHMEN",
    "ABLEHNEN",
    "AUSSCHLIESSEN_TOUR",
    "AUSSCHLIESSEN_ALLE",
    "NICHT_AUSSCHLIESSEN",
    "GRUND",
    "IN_TOUR_UEBERNEHMEN",
    "MEHR_ANZEIGEN",
    "WEITER_SUCHEN",
    "VOLL",
    "HAUPTLADUNG_SUCHEN",
    "TOUR_ANLEGEN",
    "TOUR_AENDERN",
    "TOUR_STORNIEREN",
    "FAHRZEUG_ANLEGEN",
    "FAHRZEUG_AENDERN",
    "EINSTELLUNG_AENDERN",
    "NUTZER_VERWALTEN",
    "WOCHE_ABRUFEN",
    "SUCHE_ABBRECHEN",
    "SUCHE_FORTSETZEN",
    "STATUS_ABRUFEN",
    "ZURUECKZIEHEN",
    "RUECKFAHRT_WAEHLEN",
)
NEW_ACTIONS = ("TAKT_FORTSETZEN",)
ACTION_TABLES = ("permissions", "admin_actions")

# Data the old schema cannot hold: label -> count query. Any hit stops the downgrade.
BLOCKING = {
    "admin actions TAKT_FORTSETZEN": (
        "SELECT count(*) FROM admin_actions WHERE action = 'TAKT_FORTSETZEN'"
    ),
}


def _in_list(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _replace_check(table: str, name: str, column: str, values: Sequence[str]) -> None:
    op.drop_constraint(name, table, type_="check")  # convention: ck_<table>_<name>
    op.create_check_constraint(name, table, f"{column} IN ({_in_list(values)})")


def upgrade() -> None:
    for table in ACTION_TABLES:
        _replace_check(table, "action_enum", "action", (*ACTIONS_BEFORE, *NEW_ACTIONS))


def _refuse_unless_old_schema_fits() -> None:
    connection = op.get_bind()
    found = {
        label: count
        for label, query in BLOCKING.items()
        if (count := connection.execute(sa.text(query)).scalar_one()) > 0
    }
    if found:
        listed = ", ".join(f"{count} {label}" for label, count in found.items())
        raise RuntimeError(
            f"downgrade of {revision} refused: the old schema cannot hold {listed}. "
            "Nothing was changed or deleted; restore a dump taken before the upgrade instead."
        )


def downgrade() -> None:
    _refuse_unless_old_schema_fits()
    op.execute(
        f"DELETE FROM permissions WHERE action IN ({_in_list(NEW_ACTIONS)})"  # noqa: S608 - constants
    )
    for table in ACTION_TABLES:
        _replace_check(table, "action_enum", "action", ACTIONS_BEFORE)
