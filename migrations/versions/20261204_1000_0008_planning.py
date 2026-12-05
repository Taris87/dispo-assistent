"""Planning after "Übernehme ich": return choice, withdrawn orders, new admin actions (WP 2.5)

Revision ID: 0008_planning
Revises: 0007_web_accounts
Create Date: 2026-12-04 10:00:00

Additions only, no existing row is rebuilt:

- `tours.return_choice` (J43): KOMPLETT, EIN_AUFTRAG, KEIN_AUFTRAG; NULL = not chosen yet.
- candidate status ZURUECKGEZOGEN (J44, J71): the last order taken over was withdrawn.
- admin actions ZURUECKZIEHEN and RUECKFAHRT_WAEHLEN (J43, J44) for `permissions` and
  `admin_actions`; their permission rows come from the bootstrap (ADMIN allowed).

The downgrade never deletes or rewrites data the old schema cannot hold (J69): it refuses while
a tour has a return choice, a candidate is ZURUECKGEZOGEN or an admin action uses one of the new
actions. Only the permission rows of the new actions, which the bootstrap writes again, are
removed. Value lists are written out, so later changes to the code do not change this revision.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_planning"
down_revision: str | None = "0007_web_accounts"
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
)
NEW_ACTIONS = ("ZURUECKZIEHEN", "RUECKFAHRT_WAEHLEN")
ACTION_TABLES = ("permissions", "admin_actions")

STATUSES_BEFORE = (
    "VERWORFEN",
    "BEREIT",
    "GEMELDET",
    "ZURUECKGESTELLT",
    "UEBERNOMMEN",
    "ABGELEHNT",
    "IN_TOUR",
    "VERGEBEN",
    "ABGELAUFEN",
)
NEW_STATUSES = ("ZURUECKGEZOGEN",)
RETURN_CHOICES = ("KOMPLETT", "EIN_AUFTRAG", "KEIN_AUFTRAG")

# Data the old schema cannot hold: label -> count query. Any hit stops the downgrade.
BLOCKING = {
    "tours with a return choice": "SELECT count(*) FROM tours WHERE return_choice IS NOT NULL",
    "withdrawn candidates": "SELECT count(*) FROM candidates WHERE status = 'ZURUECKGEZOGEN'",
    "admin actions ZURUECKZIEHEN or RUECKFAHRT_WAEHLEN": (
        "SELECT count(*) FROM admin_actions WHERE action IN ('ZURUECKZIEHEN', 'RUECKFAHRT_WAEHLEN')"
    ),
}


def _in_list(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _replace_check(table: str, name: str, column: str, values: Sequence[str]) -> None:
    op.drop_constraint(name, table, type_="check")  # convention: ck_<table>_<name>
    op.create_check_constraint(name, table, f"{column} IN ({_in_list(values)})")


def upgrade() -> None:
    op.add_column("tours", sa.Column("return_choice", sa.Text()))
    op.create_check_constraint(
        "return_choice_enum", "tours", f"return_choice IN ({_in_list(RETURN_CHOICES)})"
    )
    _replace_check("candidates", "status_enum", "status", (*STATUSES_BEFORE, *NEW_STATUSES))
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
    _replace_check("candidates", "status_enum", "status", STATUSES_BEFORE)
    op.drop_constraint("return_choice_enum", "tours", type_="check")
    op.drop_column("tours", "return_choice")
