"""M2a: source terms columns (ADR 0003 compliance gate).

terms_status is text with a CHECK constraint (ADR 0004); a test keeps it equal to TermsStatus.

Revision ID: 0002_source_terms
Revises: 0001_initial
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_source_terms"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TERMS_STATUSES = ("verified", "to_verify", "blocked")


def upgrade() -> None:
    op.add_column("source", sa.Column("terms_status", sa.Text(), nullable=False, server_default="to_verify"))
    op.add_column("source", sa.Column("terms_url", sa.Text(), nullable=True))
    op.add_column("source", sa.Column("terms_checked_on", sa.Date(), nullable=True))
    op.create_check_constraint(
        "ck_source_terms_status",
        "source",
        f"terms_status IN ({', '.join(repr(v) for v in TERMS_STATUSES)})",
    )


def downgrade() -> None:
    op.drop_constraint("ck_source_terms_status", "source", type_="check")
    op.drop_column("source", "terms_checked_on")
    op.drop_column("source", "terms_url")
    op.drop_column("source", "terms_status")
