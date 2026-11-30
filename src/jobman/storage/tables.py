"""SQLAlchemy 2 models of the ingestion tables (ADR 0004). Alembic migrations own the schema."""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import ARRAY, Boolean, Date, DateTime, ForeignKey, Integer, SmallInteger, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map = {  # noqa: RUF012  (SQLAlchemy reads this class attribute)
        datetime: DateTime(timezone=True),
        uuid.UUID: UUID(as_uuid=True),
        dict[str, Any]: JSONB,
    }


class SourceRow(Base):
    __tablename__ = "source"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tier: Mapped[int] = mapped_column(SmallInteger)
    snapshot: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime]
    terms_status: Mapped[str] = mapped_column(Text)
    terms_url: Mapped[str | None] = mapped_column(Text)
    terms_checked_on: Mapped[date | None] = mapped_column(Date)


class CompanyRow(Base):
    __tablename__ = "company"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    normalized_name: Mapped[str] = mapped_column(Text)
    country: Mapped[str | None] = mapped_column(Text)
    website_domain: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime]


class CrawlTargetRow(Base):
    __tablename__ = "crawl_target"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("source.id"))
    kind: Mapped[str] = mapped_column(Text)
    key: Mapped[str] = mapped_column(Text)
    params: Mapped[dict[str, Any]]
    company_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("company.id"))
    last_success_at: Mapped[datetime | None]
    last_complete_at: Mapped[datetime | None]
    created_at: Mapped[datetime]


class FetchRunRow(Base):
    __tablename__ = "fetch_run"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    crawl_target_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("crawl_target.id"))
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    outcome: Mapped[str] = mapped_column(Text)
    complete: Mapped[bool | None] = mapped_column(Boolean)
    http_requests: Mapped[int] = mapped_column(Integer, default=0)
    http_errors: Mapped[int] = mapped_column(Integer, default=0)
    items_seen: Mapped[int] = mapped_column(Integer, default=0)
    new: Mapped[int] = mapped_column(Integer, default=0)
    changed: Mapped[int] = mapped_column(Integer, default=0)
    parse_errors: Mapped[int] = mapped_column(Integer, default=0)
    missing: Mapped[int] = mapped_column(Integer, default=0)
    closed: Mapped[int] = mapped_column(Integer, default=0)
    reopened: Mapped[int] = mapped_column(Integer, default=0)
    error_class: Mapped[str | None] = mapped_column(Text)
    error_detail: Mapped[str | None] = mapped_column(Text)


class RawPostingRow(Base):
    __tablename__ = "raw_posting"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("source.id"))
    namespace: Mapped[str] = mapped_column(Text)
    external_id: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(Text)
    payload: Mapped[Any] = mapped_column(JSONB)
    first_fetched_at: Mapped[datetime]
    last_fetched_at: Mapped[datetime]


class PostingRow(Base):
    __tablename__ = "posting"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    posting_key: Mapped[str] = mapped_column(Text)
    source_id: Mapped[str] = mapped_column(ForeignKey("source.id"))
    namespace: Mapped[str] = mapped_column(Text)
    external_id: Mapped[str] = mapped_column(Text)

    title: Mapped[str] = mapped_column(Text)
    description_text: Mapped[str] = mapped_column(Text)
    organization_name: Mapped[str] = mapped_column(Text)
    organization_website: Mapped[str | None] = mapped_column(Text)
    department: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    apply_url: Mapped[str | None] = mapped_column(Text)

    employment_types: Mapped[list[str]] = mapped_column(ARRAY(Text))
    program_types: Mapped[list[str]] = mapped_column(ARRAY(Text))
    seniority: Mapped[str] = mapped_column(Text)
    locations: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    remote_policy: Mapped[str] = mapped_column(Text)
    remote_eligibility: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    base_salary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    description_language: Mapped[str | None] = mapped_column(Text)
    language_requirements: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)

    date_posted: Mapped[datetime | None]
    source_updated_at: Mapped[datetime | None]
    valid_through: Mapped[datetime | None]

    company_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("company.id"))
    crawl_target_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("crawl_target.id"))
    status: Mapped[str] = mapped_column(Text)
    first_seen_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]
    missing_since: Mapped[datetime | None]
    closed_at: Mapped[datetime | None]
    close_reason: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(Text)
    normalizer_version: Mapped[int] = mapped_column(Integer)
    raw_posting_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("raw_posting.id"))
