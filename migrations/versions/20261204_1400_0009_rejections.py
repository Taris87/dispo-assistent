"""exclusions and rejection_stats: "Ablehnen" with exclusion and reason (WP 2.6)

Revision ID: 0009_rejections
Revises: 0008_planning
Create Date: 2026-12-04 14:00:00

Additions only, no existing row is rebuilt:

- `exclusions` (DATA_MODEL 3.9; J30, J75): an offer excluded for one main tour or for all
  vehicles, keyed by the hash of the offer number (J59). It holds as long as its offer and goes
  with it in the deletion job; `expires_at` is the offer's deadline when it was created.
- `rejection_stats` (DATA_MODEL 3.17; J78): one row per rejection with day, vehicle, gap type,
  reason and scope; no offer content, no offer id, kept without limit.

Both tables get their DML rights for the app role and SELECT for the read-only role through the
default privileges of 0001. The admin actions AUSSCHLIESSEN_TOUR, AUSSCHLIESSEN_ALLE,
NICHT_AUSSCHLIESSEN and GRUND exist since 0001. The downgrade never deletes data the old schema
cannot hold (J69): it refuses while either table has rows. Value lists are written out, so later
changes to the code do not change this revision.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_rejections"
down_revision: str | None = "0008_planning"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EXCLUSION_SCOPES = ("TOUR", "ALLE")
GAP_TYPES = ("RUECKFAHRT", "ZULADUNG", "ANFAHRT", "ZWISCHEN_AUFTRAEGEN", "FREIER_TAG")
REASONS = ("PREIS", "ZEIT", "STRECKE", "ANBIETER", "SONSTIGES", "OHNE")
STAT_SCOPES = ("TOUR", "ALLE", "KEIN_AUSSCHLUSS")

# Data the old schema cannot hold: label -> count query. Any hit stops the downgrade.
BLOCKING = {
    "exclusions": "SELECT count(*) FROM exclusions",
    "rejection statistics": "SELECT count(*) FROM rejection_stats",
}


def _in_list(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _tz(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False)


def upgrade() -> None:
    op.create_table(
        "exclusions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("offer_public_id_hash", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("tour_id", sa.Uuid()),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        _tz("created_at"),
        _tz("expires_at"),
        sa.PrimaryKeyConstraint("id", name="pk_exclusions"),
        sa.ForeignKeyConstraint(["tour_id"], ["tours.id"], name="fk_exclusions_tour_id_tours"),
        sa.ForeignKeyConstraint(
            ["created_by"], ["persons.id"], name="fk_exclusions_created_by_persons"
        ),
        sa.CheckConstraint(f"scope IN ({_in_list(EXCLUSION_SCOPES)})", name="scope_enum"),
        sa.CheckConstraint("(scope = 'TOUR') = (tour_id IS NOT NULL)", name="tour_matches_scope"),
    )
    op.create_index("ix_exclusions_offer_public_id_hash", "exclusions", ["offer_public_id_hash"])
    op.create_table(
        "rejection_stats",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("vehicle_id", sa.Uuid(), nullable=False),
        sa.Column("gap_type", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_rejection_stats"),
        sa.ForeignKeyConstraint(
            ["vehicle_id"], ["vehicles.id"], name="fk_rejection_stats_vehicle_id_vehicles"
        ),
        sa.CheckConstraint(f"gap_type IN ({_in_list(GAP_TYPES)})", name="gap_type_enum"),
        sa.CheckConstraint(f"reason IN ({_in_list(REASONS)})", name="reason_enum"),
        sa.CheckConstraint(f"scope IN ({_in_list(STAT_SCOPES)})", name="scope_enum"),
    )
    op.create_index("ix_rejection_stats_day", "rejection_stats", ["day"])


def downgrade() -> None:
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
    op.drop_index("ix_rejection_stats_day", table_name="rejection_stats")
    op.drop_table("rejection_stats")
    op.drop_index("ix_exclusions_offer_public_id_hash", table_name="exclusions")
    op.drop_table("exclusions")
