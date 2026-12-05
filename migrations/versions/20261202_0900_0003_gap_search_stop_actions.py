"""gaps.search_stopped_at/_by and the admin actions of J43/J45

Revision ID: 0003_gap_search_stop_actions
Revises: 0002_route_cache_legs
Create Date: 2026-12-02 09:00:00

J43: the admin can stop the search of a gap until its end point (and resume it). J45: the
actions SUCHE_ABBRECHEN, SUCHE_FORTSETZEN and STATUS_ABRUFEN join the catalogue of DATA_MODEL
4.5, so the CHECK constraints of `permissions.action` and `admin_actions.action` are replaced.
The value lists are written out here, so later changes to the code do not change this revision.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_gap_search_stop_actions"
down_revision: str | None = "0002_route_cache_legs"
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
)
NEW_ACTIONS = ("SUCHE_ABBRECHEN", "SUCHE_FORTSETZEN", "STATUS_ABRUFEN")
TABLES = ("permissions", "admin_actions")


def _replace_action_check(actions: Sequence[str]) -> None:
    quoted = ", ".join(f"'{action}'" for action in actions)
    for table in TABLES:
        op.drop_constraint("action_enum", table, type_="check")  # convention: ck_<table>_…
        op.create_check_constraint("action_enum", table, f"action IN ({quoted})")


def upgrade() -> None:
    op.add_column("gaps", sa.Column("search_stopped_at", sa.DateTime(timezone=True)))
    op.add_column(
        "gaps",
        sa.Column(
            "search_stopped_by",
            sa.Uuid(),
            sa.ForeignKey("telegram_users.id", name="fk_gaps_search_stopped_by_telegram_users"),
        ),
    )
    _replace_action_check((*ACTIONS_BEFORE, *NEW_ACTIONS))


def downgrade() -> None:
    new = ", ".join(f"'{action}'" for action in NEW_ACTIONS)
    for table in TABLES:
        op.execute(f"DELETE FROM {table} WHERE action IN ({new})")  # noqa: S608 - constants
    _replace_action_check(ACTIONS_BEFORE)
    op.drop_column("gaps", "search_stopped_by")
    op.drop_column("gaps", "search_stopped_at")
