"""M2b: per-run posting transition counters on fetch_run (ADR 0002 closed detection).

Revision ID: 0003_fetch_run_transitions
Revises: 0002_source_terms
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_fetch_run_transitions"
down_revision: str | None = "0002_source_terms"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COUNTERS = ("missing", "closed", "reopened")


def upgrade() -> None:
    for column in COUNTERS:
        op.add_column("fetch_run", sa.Column(column, sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    for column in reversed(COUNTERS):
        op.drop_column("fetch_run", column)
