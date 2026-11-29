"""End-to-end crawl into Postgres with recorded fixtures (respx; no live network)."""

from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import Engine, create_engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from jobman.connectors.base import CrawlTarget, RawPosting
from jobman.connectors.registry import REGISTRY
from jobman.http.client import HttpClient
from jobman.model import PostingStatus, content_hash
from jobman.runtime.crawl import CrawlCounters, run_crawl
from jobman.storage.db import make_engine, make_session_factory
from jobman.storage.mapping import record_from_row
from jobman.storage.repository import FetchOutcome
from jobman.storage.tables import CrawlTargetRow, FetchRunRow, PostingRow, RawPostingRow, SourceRow
from tests_jobman.conftest import load_fixture
from tests_jobman.db.conftest import Clock

pytestmark = pytest.mark.postgres

GREENHOUSE = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
LEVER_US = "https://api.lever.co/v0/postings/{board}"
LEVER_EU = "https://api.eu.lever.co/v0/postings/{board}"

# (source, board, host the recording came from)
BOARDS = [
    ("greenhouse", "bitmovin", "greenhouse"),
    ("greenhouse", "storyblok", "greenhouse"),
    ("lever", "spotify", "us"),
    ("lever", "unzer", "eu"),
]


@contextmanager
def _mocked(source: str, board: str, body: Any, host: str) -> Iterator[respx.Router]:
    with respx.mock as router:
        if source == "greenhouse":
            router.get(GREENHOUSE.format(board=board)).respond(json=body)
        elif host == "us":
            router.get(LEVER_US.format(board=board)).respond(json=body)
        else:
            router.get(LEVER_US.format(board=board)).respond(404)
            router.get(LEVER_EU.format(board=board)).respond(json=body)
        yield router


def _crawl(
    sessions: sessionmaker[Session],
    http: HttpClient,
    clock: Clock,
    source: str,
    board: str,
    body: Any,
    host: str,
    company: str | None = None,
) -> CrawlCounters:
    with _mocked(source, board, body, host):
        target = CrawlTarget(source=source, key=board, company_name=company)
        return run_crawl(sessions, REGISTRY[source], target, http, now=clock)


def _items(body: Any) -> list[dict[str, Any]]:
    return list(body["jobs"] if isinstance(body, dict) else body)


def _count(session: Session, table: type[Any]) -> int:
    return session.execute(select(func.count()).select_from(table)).scalar_one()


def _snapshot(session: Session) -> dict[str, dict[str, Any]]:
    rows = session.execute(select(PostingRow)).scalars().all()
    return {
        row.posting_key: {c.key: getattr(row, c.key) for c in PostingRow.__table__.columns} for row in rows
    }


@pytest.mark.parametrize(("source", "board", "host"), BOARDS)
def test_ingesting_the_same_fixture_twice_only_moves_last_seen_at(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock, source: str, board: str, host: str
) -> None:
    body = load_fixture(source, board)
    expected = len(_items(body))

    first = _crawl(sessions, http, clock, source, board, body, host)
    assert (first.outcome, first.complete) == (FetchOutcome.OK, True)
    assert (first.items_seen, first.new, first.changed, first.parse_errors) == (expected, expected, 0, 0)
    with sessions() as session:
        before = _snapshot(session)
        raw_before = _count(session, RawPostingRow)

    second = _crawl(sessions, http, clock, source, board, body, host)
    assert (second.new, second.changed, second.unchanged) == (0, 0, expected)
    with sessions() as session:
        after = _snapshot(session)
        assert _count(session, RawPostingRow) == raw_before == expected
        assert _count(session, PostingRow) == expected
        assert _count(session, FetchRunRow) == 2
        assert _count(session, CrawlTargetRow) == 1
        assert _count(session, SourceRow) == 1

    assert before.keys() == after.keys()
    for key, row in before.items():
        moved = {column for column in row if row[column] != after[key][column]}
        assert moved == {"last_seen_at"}, key
        assert after[key]["last_seen_at"] > row["last_seen_at"]


@pytest.mark.parametrize(("source", "board", "host"), [BOARDS[0], BOARDS[3]])
def test_changed_payload_creates_raw_version_and_updates_content_hash(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock, source: str, board: str, host: str
) -> None:
    body = load_fixture(source, board)
    _crawl(sessions, http, clock, source, board, body, host)
    changed_body = deepcopy(body)
    item = _items(changed_body)[0]
    item["title" if source == "greenhouse" else "text"] = "Changed Title (m/w/d)"
    external_id = str(item["id"])

    counters = _crawl(sessions, http, clock, source, board, changed_body, host)
    assert (counters.new, counters.changed) == (0, 1)
    with sessions() as session:
        raws = (
            session.execute(select(RawPostingRow).where(RawPostingRow.external_id == external_id))
            .scalars()
            .all()
        )
        assert len(raws) == 2
        assert _count(session, RawPostingRow) == len(_items(body)) + 1
        posting = session.execute(
            select(PostingRow).where(PostingRow.external_id == external_id)
        ).scalar_one()
        record = record_from_row(posting)
        assert posting.title == "Changed Title (m/w/d)"
        assert posting.content_hash == content_hash(record.posting)
        newest = max(raws, key=lambda raw: raw.first_fetched_at)
        assert posting.raw_posting_id == newest.id
        assert posting.first_seen_at < posting.last_seen_at


def test_stored_timestamps_are_utc_whatever_the_server_zone(
    sessions: sessionmaker[Session], engine: Engine, database_url: str, http: HttpClient, clock: Clock
) -> None:
    body = load_fixture("greenhouse", "bitmovin")
    name = engine.url.database
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(text(f"ALTER DATABASE \"{name}\" SET timezone TO 'Europe/Vienna'"))
    vienna_engine = make_engine(database_url)
    try:
        with vienna_engine.connect() as connection:
            assert connection.execute(text("show timezone")).scalar_one() == "UTC"
        _crawl(make_session_factory(vienna_engine), http, clock, "greenhouse", "bitmovin", body, "greenhouse")
        with make_session_factory(vienna_engine)() as session:
            rows = session.execute(select(PostingRow)).scalars().all()
            stamps = [
                value
                for row in rows
                for value in (row.first_seen_at, row.last_seen_at, row.date_posted, row.source_updated_at)
                if value is not None
            ]
            run = session.execute(select(FetchRunRow)).scalar_one()
            stamps += [run.started_at, run.finished_at] if run.finished_at else [run.started_at]
        assert stamps
        assert all(stamp.utcoffset() == timedelta(0) for stamp in stamps)
    finally:
        vienna_engine.dispose()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'ALTER DATABASE "{name}" RESET timezone'))


def test_server_zone_is_vienna_without_the_engine_hook(engine: Engine, database_url: str) -> None:
    name = engine.url.database
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(text(f"ALTER DATABASE \"{name}\" SET timezone TO 'Europe/Vienna'"))
    plain = create_engine(database_url)
    try:
        with plain.connect() as connection:
            assert connection.execute(text("show timezone")).scalar_one() == "Europe/Vienna"
    finally:
        plain.dispose()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'ALTER DATABASE "{name}" RESET timezone'))


def test_bad_item_is_a_parse_error_and_the_rest_is_stored(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    body = deepcopy(load_fixture("greenhouse", "bitmovin"))
    assert isinstance(body, dict)
    jobs = _items(body)
    jobs[0]["title"] = None
    body["jobs"] = jobs

    counters = _crawl(sessions, http, clock, "greenhouse", "bitmovin", body, "greenhouse")
    assert counters.outcome is FetchOutcome.OK
    assert (counters.parse_errors, counters.new) == (1, len(jobs) - 1)
    with sessions() as session:
        assert _count(session, RawPostingRow) == len(jobs)
        assert _count(session, PostingRow) == len(jobs) - 1
        run = session.execute(select(FetchRunRow)).scalar_one()
        assert (run.parse_errors, run.items_seen, run.new) == (1, len(jobs), len(jobs) - 1)


def test_board_not_found(sessions: sessionmaker[Session], http: HttpClient, clock: Clock) -> None:
    with respx.mock:
        respx.get(LEVER_US.format(board="nope")).respond(404)
        respx.get(LEVER_EU.format(board="nope")).respond(404)
        counters = run_crawl(
            sessions, REGISTRY["lever"], CrawlTarget(source="lever", key="nope"), http, clock
        )
    assert counters.outcome is FetchOutcome.NOT_FOUND
    with sessions() as session:
        run = session.execute(select(FetchRunRow)).scalar_one()
        assert (run.outcome, run.http_requests, run.error_class) == ("not_found", 2, "BoardNotFoundError")
        assert run.finished_at is not None
        assert _count(session, PostingRow) == 0
        target = session.execute(select(CrawlTargetRow)).scalar_one()
        assert target.last_success_at is None


def test_http_failure_is_recorded_and_writes_no_postings(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    with respx.mock:
        respx.get(GREENHOUSE.format(board="bitmovin")).mock(side_effect=httpx.ConnectError("refused"))
        target = CrawlTarget(source="greenhouse", key="bitmovin")
        counters = run_crawl(sessions, REGISTRY["greenhouse"], target, http, clock)
    assert counters.outcome is FetchOutcome.FAILED
    with sessions() as session:
        run = session.execute(select(FetchRunRow)).scalar_one()
        assert (run.outcome, run.http_requests, run.http_errors) == ("failed", 3, 3)
        assert run.error_class == "HttpTransportError"
        assert run.complete is None
        assert _count(session, PostingRow) == 0
        assert _count(session, RawPostingRow) == 0


def test_posting_record_round_trip(sessions: sessionmaker[Session], http: HttpClient, clock: Clock) -> None:
    body = load_fixture("lever", "unzer")
    _crawl(sessions, http, clock, "lever", "unzer", body, "eu", company="Unzer")
    connector = REGISTRY["lever"]
    with sessions() as session:
        rows = session.execute(select(PostingRow)).scalars().all()
        raws = {raw.id: raw for raw in session.execute(select(RawPostingRow)).scalars()}
        target = session.execute(select(CrawlTargetRow)).scalar_one()
    assert rows
    for row in rows:
        record = record_from_row(row)
        raw = raws[record.raw_posting_id]
        expected = connector.normalize(
            RawPosting(
                source="lever",
                namespace="unzer",
                external_id=raw.external_id,
                payload=raw.payload,
                fetched_at=raw.first_fetched_at,
                org_name_hint="Unzer",
            )
        )
        assert record.posting == expected
        assert record.posting_key == f"lever:unzer:{raw.external_id}"
        assert record.status is PostingStatus.OPEN
        assert record.crawl_target_id == target.id
        assert record.company_id is None
        assert record.content_hash == content_hash(expected)
        assert record.normalizer_version == 1
        assert record.posting.hiring_organization.name == "Unzer"


def test_company_name_is_kept_for_later_runs(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    body = load_fixture("lever", "unzer")
    _crawl(sessions, http, clock, "lever", "unzer", body, "eu", company="Unzer")
    counters = _crawl(sessions, http, clock, "lever", "unzer", body, "eu")
    assert counters.changed == 0
    with sessions() as session:
        target = session.execute(select(CrawlTargetRow)).scalar_one()
        assert target.params == {"company_name": "Unzer", "lever_region": "eu"}
        names = set(session.execute(select(PostingRow.organization_name)).scalars())
    assert names == {"Unzer"}


def test_fetch_run_and_target_bookkeeping(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    body = load_fixture("greenhouse", "storyblok")
    _crawl(sessions, http, clock, "greenhouse", "storyblok", body, "greenhouse")
    with sessions() as session:
        run = session.execute(select(FetchRunRow)).scalar_one()
        target = session.execute(select(CrawlTargetRow)).scalar_one()
        source = session.execute(select(SourceRow)).scalar_one()
    assert (run.outcome, run.complete, run.http_requests, run.http_errors) == ("ok", True, 1, 0)
    assert run.items_seen == run.new == len(_items(body))
    assert run.finished_at is not None
    assert run.finished_at > run.started_at
    assert target.last_success_at == target.last_complete_at == run.finished_at
    assert (target.source_id, target.kind, target.key) == ("greenhouse", "board", "storyblok")
    assert (source.id, source.tier, source.snapshot) == ("greenhouse", 1, "FULL")


def _region(session: Session) -> object:
    return session.execute(select(CrawlTargetRow)).scalar_one().params.get("lever_region")


def test_lever_region_is_persisted_and_used_by_the_next_crawl(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    body = load_fixture("lever", "unzer")
    first = _crawl(sessions, http, clock, "lever", "unzer", body, "eu", company="Unzer")
    assert (first.outcome, first.http_requests, first.http_errors) == (FetchOutcome.OK, 2, 0)
    with sessions() as session:
        assert _region(session) == "eu"
        target = session.execute(select(CrawlTargetRow)).scalar_one()
        assert target.params["company_name"] == "Unzer"

    with _mocked("lever", "unzer", body, "eu") as router:
        second = run_crawl(sessions, REGISTRY["lever"], CrawlTarget(source="lever", key="unzer"), http, clock)
        us_calls = router.routes[0].call_count
    assert us_calls == 0
    assert (second.outcome, second.http_requests, second.http_errors) == (FetchOutcome.OK, 1, 0)
    with sessions() as session:
        assert _region(session) == "eu"
        runs = session.execute(select(FetchRunRow).order_by(FetchRunRow.started_at)).scalars().all()
        assert [run.http_errors for run in runs] == [0, 0]


def test_lever_stale_region_is_updated_in_crawl_target(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    body = load_fixture("lever", "unzer")
    _crawl(sessions, http, clock, "lever", "unzer", body, "eu")
    with respx.mock:
        eu = respx.get(LEVER_EU.format(board="unzer")).respond(404)
        us = respx.get(LEVER_US.format(board="unzer")).respond(json=body)
        counters = run_crawl(
            sessions, REGISTRY["lever"], CrawlTarget(source="lever", key="unzer"), http, clock
        )
    assert (eu.call_count, us.call_count) == (1, 1)
    assert (counters.outcome, counters.http_errors) == (FetchOutcome.OK, 0)
    with sessions() as session:
        assert _region(session) == "us"


def test_failed_listing_leaves_params_unchanged(
    sessions: sessionmaker[Session], http: HttpClient, clock: Clock
) -> None:
    body = load_fixture("lever", "unzer")
    _crawl(sessions, http, clock, "lever", "unzer", body, "eu")
    with respx.mock:
        respx.get(LEVER_EU.format(board="unzer")).respond(403)
        counters = run_crawl(
            sessions, REGISTRY["lever"], CrawlTarget(source="lever", key="unzer"), http, clock
        )
    assert counters.outcome is FetchOutcome.FAILED
    with sessions() as session:
        assert _region(session) == "eu"
