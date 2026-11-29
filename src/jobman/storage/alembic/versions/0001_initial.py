"""M1 initial schema: source, company, crawl_target, fetch_run, raw_posting, posting.

Only columns that M1 reads or writes; later milestones add their own columns in their own migrations.
Enum values are stored as text with CHECK constraints (ADR 0004); a test keeps them equal to the StrEnums.

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)

SNAPSHOTS = ("FULL", "PARTIAL")
TARGET_KINDS = ("board", "query", "feed")
FETCH_OUTCOMES = ("running", "ok", "not_found", "failed")
POSTING_STATUSES = ("OPEN", "MISSING", "CLOSED")
CLOSE_REASONS = ("ABSENT_FROM_SNAPSHOT", "EXPIRED", "TTL", "DETAIL_GONE", "BOARD_GONE")
SENIORITIES = ("STUDENT", "ENTRY", "MID", "SENIOR", "LEAD", "EXECUTIVE", "UNKNOWN")
REMOTE_POLICIES = ("ONSITE", "HYBRID", "REMOTE", "UNKNOWN")
EMPLOYMENT_TYPES = (
    "FULL_TIME",
    "PART_TIME",
    "CONTRACTOR",
    "TEMPORARY",
    "INTERN",
    "VOLUNTEER",
    "PER_DIEM",
    "OTHER",
)
PROGRAM_TYPES = ("WORKING_STUDENT", "THESIS", "TRAINEE", "APPRENTICESHIP", "GRADUATE_PROGRAM")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _array_within(column: str, values: Sequence[str]) -> str:
    return f"{column} <@ ARRAY[{', '.join(repr(v) for v in values)}]::text[]"


def _now() -> sa.TextClause:
    return sa.text("now()")


def upgrade() -> None:
    op.create_table(
        "source",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("tier", sa.SmallInteger(), nullable=False),
        sa.Column("snapshot", sa.Text(), nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=_now()),
        sa.CheckConstraint("id ~ '^[a-z][a-z0-9_]{1,31}$'", name="ck_source_id"),
        sa.CheckConstraint("tier BETWEEN 1 AND 4", name="ck_source_tier"),
        sa.CheckConstraint(_in("snapshot", SNAPSHOTS), name="ck_source_snapshot"),
    )

    op.create_table(
        "company",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("normalized_name", sa.Text(), nullable=False),
        sa.Column("country", sa.CHAR(2), nullable=True),
        sa.Column("website_domain", sa.Text(), nullable=True),
        sa.Column("created_at", TS, nullable=False, server_default=_now()),
    )

    op.create_table(
        "crawl_target",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source_id", sa.Text(), sa.ForeignKey("source.id"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("params", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("company_id", sa.Uuid(), sa.ForeignKey("company.id"), nullable=True),
        sa.Column("last_success_at", TS, nullable=True),
        sa.Column("last_complete_at", TS, nullable=True),
        sa.Column("created_at", TS, nullable=False, server_default=_now()),
        sa.CheckConstraint(_in("kind", TARGET_KINDS), name="ck_crawl_target_kind"),
        sa.UniqueConstraint("source_id", "key", name="uq_crawl_target_source_key"),
    )

    op.create_table(
        "fetch_run",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("crawl_target_id", sa.Uuid(), sa.ForeignKey("crawl_target.id"), nullable=False),
        sa.Column("started_at", TS, nullable=False),
        sa.Column("finished_at", TS, nullable=True),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("complete", sa.Boolean(), nullable=True),
        sa.Column("http_requests", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("http_errors", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("items_seen", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("new", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("changed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("parse_errors", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_class", sa.Text(), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("outcome", FETCH_OUTCOMES), name="ck_fetch_run_outcome"),
    )
    op.create_index("ix_fetch_run_target_started", "fetch_run", ["crawl_target_id", "started_at"])

    op.create_table(
        "raw_posting",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source_id", sa.Text(), sa.ForeignKey("source.id"), nullable=False),
        sa.Column("namespace", sa.Text(), nullable=False, server_default=""),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.CHAR(64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("first_fetched_at", TS, nullable=False),
        sa.Column("last_fetched_at", TS, nullable=False),
        sa.UniqueConstraint(
            "source_id", "namespace", "external_id", "content_hash", name="uq_raw_posting_content"
        ),
    )

    op.create_table(
        "posting",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("posting_key", sa.Text(), nullable=False, unique=True),
        sa.Column("source_id", sa.Text(), sa.ForeignKey("source.id"), nullable=False),
        sa.Column("namespace", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description_text", sa.Text(), nullable=False),
        sa.Column("organization_name", sa.Text(), nullable=False),
        sa.Column("organization_website", sa.Text(), nullable=True),
        sa.Column("department", sa.Text(), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("apply_url", sa.Text(), nullable=True),
        sa.Column("employment_types", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("program_types", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("seniority", sa.Text(), nullable=False),
        sa.Column("locations", postgresql.JSONB(), nullable=False),
        sa.Column("remote_policy", sa.Text(), nullable=False),
        sa.Column("remote_eligibility", postgresql.JSONB(), nullable=True),
        sa.Column("base_salary", postgresql.JSONB(), nullable=True),
        sa.Column("description_language", sa.CHAR(2), nullable=True),
        sa.Column("language_requirements", postgresql.JSONB(), nullable=False),
        sa.Column("date_posted", TS, nullable=True),
        sa.Column("source_updated_at", TS, nullable=True),
        sa.Column("valid_through", TS, nullable=True),
        sa.Column("company_id", sa.Uuid(), sa.ForeignKey("company.id"), nullable=True),
        sa.Column("crawl_target_id", sa.Uuid(), sa.ForeignKey("crawl_target.id"), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("first_seen_at", TS, nullable=False),
        sa.Column("last_seen_at", TS, nullable=False),
        sa.Column("missing_since", TS, nullable=True),
        sa.Column("closed_at", TS, nullable=True),
        sa.Column("close_reason", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.CHAR(64), nullable=False),
        sa.Column("normalizer_version", sa.Integer(), nullable=False),
        sa.Column("raw_posting_id", sa.Uuid(), sa.ForeignKey("raw_posting.id"), nullable=False),
        sa.CheckConstraint(_in("status", POSTING_STATUSES), name="ck_posting_status"),
        sa.CheckConstraint(
            f"close_reason IS NULL OR {_in('close_reason', CLOSE_REASONS)}", name="ck_posting_close_reason"
        ),
        sa.CheckConstraint(_in("seniority", SENIORITIES), name="ck_posting_seniority"),
        sa.CheckConstraint(_in("remote_policy", REMOTE_POLICIES), name="ck_posting_remote_policy"),
        sa.CheckConstraint(
            _array_within("employment_types", EMPLOYMENT_TYPES), name="ck_posting_employment_types"
        ),
        sa.CheckConstraint(_array_within("program_types", PROGRAM_TYPES), name="ck_posting_program_types"),
    )
    op.create_index("ix_posting_source_namespace", "posting", ["source_id", "namespace"])
    op.create_index("ix_posting_crawl_target", "posting", ["crawl_target_id"])


def downgrade() -> None:
    op.drop_index("ix_posting_crawl_target", table_name="posting")
    op.drop_index("ix_posting_source_namespace", table_name="posting")
    op.drop_table("posting")
    op.drop_table("raw_posting")
    op.drop_index("ix_fetch_run_target_started", table_name="fetch_run")
    op.drop_table("fetch_run")
    op.drop_table("crawl_target")
    op.drop_table("company")
    op.drop_table("source")
