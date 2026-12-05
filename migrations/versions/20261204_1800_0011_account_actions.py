"""Account actions: KONTO_ANLEGEN, KONTO_DEAKTIVIEREN, PASSWORT_ZURUECKSETZEN (WP 2.8)

Revision ID: 0011_account_actions
Revises: 0010_tour_control
Create Date: 2026-12-04 18:00:00

Additions only, no existing row is rebuilt:

- admin actions KONTO_ANLEGEN (also "Wieder aktivieren", J85), KONTO_DEAKTIVIEREN (J84) and
  PASSWORT_ZURUECKSETZEN (J83) for `permissions` and `admin_actions` (DATA_MODEL 4.5); their
  permission rows come from the bootstrap (ADMIN allowed).

Accounts, sessions and settings keep their tables from 0001 and 0007: a deactivated account uses
`web_users.is_active` and `deactivated_at`, revoked sessions `web_sessions.revoked_at`, and a
removed vehicle or tour value is a new `settings` version without a value (JSON null, I113).
The downgrade never deletes or rewrites data the old schema cannot hold (J69): it refuses while
an admin action uses one of the new actions. Only their permission rows, which the bootstrap
writes again, are removed. Value lists are written out, so later changes to the code do not
change this revision.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_account_actions"
down_revision: str | None = "0010_tour_control"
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
    "TAKT_FORTSETZEN",
)
NEW_ACTIONS = ("KONTO_ANLEGEN", "KONTO_DEAKTIVIEREN", "PASSWORT_ZURUECKSETZEN")
ACTION_TABLES = ("permissions", "admin_actions")


def _in_list(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


# Data the old schema cannot hold: label -> count query. Any hit stops the downgrade.
BLOCKING = {
    "admin actions on accounts": (
        f"SELECT count(*) FROM admin_actions WHERE action IN ({_in_list(NEW_ACTIONS)})"  # noqa: S608 - constants
    ),
}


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
