"""Idempotent writes on natural keys (ADR 0004, "Idempotent re-ingestion")."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum

from pydantic import JsonValue
from sqlalchemy import ColumnElement, Text, Update, any_, bindparam, func, not_, select, update
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.orm import Session

from jobman.connectors.base import CrawlTarget, Snapshot, SourceTerms
from jobman.model.enums import CloseReason, PostingStatus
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


# Posting transitions of closed detection (ADR 0002). Every statement is one set-based UPDATE scoped to the
# postings of one crawl target; the present set is bound as a single text[] parameter whatever its size.


def _in_keys(keys: Sequence[str]) -> ColumnElement[bool]:
    return PostingRow.posting_key == any_(bindparam("present_keys", list(keys), type_=ARRAY(Text)))


def _apply(session: Session, statement: Update) -> int:
    """Run a posting UPDATE and return the number of rows it changed."""
    returning = statement.returning(PostingRow.id).execution_options(synchronize_session=False)
    return len(session.execute(returning).all())


def count_open_postings(session: Session, crawl_target_id: uuid.UUID) -> int:
    statement = select(func.count()).where(
        PostingRow.crawl_target_id == crawl_target_id, PostingRow.status == PostingStatus.OPEN.value
    )
    return session.execute(statement).scalar_one()


def reopen_postings(session: Session, crawl_target_id: uuid.UUID, present_keys: Sequence[str]) -> int:
    """MISSING or CLOSED postings of the target that are listed again become OPEN."""
    return _apply(
        session,
        update(PostingRow)
        .where(
            PostingRow.crawl_target_id == crawl_target_id,
            PostingRow.status.in_([PostingStatus.MISSING.value, PostingStatus.CLOSED.value]),
            _in_keys(present_keys),
        )
        .values(status=PostingStatus.OPEN.value, missing_since=None, closed_at=None, close_reason=None),
    )


def close_absent_postings(
    session: Session,
    crawl_target_id: uuid.UUID,
    present_keys: Sequence[str],
    *,
    closed_at: datetime,
    missing_before: datetime,
) -> int:
    """MISSING postings still absent and missing since at most `missing_before` become CLOSED."""
    return _apply(
        session,
        update(PostingRow)
        .where(
            PostingRow.crawl_target_id == crawl_target_id,
            PostingRow.status == PostingStatus.MISSING.value,
            not_(_in_keys(present_keys)),
            PostingRow.missing_since <= missing_before,
        )
        .values(
            status=PostingStatus.CLOSED.value,
            closed_at=closed_at,
            close_reason=CloseReason.ABSENT_FROM_SNAPSHOT.value,
        ),
    )


def mark_missing_postings(
    session: Session, crawl_target_id: uuid.UUID, present_keys: Sequence[str], *, missing_since: datetime
) -> int:
    """OPEN postings of the target absent from the listing become MISSING."""
    return _apply(
        session,
        update(PostingRow)
        .where(
            PostingRow.crawl_target_id == crawl_target_id,
            PostingRow.status == PostingStatus.OPEN.value,
            not_(_in_keys(present_keys)),
        )
        .values(status=PostingStatus.MISSING.value, missing_since=missing_since),
    )


def previous_finished_run(
    session: Session, crawl_target_id: uuid.UUID, exclude_run_id: uuid.UUID
) -> tuple[FetchOutcome, datetime] | None:
    """Outcome and start of the latest finished run of the target other than `exclude_run_id`."""
    row = session.execute(
        select(FetchRunRow.outcome, FetchRunRow.started_at)
        .where(
            FetchRunRow.crawl_target_id == crawl_target_id,
            FetchRunRow.finished_at.is_not(None),
            FetchRunRow.id != exclude_run_id,
        )
        .order_by(FetchRunRow.started_at.desc())
        .limit(1)
    ).one_or_none()
    return None if row is None else (FetchOutcome(row.outcome), row.started_at)


def close_gone_board_postings(session: Session, crawl_target_id: uuid.UUID, *, closed_at: datetime) -> int:
    """Every OPEN or MISSING posting of the target becomes CLOSED with BOARD_GONE."""
    return _apply(
        session,
        update(PostingRow)
        .where(
            PostingRow.crawl_target_id == crawl_target_id,
            PostingRow.status.in_([PostingStatus.OPEN.value, PostingStatus.MISSING.value]),
        )
        .values(
            status=PostingStatus.CLOSED.value, closed_at=closed_at, close_reason=CloseReason.BOARD_GONE.value
        ),
    )
