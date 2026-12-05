"""candidates.approach_m: distance from the last unloading place to the new loading place

Revision ID: 0004_candidate_approach
Revises: 0003_gap_search_stop_actions
Create Date: 2026-12-02 10:00:00

J47: /status shows, for every order taken over, how far it is from the unloading place at the
start of the gap to the order's loading place. The value is the first leg of the route that
stage 4 computes anyway; NULL for candidates evaluated before and for those never routed.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_candidate_approach"
down_revision: str | None = "0003_gap_search_stop_actions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("candidates", sa.Column("approach_m", sa.Integer()))


def downgrade() -> None:
    op.drop_column("candidates", "approach_m")
