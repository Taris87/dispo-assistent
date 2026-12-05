"""candidates.approach_s: driving time from the last unloading place to the new loading place

Revision ID: 0005_candidate_approach_time
Revises: 0004_candidate_approach
Create Date: 2026-12-02 11:00:00

J47: a hit shows, next to the approach distance, how long the drive from the main tour's
unloading place to the new loading place takes, so the admin can judge whether it fits.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_candidate_approach_time"
down_revision: str | None = "0004_candidate_approach"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("candidates", sa.Column("approach_s", sa.Integer()))


def downgrade() -> None:
    op.drop_column("candidates", "approach_s")
