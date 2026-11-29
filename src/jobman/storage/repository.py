"""Idempotent writes on natural keys (ADR 0004, "Idempotent re-ingestion")."""

import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from jobman.connectors.base import CrawlTarget, Snapshot, SourceTerms
from jobman.model.enums import PostingStatus
from jobman.model.identity import content_hash, posting_id, posting_key, raw_content_hash
from jobman.model.posting import JobPosting
from jobman.storage.mapping import posting_content_values
from jobman.storage.tables import CrawlTargetRow, FetchRunRow, PostingRow, RawPostingRow, SourceRow

ATS_TIER = 1


class UpsertOutcome(StrEnum):
    NEW = "NEW"
    CHANGED = "CHANGED"
    UNCHANGED = "UNCHANGED"


class FetchOutcome(StrEnum):
    RUNNING = "running"
    OK = "ok"
    NOT_FOUND = "not_found"
    FAILED = "failed"


def ensure_source(
    session: Session, source_id: str, snapshot: Snapshot, terms: SourceTerms, now: datetime
) -> None:
    """Create the source row once; on later calls only the terms columns follow the connector's code."""
    terms_values = {
        "terms_status": terms.status.value,
        "terms_url": terms.url,
        "terms_checked_on": terms.checked_on,
    }
    statement = (
        insert(SourceRow)
        .values(id=source_id, tier=ATS_TIER, snapshot=snapshot.value, created_at=now, **terms_values)
        .on_conflict_do_update(index_elements=[SourceRow.id], set_=terms_values)
    )
    session.execute(statement)


def upsert_crawl_target(
    session: Session, target: CrawlTarget, now: datetime
) -> tuple[uuid.UUID, CrawlTarget]:
    """Insert or update a crawl target keyed on (source_id, key).

    Returns the row id and the stored target (with the stored string params); a company name given
    earlier is kept when none is given now.
    """
    params: dict[str, JsonValue] = {"company_name": target.company_name} if target.company_name else {}
    statement = (
        insert(CrawlTargetRow)
        .values(
            id=uuid.uuid4(),
            source_id=target.source,
            kind=target.kind.value,
            key=target.key,
            params=params,
            created_at=now,
        )
        .on_conflict_do_update(
            index_elements=[CrawlTargetRow.source_id, CrawlTargetRow.key],
            set_={"params": CrawlTargetRow.params.op("||")(params)} if params else {"key": target.key},
        )
        .returning(CrawlTargetRow.id, CrawlTargetRow.params)
    )
    row_id, stored = session.execute(statement).one()
    stored_name = stored.get("company_name")
    stored_target = target.model_copy(
        update={
            "id": row_id,
            "company_name": stored_name if isinstance(stored_name, str) else None,
            "params": {key: value for key, value in stored.items() if isinstance(value, str)},
        }
    )
    return row_id, stored_target


def store_raw(
    session: Session,
    *,
    source_id: str,
    namespace: str,
    external_id: str,
    payload: JsonValue,
    fetched_at: datetime,
) -> uuid.UUID:
    """One row per distinct payload; an identical payload only moves last_fetched_at."""
    statement = (
        insert(RawPostingRow)
        .values(
            id=uuid.uuid4(),
            source_id=source_id,
            namespace=namespace,
            external_id=external_id,
            content_hash=raw_content_hash(payload),
            payload=payload,
            first_fetched_at=fetched_at,
            last_fetched_at=fetched_at,
        )
        .on_conflict_do_update(
            index_elements=[
                RawPostingRow.source_id,
                RawPostingRow.namespace,
                RawPostingRow.external_id,
                RawPostingRow.content_hash,
            ],
            set_={"last_fetched_at": fetched_at},
        )
        .returning(RawPostingRow.id)
    )
    return session.execute(statement).scalar_one()


def upsert_posting(
    session: Session,
    posting: JobPosting,
    *,
    crawl_target_id: uuid.UUID | None,
    raw_posting_id: uuid.UUID,
    normalizer_version: int,
    seen_at: datetime,
) -> UpsertOutcome:
    """Insert a new posting, or update it only when its content hash changed (else only last_seen_at)."""
    key = posting_key(posting.source, posting.namespace, posting.external_id)
    row_id = posting_id(key)
    digest = content_hash(posting)
    content = posting_content_values(posting)
    inserted = session.execute(
        insert(PostingRow)
        .values(
            id=row_id,
            posting_key=key,
            source_id=posting.source,
            namespace=posting.namespace,
            external_id=posting.external_id,
            company_id=None,
            crawl_target_id=crawl_target_id,
            status=PostingStatus.OPEN.value,
            first_seen_at=seen_at,
            last_seen_at=seen_at,
            content_hash=digest,
            normalizer_version=normalizer_version,
            raw_posting_id=raw_posting_id,
            **content,
        )
        .on_conflict_do_nothing(index_elements=[PostingRow.id])
        .returning(PostingRow.id)
    ).scalar_one_or_none()
    if inserted is not None:
        return UpsertOutcome.NEW

    row = session.execute(select(PostingRow).where(PostingRow.id == row_id).with_for_update()).scalar_one()
    row.last_seen_at = seen_at
    if row.content_hash == digest:
        return UpsertOutcome.UNCHANGED
    for column, value in content.items():
        setattr(row, column, value)
    row.content_hash = digest
    row.raw_posting_id = raw_posting_id
    row.normalizer_version = normalizer_version
    return UpsertOutcome.CHANGED


def start_fetch_run(session: Session, crawl_target_id: uuid.UUID, started_at: datetime) -> uuid.UUID:
    run = FetchRunRow(
        id=uuid.uuid4(),
        crawl_target_id=crawl_target_id,
        started_at=started_at,
        outcome=FetchOutcome.RUNNING.value,
    )
    session.add(run)
    session.flush()
    return run.id
