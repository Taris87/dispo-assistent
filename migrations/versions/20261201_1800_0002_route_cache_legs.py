"""route_cache.legs: distance and duration per leg of a cached route

Revision ID: 0002_route_cache_legs
Revises: 0001_initial_schema
Create Date: 2026-12-01 18:00:00

One routing call through start, pickup, delivery and end gives detour and all time windows only
when the legs are kept (OPEN_QUESTIONS I45). NULL for cached "no route" answers.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0002_route_cache_legs"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("route_cache", sa.Column("legs", pg.JSONB()))


def downgrade() -> None:
    op.drop_column("route_cache", "legs")
