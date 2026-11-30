"""Closed detection for FULL snapshot targets (ADR 0002, ROADMAP M2b), on recorded fixtures with respx."""

from copy import deepcopy
from datetime import timedelta
from typing import Any, ClassVar

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from structlog.testing import capture_logs

from jobman.connectors.base import Connector, CrawlTarget, Snapshot
from jobman.connectors.greenhouse import GreenhouseConnector
from jobman.connectors.registry import REGISTRY
from jobman.http.client import HttpClient
from jobman.model import CloseReason, PostingStatus
from jobman.runtime.crawl import CrawlCounters, run_crawl
from jobman.storage.repository import FetchOutcome
from jobman.storage.tables import CrawlTargetRow, FetchRunRow, PostingRow
from tests_jobman.conftest import load_fixture
from tests_jobman.db.conftest import Clock

pytestmark = pytest.mark.postgres

GREENHOUSE = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
BOARD = "bitmovin"
OTHER_BOARD = "storyblok"
CLOSE_AFTER = timedelta(hours=12)
JUST_UNDER = timedelta(hours=11)
NO_ID = {"title": "an item without an id makes the listing incomplete"}
OPEN, MISSING, CLOSED = PostingStatus.OPEN.value, PostingStatus.MISSING.value, PostingStatus.CLOSED.value


class PartialGreenhouse(GreenhouseConnector):
    snapshot: ClassVar[Snapshot] = Snapshot.PARTIAL


def _jobs(board: str = BOARD) -> list[dict[str, Any]]:
    body = load_fixture("greenhouse", board)
    assert isinstance(body, dict)
    jobs = body["jobs"]
    assert isinstance(jobs, list)
    return deepcopy([job for job in jobs if isinstance(job, dict)])


def _id(job: dict[str, Any]) -> str:
    return str(job["id"])


def _run(
    sessions: sessionmaker[Session],
    http: HttpClient,
    clock: Clock,
    response: httpx.Response | Exception,
    board: str,
    connector: Connector,
) -> CrawlCounters:
    with respx.mock:
        route = respx.get(GREENHOUSE.format(board=board))
        if isinstance(response, Exception):
            route.mock(side_effect=response)
        else:
            route.mock(return_value=response)
        return run_crawl(sessions, connector, CrawlTarget(source="greenhouse", key=board), http, now=clock)


def _crawl(
    sessions: sessionmaker[Session],
    http: HttpClient,
    clock: Clock,
    jobs: list[dict[str, Any]],
    board: str = BOARD,
    connector: Connector = REGISTRY["greenhouse"],
) -> CrawlCounters:
    counters = _run(sessions, http, clock, httpx.Response(200, json={"jobs": jobs}), board, connector)
    assert counters.outcome is FetchOutcome.OK
    return counters


def _not_found(
    sessions: sessionmaker[Session],
    http: HttpClient,
    clock: Clock,
    board: str = BOARD,
    connector: Connector = REGISTRY["greenhouse"],
) -> CrawlCounters:
    response = httpx.Response(404, json={"status": 404, "error": "Job not found"})
    counters = _run(sessions, http, clock, response, board, connector)
    assert counters.outcome is FetchOutcome.NOT_FOUND
    return counters


def _failed(sessions: sessionmaker[Session], http: HttpClient, clock: Clock) -> CrawlCounters:
    counters = _run(sessions, http, clock, httpx.ConnectError("refused"), BOARD, REGISTRY["greenhouse"])
    assert counters.outcome is FetchOutcome.FAILED
    return counters


def _postings(sessions: sessionmaker[Session], board: str = BOARD) -> dict[str, PostingRow]:
    with sessions() as session:
        rows = session.execute(select(PostingRow).where(PostingRow.namespace == board)).scalars().all()
    return {row.external_id: row for row in rows}


def _statuses(sessions: sessionmaker[Session], board: str = BOARD) -> dict[str, str]:
    return {key: row.status for key, row in _postings(sessions, board).items()}


def _runs(sessions: sessionmaker[Session]) -> list[FetchRunRow]:
    with sessions() as session:
        return list(session.execute(select(FetchRunRow).order_by(FetchRunRow.started_at)).scalars())


def _target(sessions: sessionmaker[Session], board: str = BOARD) -> CrawlTargetRow:
    with sessions() as session:
        return session.execute(select(CrawlTargetRow).where(CrawlTargetRow.key == board)).scalar_one()


def _assert_open(row: PostingRow) -> None:
    assert (row.status, row.missing_since, row.closed_at, row.close_reason) == (OPEN, None, None, None)


def test_missing_once_marks_missing_with_missing_since(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    jobs = _jobs()
    _crawl(sessions, http, clock, jobs)
    counters = _crawl(sessions, http, clock, jobs[1:])

    assert (counters.complete, counters.missing, counters.closed, counters.reopened) == (True, 1, 0, 0)
    postings = _postings(sessions)
    gone = postings[_id(jobs[0])]
    assert (gone.status, gone.closed_at, gone.close_reason) == (MISSING, None, None)
    assert gone.missing_since == postings[_id(jobs[1])].last_seen_at  # the seen_at of the second crawl
    assert all(postings[_id(job)].status == OPEN for job in jobs[1:])


def test_missing_twice_at_least_12_hours_apart_closes(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    jobs = _jobs()
    _crawl(sessions, http, clock, jobs)
    _crawl(sessions, http, clock, jobs[1:])
    missing_since = _postings(sessions)[_id(jobs[0])].missing_since
    clock.advance(CLOSE_AFTER)
    counters = _crawl(sessions, http, clock, jobs[1:])

    assert (counters.missing, counters.closed, counters.reopened) == (0, 1, 0)
    postings = _postings(sessions)
    gone = postings[_id(jobs[0])]
    assert (gone.status, gone.close_reason) == (CLOSED, CloseReason.ABSENT_FROM_SNAPSHOT.value)
    assert gone.closed_at == postings[_id(jobs[1])].last_seen_at
    assert gone.missing_since == missing_since


def test_missing_twice_within_12_hours_stays_missing(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    jobs = _jobs()
    _crawl(sessions, http, clock, jobs)
    _crawl(sessions, http, clock, jobs[1:])
    missing_since = _postings(sessions)[_id(jobs[0])].missing_since
    clock.advance(JUST_UNDER)
    counters = _crawl(sessions, http, clock, jobs[1:])

    assert (counters.missing, counters.closed) == (0, 0)
    gone = _postings(sessions)[_id(jobs[0])]
    assert (gone.status, gone.missing_since, gone.closed_at) == (MISSING, missing_since, None)


def test_incomplete_listing_makes_no_missing_or_closed_transitions(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    jobs = _jobs()
    _crawl(sessions, http, clock, jobs)
    _crawl(sessions, http, clock, jobs[1:])
    complete_at = _target(sessions).last_complete_at
    clock.advance(CLOSE_AFTER)
    counters = _crawl(sessions, http, clock, [*jobs[2:], NO_ID])

    assert (counters.complete, counters.missing, counters.closed) == (False, 0, 0)
    statuses = _statuses(sessions)
    assert statuses[_id(jobs[0])] == MISSING  # not closed by an incomplete listing
    assert statuses[_id(jobs[1])] == OPEN  # not marked missing by an incomplete listing
    assert _runs(sessions)[-1].complete is False
    assert _target(sessions).last_complete_at == complete_at


def test_item_whose_normalize_fails_stays_open_on_a_complete_listing(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    jobs = _jobs()
    _crawl(sessions, http, clock, jobs)
    broken = deepcopy(jobs)
    broken[0]["title"] = None
    clock.advance(CLOSE_AFTER)
    counters = _crawl(sessions, http, clock, broken)

    assert (counters.complete, counters.parse_errors, counters.missing, counters.closed) == (True, 1, 0, 0)
    _assert_open(_postings(sessions)[_id(jobs[0])])


@pytest.mark.parametrize("complete", [True, False], ids=["complete", "incomplete"])
@pytest.mark.parametrize("before", [MISSING, CLOSED])
def test_reappearance_reopens_and_clears_lifecycle_fields(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock, before: str, complete: bool
) -> None:
    jobs = _jobs()
    _crawl(sessions, http, clock, jobs)
    _crawl(sessions, http, clock, jobs[1:])
    if before == CLOSED:
        clock.advance(CLOSE_AFTER)
        _crawl(sessions, http, clock, jobs[1:])
    assert _statuses(sessions)[_id(jobs[0])] == before

    counters = _crawl(sessions, http, clock, jobs if complete else [*jobs, NO_ID])

    assert (counters.complete, counters.reopened, counters.missing, counters.closed) == (complete, 1, 0, 0)
    _assert_open(_postings(sessions)[_id(jobs[0])])
    assert _runs(sessions)[-1].reopened == 1


def test_empty_listing_of_a_large_board_is_treated_as_incomplete(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    jobs = _jobs()
    assert len(jobs) >= 5
    _crawl(sessions, http, clock, jobs)
    target = _target(sessions)
    clock.advance(CLOSE_AFTER)
    with capture_logs() as logs:
        counters = _crawl(sessions, http, clock, [])

    assert (counters.complete, counters.missing, counters.closed, counters.reopened) == (False, 0, 0, 0)
    assert set(_statuses(sessions).values()) == {OPEN}
    run = _runs(sessions)[-1]
    assert (run.outcome, run.complete, run.missing, run.closed) == ("ok", False, 0, 0)
    after = _target(sessions)
    assert after.last_complete_at == target.last_complete_at
    assert after.last_success_at == run.finished_at
    warnings = [log for log in logs if log["event"] == "listing_suspiciously_empty"]
    assert len(warnings) == 1
    assert warnings[0]["log_level"] == "warning"
    assert (warnings[0]["crawl_target_id"], warnings[0]["open_count"]) == (str(target.id), len(jobs))


def test_empty_listing_of_a_small_board_closes_over_two_crawls(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    jobs = _jobs()[:4]
    _crawl(sessions, http, clock, jobs)
    first = _crawl(sessions, http, clock, [])
    assert (first.complete, first.missing) == (True, 4)
    assert set(_statuses(sessions).values()) == {MISSING}

    clock.advance(CLOSE_AFTER)
    second = _crawl(sessions, http, clock, [])
    assert (second.complete, second.missing, second.closed) == (True, 0, 4)
    postings = _postings(sessions).values()
    assert {(row.status, row.close_reason) for row in postings} == {
        (CLOSED, CloseReason.ABSENT_FROM_SNAPSHOT.value)
    }


def test_board_gone_after_two_not_found_runs_12_hours_apart(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    jobs = _jobs()
    _crawl(sessions, http, clock, jobs)
    _crawl(sessions, http, clock, jobs[1:])
    clock.advance(CLOSE_AFTER)
    _crawl(sessions, http, clock, jobs[2:])  # jobs[0] CLOSED (absent), jobs[1] MISSING
    absent = _postings(sessions)[_id(jobs[0])]
    assert _statuses(sessions)[_id(jobs[1])] == MISSING

    first = _not_found(sessions, http, clock)
    assert first.closed == 0
    clock.advance(CLOSE_AFTER)
    second = _not_found(sessions, http, clock)

    assert second.closed == len(jobs) - 1  # every OPEN and the MISSING posting
    run = _runs(sessions)[-1]
    assert (run.outcome, run.closed) == ("not_found", len(jobs) - 1)
    postings = _postings(sessions)
    for job in jobs[1:]:
        row = postings[_id(job)]
        assert (row.status, row.close_reason, row.closed_at) == (
            CLOSED,
            CloseReason.BOARD_GONE.value,
            run.finished_at,
        )
    kept = postings[_id(jobs[0])]
    assert (kept.close_reason, kept.closed_at) == (CloseReason.ABSENT_FROM_SNAPSHOT.value, absent.closed_at)

    clock.advance(CLOSE_AFTER)
    third = _not_found(sessions, http, clock)
    assert third.closed == 0  # CLOSED rows are never re-closed or re-counted


def test_board_gone_needs_two_not_found_runs_at_least_12_hours_apart(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    jobs = _jobs()
    _crawl(sessions, http, clock, jobs)
    clock.advance(CLOSE_AFTER)
    single = _not_found(sessions, http, clock)  # previous finished run is ok
    clock.advance(JUST_UNDER)
    within = _not_found(sessions, http, clock)  # previous not_found started less than 12 h earlier

    assert (single.closed, within.closed) == (0, 0)
    assert set(_statuses(sessions).values()) == {OPEN}


@pytest.mark.parametrize("between", ["ok", "failed"])
def test_board_gone_sequence_is_reset_by_any_other_run(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock, between: str
) -> None:
    jobs = _jobs()
    _crawl(sessions, http, clock, jobs)
    _not_found(sessions, http, clock)
    clock.advance(CLOSE_AFTER)
    if between == "ok":
        _crawl(sessions, http, clock, jobs)
    else:
        _failed(sessions, http, clock)
    clock.advance(CLOSE_AFTER)  # far enough from both runs: only the outcome in between can stop the close
    after_reset = _not_found(sessions, http, clock)

    assert after_reset.closed == 0
    assert set(_statuses(sessions).values()) == {OPEN}

    clock.advance(CLOSE_AFTER)
    confirmed = _not_found(sessions, http, clock)
    assert confirmed.closed == len(jobs)


def test_board_gone_posting_reopens_when_listed_again(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    jobs = _jobs()
    _crawl(sessions, http, clock, jobs)
    _not_found(sessions, http, clock)
    clock.advance(CLOSE_AFTER)
    assert _not_found(sessions, http, clock).closed == len(jobs)

    counters = _crawl(sessions, http, clock, jobs)

    assert (counters.reopened, counters.missing, counters.closed) == (len(jobs), 0, 0)
    for row in _postings(sessions).values():
        _assert_open(row)


def test_postings_of_another_target_are_never_touched(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    other = _jobs(OTHER_BOARD)
    _crawl(sessions, http, clock, other, board=OTHER_BOARD)
    before = {key: (row.status, row.last_seen_at) for key, row in _postings(sessions, OTHER_BOARD).items()}

    jobs = _jobs()
    _crawl(sessions, http, clock, jobs)
    _crawl(sessions, http, clock, [])  # empty, but bitmovin is a large board: incomplete
    _crawl(sessions, http, clock, jobs[1:])
    clock.advance(CLOSE_AFTER)
    _crawl(sessions, http, clock, jobs[2:])
    _not_found(sessions, http, clock)
    clock.advance(CLOSE_AFTER)
    assert _not_found(sessions, http, clock).closed > 0

    after = _postings(sessions, OTHER_BOARD)
    assert {key: (row.status, row.last_seen_at) for key, row in after.items()} == before
    for row in after.values():
        _assert_open(row)


def test_transition_counters_are_stored_and_summarised(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    jobs = _jobs()
    _crawl(sessions, http, clock, jobs)
    marked = _crawl(sessions, http, clock, jobs[2:])
    clock.advance(CLOSE_AFTER)
    mixed = _crawl(sessions, http, clock, jobs[1:])  # jobs[1] reopens, jobs[0] closes

    assert (marked.missing, marked.closed, marked.reopened) == (2, 0, 0)
    assert (mixed.missing, mixed.closed, mixed.reopened) == (0, 1, 1)
    runs = _runs(sessions)
    assert [(run.missing, run.closed, run.reopened) for run in runs] == [(0, 0, 0), (2, 0, 0), (0, 1, 1)]
    seen = len(jobs) - 1
    assert mixed.summary() == (
        f"outcome=ok complete=yes seen={seen} new=0 changed=0 unchanged={seen} missing=0 closed=1 "
        f"reopened=1 parse_errors=0 http_requests=1 http_errors=0"
    )


def test_partial_snapshot_sources_make_no_transitions(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    connector = PartialGreenhouse()
    jobs = _jobs()
    _crawl(sessions, http, clock, jobs, connector=connector)
    _crawl(sessions, http, clock, jobs[1:], connector=connector)
    clock.advance(CLOSE_AFTER)
    absent = _crawl(sessions, http, clock, jobs[1:], connector=connector)
    _not_found(sessions, http, clock, connector=connector)
    clock.advance(CLOSE_AFTER)
    gone = _not_found(sessions, http, clock, connector=connector)

    assert (absent.missing, absent.closed, gone.closed) == (0, 0, 0)
    for row in _postings(sessions).values():
        _assert_open(row)
