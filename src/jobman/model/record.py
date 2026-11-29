"""Stored posting: JobPosting plus identity, lifecycle and provenance (ADR 0002)."""

from uuid import UUID

from jobman.model.enums import CloseReason, PostingStatus
from jobman.model.posting import JobPosting, UtcDatetime, _Frozen


class PostingRecord(_Frozen):
    id: UUID
    posting_key: str
    posting: JobPosting
    company_id: UUID | None
    crawl_target_id: UUID | None
    status: PostingStatus
    first_seen_at: UtcDatetime
    last_seen_at: UtcDatetime
    missing_since: UtcDatetime | None
    closed_at: UtcDatetime | None
    close_reason: CloseReason | None
    content_hash: str
    normalizer_version: int
    raw_posting_id: UUID
