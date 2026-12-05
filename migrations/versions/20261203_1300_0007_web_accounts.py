"""web_users and web_sessions; audit values for the web app (DATA_MODEL 3.20, 4.6; J61)

Revision ID: 0007_web_accounts
Revises: 0006_persons
Create Date: 2026-12-03 13:00:00

Accounts of the web app, at most one per person, and server-side sessions. A session row holds
only the hash of the session id; the id itself lives only in the cookie. No IP addresses and no
device data (J63, M8). The read-only role sees neither table: password hashes and sessions are
not for read-only access (reports and support, DATA_MODEL 8). The app role gets its DML
rights through the default privileges of 0001.

audit_events: actor type WEB (J61) and the events WEB_LOGIN, WEB_LOGIN_FAILED, WEB_LOGOUT,
WEB_USER_LOCKED (SECURITY T19). The downgrade refuses while web audit events exist, because the
audit is append-only and is neither deleted nor rewritten; accounts and sessions are dropped
with their tables. Value lists are written out, so later changes to the code do not change
this revision.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_web_accounts"
down_revision: str | None = "0006_persons"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RO_ROLE = "dispo_assistent_ro"
ACTOR_TYPES_BEFORE = ("SYSTEM", "ADMIN", "MITGLIED")
NEW_ACTOR_TYPES = ("WEB",)
EVENT_TYPES_BEFORE = (
    "TOUR_CREATED",
    "TOUR_CHANGED",
    "TOUR_STATUS_CHANGED",
    "GAPS_RECALCULATED",
    "SEARCH_RUN",
    "SEARCH_FAILED",
    "OFFER_SEEN",
    "OFFER_DELETED",
    "CANDIDATE_STATUS_CHANGED",
    "NOTIFICATION_SENT",
    "NOTIFICATION_FAILED",
    "ACTION_APPLIED",
    "ACTION_DUPLICATE",
    "ACTION_DENIED",
    "ACTION_INVALID_STATE",
    "VEHICLE_CHANGED",
    "SETTING_CHANGED",
    "PERMISSION_CHANGED",
    "USER_ADDED",
    "USER_DEACTIVATED",
    "FOREIGN_CHAT_IGNORED",
)
NEW_EVENT_TYPES = ("WEB_LOGIN", "WEB_LOGIN_FAILED", "WEB_LOGOUT", "WEB_USER_LOCKED")


def _in_list(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _replace_audit_checks(actor_types: Sequence[str], event_types: Sequence[str]) -> None:
    for column, values in (("actor_type", actor_types), ("event_type", event_types)):
        name = f"ck_audit_events_{column}_enum"
        op.execute(f"ALTER TABLE audit_events DROP CONSTRAINT {name}")
        op.execute(
            f"ALTER TABLE audit_events ADD CONSTRAINT {name} "
            f"CHECK ({column} IN ({_in_list(values)}))"
        )


def _tz(name: str, *, nullable: bool = True) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "web_users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("username", sa.Text(), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("failed_logins", sa.Integer(), nullable=False),
        _tz("locked_until"),
        _tz("last_login_at"),
        _tz("created_at", nullable=False),
        sa.Column("created_by", sa.Uuid()),
        _tz("deactivated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_web_users"),
        sa.UniqueConstraint("username", name="uq_web_users_username"),
        sa.UniqueConstraint("person_id", name="uq_web_users_person_id"),
        sa.ForeignKeyConstraint(
            ["person_id"], ["persons.id"], name="fk_web_users_person_id_persons"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["persons.id"], name="fk_web_users_created_by_persons"
        ),
    )
    op.create_table(
        "web_sessions",
        sa.Column("id_hash", sa.Text(), nullable=False),
        sa.Column("web_user_id", sa.Uuid(), nullable=False),
        _tz("created_at", nullable=False),
        _tz("last_seen_at", nullable=False),
        _tz("expires_at", nullable=False),
        _tz("revoked_at"),
        sa.PrimaryKeyConstraint("id_hash", name="pk_web_sessions"),
        sa.ForeignKeyConstraint(
            ["web_user_id"], ["web_users.id"], name="fk_web_sessions_web_user_id_web_users"
        ),
    )
    op.create_index("ix_web_sessions_web_user_id", "web_sessions", ["web_user_id"])
    op.execute(f"REVOKE ALL ON web_users, web_sessions FROM {RO_ROLE}")
    _replace_audit_checks(
        (*ACTOR_TYPES_BEFORE, *NEW_ACTOR_TYPES), (*EVENT_TYPES_BEFORE, *NEW_EVENT_TYPES)
    )


WEB_EVENTS_QUERY = (
    "SELECT count(*) FROM audit_events "  # noqa: S608 - constants of this revision
    f"WHERE actor_type IN ({_in_list(NEW_ACTOR_TYPES)}) "
    f"OR event_type IN ({_in_list(NEW_EVENT_TYPES)})"
)


def downgrade() -> None:
    web_events = op.get_bind().execute(sa.text(WEB_EVENTS_QUERY)).scalar_one()
    if web_events:
        raise RuntimeError(
            f"downgrade of {revision} refused: {web_events} web audit events exist and the audit "
            "is append-only. Nothing was changed or deleted; restore a dump taken before the "
            "upgrade instead."
        )
    _replace_audit_checks(ACTOR_TYPES_BEFORE, EVENT_TYPES_BEFORE)
    op.drop_index("ix_web_sessions_web_user_id", table_name="web_sessions")
    op.drop_table("web_sessions")
    op.drop_table("web_users")
