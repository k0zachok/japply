"""One crawl of one target, end to end: fetch, raw store, normalize, upsert, fetch_run row."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from jobman.connectors.base import (
    BoardNotFoundError,
    Connector,
    CrawlTarget,
    ListingResult,
    NormalizationError,
    UnexpectedPayloadError,
)
from jobman.http.client import HttpClient, HttpError
from jobman.storage.repository import (
    FetchOutcome,
    UpsertOutcome,
    ensure_source,
    start_fetch_run,
    store_raw,
    upsert_crawl_target,
    upsert_posting,
)
from jobman.storage.tables import CrawlTargetRow, FetchRunRow

_log = structlog.get_logger(__name__)

MAX_ERROR_DETAIL = 2000


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(slots=True)
class CrawlCounters:
    outcome: FetchOutcome = FetchOutcome.RUNNING
    complete: bool | None = None
    items_seen: int = 0
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    parse_errors: int = 0
    http_requests: int = 0
    http_errors: int = 0

    def summary(self) -> str:
        complete = "unknown" if self.complete is None else ("yes" if self.complete else "no")
        return (
            f"outcome={self.outcome.value} complete={complete} seen={self.items_seen} new={self.new} "
            f"changed={self.changed} unchanged={self.unchanged} parse_errors={self.parse_errors} "
            f"http_requests={self.http_requests} http_errors={self.http_errors}"
        )


def _finish(
    session: Session,
    run_id: uuid.UUID,
    counters: CrawlCounters,
    finished_at: datetime,
    error: Exception | None = None,
) -> None:
    run = session.get_one(FetchRunRow, run_id)
    run.finished_at = finished_at
    run.outcome = counters.outcome.value
    run.complete = counters.complete
    run.http_requests = counters.http_requests
    run.http_errors = counters.http_errors
    run.items_seen = counters.items_seen
    run.new = counters.new
    run.changed = counters.changed
    run.parse_errors = counters.parse_errors
    if error is not None:
        run.error_class = type(error).__name__
        run.error_detail = str(error)[:MAX_ERROR_DETAIL]


def run_crawl(
    sessions: sessionmaker[Session],
    connector: Connector,
    target: CrawlTarget,
    http: HttpClient,
    now: Callable[[], datetime] = utc_now,
) -> CrawlCounters:
    """Crawl one target. Items are written in one transaction together with the run's final counters."""
    with sessions.begin() as session:
        ensure_source(session, connector.source, connector.snapshot, connector.terms, now())
        target_id, target = upsert_crawl_target(session, target, now())
        run_id = start_fetch_run(session, target_id, now())
    log = _log.bind(
        source=connector.source, board=target.key, crawl_target_id=str(target_id), fetch_run_id=str(run_id)
    )

    counters = CrawlCounters()
    http.reset_counters()
    try:
        listing = connector.list_postings(target, http)
    except BoardNotFoundError as exc:
        counters.outcome = FetchOutcome.NOT_FOUND
        log.warning("board_not_found", error=str(exc))
        return _close_failed(sessions, run_id, counters, http, now(), exc)
    except (HttpError, UnexpectedPayloadError) as exc:
        counters.outcome = FetchOutcome.FAILED
        log.error("crawl_failed", error_class=type(exc).__name__, error=str(exc))
        return _close_failed(sessions, run_id, counters, http, now(), exc)

    counters.complete = listing.complete
    counters.http_requests, counters.http_errors = http.requests, http.errors
    try:
        _store_listing(sessions, connector, listing, target_id, run_id, counters, log, now)
    except SQLAlchemyError as exc:
        counters.outcome = FetchOutcome.FAILED
        counters.new = counters.changed = counters.unchanged = 0  # the item transaction was rolled back
        log.error("crawl_store_failed", error_class=type(exc).__name__, error=str(exc)[:500])
        _close_failed(sessions, run_id, counters, http, now(), exc)
        raise
    log.info("crawl_finished", **_as_log(counters))
    return counters


def _store_listing(
    sessions: sessionmaker[Session],
    connector: Connector,
    listing: ListingResult,
    target_id: uuid.UUID,
    run_id: uuid.UUID,
    counters: CrawlCounters,
    log: structlog.typing.FilteringBoundLogger,
    now: Callable[[], datetime],
) -> None:
    seen_at = now()
    with sessions.begin() as session:
        for raw in listing.items:
            counters.items_seen += 1
            raw_id = store_raw(
                session,
                source_id=raw.source,
                namespace=raw.namespace,
                external_id=raw.external_id,
                payload=raw.payload,
                fetched_at=raw.fetched_at,
            )
            try:
                posting = connector.normalize(raw)
            except (NormalizationError, ValidationError) as exc:
                counters.parse_errors += 1
                log.warning(
                    "normalize_failed",
                    external_id=raw.external_id,
                    error_class=type(exc).__name__,
                    error=str(exc)[:500],
                )
                continue
            outcome = upsert_posting(
                session,
                posting,
                crawl_target_id=target_id,
                raw_posting_id=raw_id,
                normalizer_version=connector.normalizer_version,
                seen_at=seen_at,
            )
            if outcome is UpsertOutcome.NEW:
                counters.new += 1
            elif outcome is UpsertOutcome.CHANGED:
                counters.changed += 1
            else:
                counters.unchanged += 1
        counters.outcome = FetchOutcome.OK
        finished_at = now()
        _finish(session, run_id, counters, finished_at)
        target_row = session.get_one(CrawlTargetRow, target_id)
        target_row.last_success_at = finished_at
        if listing.params_update:
            target_row.params = {**target_row.params, **listing.params_update}
        if listing.complete:
            target_row.last_complete_at = finished_at


def _as_log(counters: CrawlCounters) -> dict[str, object]:
    return {
        "outcome": counters.outcome.value,
        "complete": counters.complete,
        "items_seen": counters.items_seen,
        "new": counters.new,
        "changed": counters.changed,
        "unchanged": counters.unchanged,
        "parse_errors": counters.parse_errors,
        "http_requests": counters.http_requests,
        "http_errors": counters.http_errors,
    }


def _close_failed(
    sessions: sessionmaker[Session],
    run_id: uuid.UUID,
    counters: CrawlCounters,
    http: HttpClient,
    finished_at: datetime,
    error: Exception,
) -> CrawlCounters:
    counters.http_requests, counters.http_errors = http.requests, http.errors
    with sessions.begin() as session:
        _finish(session, run_id, counters, finished_at, error)
    return counters
