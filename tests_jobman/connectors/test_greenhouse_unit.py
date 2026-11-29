"""Greenhouse behaviour on small inline payloads (recorded boards: test_greenhouse.py)."""

from datetime import UTC, datetime

import httpx
import pytest
import respx

from jobman.connectors.base import (
    BoardNotFoundError,
    CrawlTarget,
    IdScope,
    NormalizationError,
    PostingRef,
    RawPosting,
    Snapshot,
    UnexpectedPayloadError,
)
from jobman.connectors.greenhouse import GreenhouseConnector
from jobman.http.client import HttpClient
from tests_jobman.conftest import CONTACT_URL, FakeSleep

LISTING = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
CONNECTOR = GreenhouseConnector()
TARGET = CrawlTarget(source="greenhouse", key="acme")


def _job(**overrides: object) -> dict[str, object]:
    job: dict[str, object] = {
        "id": 101,
        "title": "Backend Engineer (m/w/d)",
        "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/101?gh_src=abc",
        "company_name": "Acme GmbH",
        "content": "&lt;p&gt;Build things&lt;/p&gt;",
        "first_published": "2026-01-05T09:00:00-05:00",
        "updated_at": "2026-02-01T12:00:00-05:00",
        "location": {"name": "Vienna, Austria"},
        "departments": [{"id": 1, "name": "Engineering"}],
    }
    job.update(overrides)
    return job


def _raw(payload: object, hint: str = "acme") -> RawPosting:
    return RawPosting.model_validate(
        {
            "source": "greenhouse",
            "namespace": "acme",
            "external_id": "101",
            "payload": payload,
            "fetched_at": datetime(2026, 2, 2, tzinfo=UTC),
            "org_name_hint": hint,
        }
    )


def test_capabilities() -> None:
    assert CONNECTOR.source == "greenhouse"
    assert CONNECTOR.snapshot is Snapshot.FULL
    assert CONNECTOR.id_scope is IdScope.BOARD
    assert CONNECTOR.host_group == "greenhouse.io"
    assert CONNECTOR.normalizer_version == 1


def test_listing_request_and_result(http: HttpClient) -> None:
    with respx.mock:
        route = respx.get(LISTING, params={"content": "true"}).respond(json={"jobs": [_job(), _job(id=102)]})
        result = CONNECTOR.list_postings(TARGET, http)
    assert route.call_count == 1
    assert route.calls.last.request.headers["User-Agent"] == f"JobMan/0.1 (+{CONTACT_URL})"
    assert result.complete is True
    assert [(i.namespace, i.external_id) for i in result.items] == [("acme", "101"), ("acme", "102")]
    assert result.items[0].payload == _job()


def test_listing_item_without_id_makes_listing_incomplete(http: HttpClient) -> None:
    with respx.mock:
        respx.get(LISTING).respond(json={"jobs": [_job(), {"title": "no id"}]})
        result = CONNECTOR.list_postings(TARGET, http)
    assert result.complete is False
    assert len(result.items) == 1


def test_board_404_is_not_found_without_retry(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        route = respx.get(LISTING).respond(404, json={"status": 404, "error": "Job not found"})
        with pytest.raises(BoardNotFoundError):
            CONNECTOR.list_postings(TARGET, http)
    assert route.call_count == 1
    assert fake_sleep.delays == []


def test_server_error_is_retried(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        route = respx.get(LISTING).mock(
            side_effect=[httpx.Response(500), httpx.Response(200, json={"jobs": [_job()]})]
        )
        result = CONNECTOR.list_postings(TARGET, http)
    assert route.call_count == 2
    assert fake_sleep.delays == [2.0]
    assert len(result.items) == 1


def test_unexpected_listing_shape(http: HttpClient) -> None:
    with respx.mock:
        respx.get(LISTING).respond(json=[{"id": 1}])
        with pytest.raises(UnexpectedPayloadError):
            CONNECTOR.list_postings(TARGET, http)


def test_normalize_maps_fields() -> None:
    posting = CONNECTOR.normalize(_raw(_job()))
    assert posting.title == "Backend Engineer (m/w/d)"
    assert posting.hiring_organization.name == "Acme GmbH"
    assert posting.department == "Engineering"
    assert str(posting.url) == "https://job-boards.greenhouse.io/acme/jobs/101"
    assert posting.description_text == "Build things"
    assert [loc.raw for loc in posting.locations] == ["Vienna, Austria"]
    assert posting.date_posted == datetime(2026, 1, 5, 14, 0, tzinfo=UTC)
    assert posting.source_updated_at == datetime(2026, 2, 1, 17, 0, tzinfo=UTC)


def test_org_name_fallback_order() -> None:
    assert CONNECTOR.normalize(_raw(_job(), hint="Flag Name")).hiring_organization.name == "Acme GmbH"
    no_name = _job(company_name=None)
    assert CONNECTOR.normalize(_raw(no_name, hint="Flag Name")).hiring_organization.name == "Flag Name"
    target = CrawlTarget(source="greenhouse", key="acme")
    assert target.org_name_hint == "acme"
    assert CrawlTarget(source="greenhouse", key="acme", company_name="Acme").org_name_hint == "Acme"


def test_unparseable_date_becomes_none() -> None:
    posting = CONNECTOR.normalize(_raw(_job(first_published="soon")))
    assert posting.date_posted is None
    assert posting.source_updated_at is not None


@pytest.mark.parametrize("missing", ["title", "absolute_url"])
def test_missing_required_field_raises(missing: str) -> None:
    with pytest.raises(NormalizationError, match=missing):
        CONNECTOR.normalize(_raw(_job(**{missing: None})))


def test_non_object_payload_raises() -> None:
    with pytest.raises(NormalizationError):
        CONNECTOR.normalize(_raw(["not", "an", "object"]))


def test_fetch_detail_is_not_needed(http: HttpClient) -> None:
    assert CONNECTOR.fetch_detail(TARGET, PostingRef(external_id="101"), http) is None
