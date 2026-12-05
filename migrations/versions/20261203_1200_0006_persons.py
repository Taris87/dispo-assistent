"""telegram_users becomes persons; admin_actions gets source and person_id (J61)

Revision ID: 0006_persons
Revises: 0005_candidate_approach_time
Create Date: 2026-12-03 12:00:00

J61: one table for everybody who acts, with an optional Telegram user id and (from 0007) an
optional web account. The table is renamed, not copied: every row keeps its id, so all foreign
keys ("who acted": tours.created_by and confirmed_by, gaps.requested_by and search_stopped_by,
settings.changed_by, permissions.changed_by) and every audit_events.actor_id stay valid without
rewriting. Only constraint names change. The role FAHRER is prepared as a value (J66).

admin_actions: `source` (all existing rows TELEGRAM), `person_id` without FK (I21), filled via
the Telegram user id; unknown senders keep NULL. `telegram_user_id` becomes optional and is set
exactly for source TELEGRAM.

The downgrade never deletes or rewrites data the old schema cannot hold (persons without a
Telegram id, role FAHRER, actions from the web): it refuses and changes nothing; restore a dump
instead (approved by the project lead, 03.12.2026). Seeded FAHRER permission rows that allow
nothing are dropped, because a missing row means the same. Value lists are written out here,
so later changes to the code do not change this revision.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_persons"
down_revision: str | None = "0005_candidate_approach_time"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES_BEFORE = ("ADMIN", "MITGLIED")
ROLES_AFTER = (*ROLES_BEFORE, "FAHRER")
SOURCES = ("TELEGRAM", "WEB")
# Every "who acted" column (J61); their FKs follow the renamed table by themselves.
ACTOR_COLUMNS = (
    ("permissions", "changed_by"),
    ("settings", "changed_by"),
    ("tours", "created_by"),
    ("tours", "confirmed_by"),
    ("gaps", "requested_by"),
    ("gaps", "search_stopped_by"),
)
# Constraints of the renamed table: name in telegram_users -> name in persons.
OWN_CONSTRAINTS = (
    ("pk_telegram_users", "pk_persons"),
    ("uq_telegram_users_telegram_user_id", "uq_persons_telegram_user_id"),
    ("ck_telegram_users_role_enum", "ck_persons_role_enum"),
)
# Data the old schema cannot hold: label -> count query. Any hit stops the downgrade.
BLOCKING = {
    "persons without a Telegram user id": (
        "SELECT count(*) FROM persons WHERE telegram_user_id IS NULL"
    ),
    "persons with role FAHRER": "SELECT count(*) FROM persons WHERE role = 'FAHRER'",
    "permissions granted to role FAHRER": (
        "SELECT count(*) FROM permissions WHERE role = 'FAHRER' AND allowed"
    ),
    "admin actions with source WEB": "SELECT count(*) FROM admin_actions WHERE source = 'WEB'",
}


def _in_list(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _replace_role_checks(roles: Sequence[str]) -> None:
    for table in ("persons", "permissions"):
        name = f"ck_{table}_role_enum"
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {name}")
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK (role IN ({_in_list(roles)}))")


def _rename_actor_foreign_keys(old: str, new: str) -> None:
    for table, column in ACTOR_COLUMNS:
        op.execute(
            f"ALTER TABLE {table} RENAME CONSTRAINT fk_{table}_{column}_{old} "
            f"TO fk_{table}_{column}_{new}"
        )


def upgrade() -> None:
    op.execute("ALTER TABLE telegram_users RENAME TO persons")
    for old, new in OWN_CONSTRAINTS:
        op.execute(f"ALTER TABLE persons RENAME CONSTRAINT {old} TO {new}")
    op.execute("ALTER TABLE persons ALTER COLUMN telegram_user_id DROP NOT NULL")
    _replace_role_checks(ROLES_AFTER)
    _rename_actor_foreign_keys("telegram_users", "persons")

    op.add_column("admin_actions", sa.Column("source", sa.Text()))
    op.add_column("admin_actions", sa.Column("person_id", sa.Uuid()))
    op.execute("UPDATE admin_actions SET source = 'TELEGRAM'")
    op.execute(
        "UPDATE admin_actions AS a SET person_id = p.id FROM persons AS p "
        "WHERE p.telegram_user_id = a.telegram_user_id"
    )
    op.execute("ALTER TABLE admin_actions ALTER COLUMN source SET NOT NULL")
    op.execute("ALTER TABLE admin_actions ALTER COLUMN telegram_user_id DROP NOT NULL")
    op.execute(
        "ALTER TABLE admin_actions ADD CONSTRAINT ck_admin_actions_source_enum "
        f"CHECK (source IN ({_in_list(SOURCES)}))"
    )
    op.execute(
        "ALTER TABLE admin_actions ADD CONSTRAINT ck_admin_actions_telegram_user_id_matches_source "
        "CHECK ((source = 'TELEGRAM') = (telegram_user_id IS NOT NULL))"
    )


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
    op.execute("DELETE FROM permissions WHERE role = 'FAHRER'")  # only "no" rows are left

    op.execute(
        "ALTER TABLE admin_actions DROP CONSTRAINT ck_admin_actions_telegram_user_id_matches_source"
    )
    op.execute("ALTER TABLE admin_actions DROP CONSTRAINT ck_admin_actions_source_enum")
    op.execute("ALTER TABLE admin_actions ALTER COLUMN telegram_user_id SET NOT NULL")
    op.drop_column("admin_actions", "person_id")
    op.drop_column("admin_actions", "source")

    _rename_actor_foreign_keys("persons", "telegram_users")
    _replace_role_checks(ROLES_BEFORE)
    op.execute("ALTER TABLE persons ALTER COLUMN telegram_user_id SET NOT NULL")
    for old, new in OWN_CONSTRAINTS:
        op.execute(f"ALTER TABLE persons RENAME CONSTRAINT {new} TO {old}")
    op.execute("ALTER TABLE persons RENAME TO telegram_users")
