"""Ashby behaviour on small inline payloads.

The bodies below are minimal synthetic dicts written from the official Job Postings API docs
(https://developers.ashbyhq.com/docs/public-job-posting-api), not recorded fixtures. Fixture-based tests
(test_ashby.py) follow after the first confirmed recording session.
"""

from datetime import UTC, date, datetime

import pytest
import respx
from structlog.testing import capture_logs

from jobman import cli
from jobman.connectors.ashby import AshbyConnector
from jobman.connectors.base import (
    BoardNotFoundError,
    CrawlTarget,
    IdScope,
    NormalizationError,
    PostingRef,
    RawPosting,
    Snapshot,
    SourceTerms,
    TermsStatus,
    UnexpectedPayloadError,
)
from jobman.http.client import HttpClient
from jobman.model import EmploymentType, RemotePolicy
from tests_jobman.conftest import FakeSleep

LISTING = "https://api.ashbyhq.com/posting-api/job-board/acme"
CONNECTOR = AshbyConnector()
TARGET = CrawlTarget(source="ashby", key="acme", company_name="Acme")
JOB_ID = "4f2a7c1e-0000-4000-8000-000000000001"


def _job(**overrides: object) -> dict[str, object]:
    job: dict[str, object] = {
        "id": JOB_ID,
        "title": "Platform Engineer (m/w/d)",
        "location": "Vienna",
        "secondaryLocations": [
            {
                "location": "Berlin",
                "address": {
                    "addressLocality": "Berlin",
                    "addressRegion": "Berlin",
                    "addressCountry": "Germany",
                },
            }
        ],
        "department": "Engineering",
        "team": "Platform",
        "isRemote": True,
        "workplaceType": "Hybrid",
        "descriptionHtml": "<p>We run the platform.</p><ul><li>Kubernetes</li><li>Go</li></ul>",
        "descriptionPlain": "We run the platform. Kubernetes, Go",
        "publishedAt": "2026-11-20T09:30:00.000+01:00",
        "employmentType": "FullTime",
        "address": {
            "postalAddress": {
                "addressLocality": "Vienna",
                "addressRegion": "Vienna",
                "addressCountry": "Austria",
            }
        },
        "jobUrl": f"https://jobs.ashbyhq.com/acme/{JOB_ID}?utm_source=x",
        "applyUrl": f"https://jobs.ashbyhq.com/acme/{JOB_ID}/application",
        "isListed": True,
    }
    job.update(overrides)
    return job


def _body(*jobs: object) -> dict[str, object]:
    return {"apiVersion": "1", "jobs": list(jobs)}


def _raw(payload: object) -> RawPosting:
    return RawPosting.model_validate(
        {
            "source": "ashby",
            "namespace": "acme",
            "external_id": JOB_ID,
            "payload": payload,
            "fetched_at": datetime(2026, 12, 5, tzinfo=UTC),
            "org_name_hint": "Acme",
        }
    )


def test_capabilities() -> None:
    assert CONNECTOR.source == "ashby"
    assert CONNECTOR.snapshot is Snapshot.FULL
    assert CONNECTOR.id_scope is IdScope.BOARD
    assert CONNECTOR.host_group == "ashbyhq.com"
    assert CONNECTOR.normalizer_version == 1
    assert CONNECTOR.terms == SourceTerms(
        status=TermsStatus.TO_VERIFY,
        url="https://developers.ashbyhq.com/docs/public-job-posting-api",
        checked_on=date(2026, 12, 5),
    )


def test_listing_request(http: HttpClient) -> None:
    job = _job()
    with respx.mock:
        route = respx.get(LISTING, params={"includeCompensation": "true"}).respond(json=_body(job))
        result = CONNECTOR.list_postings(TARGET, http)
    assert route.call_count == 1
    assert (http.requests, http.errors) == (1, 0)
    assert result.complete is True
    assert result.params_update == {}
    assert [item.external_id for item in result.items] == [JOB_ID]
    item = result.items[0]
    assert (item.source, item.namespace, item.org_name_hint) == ("ashby", "acme", "Acme")
    assert item.payload == job


def test_404_is_board_not_found(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        respx.get(LISTING).respond(404)
        with pytest.raises(BoardNotFoundError, match="acme"):
            CONNECTOR.list_postings(TARGET, http)
    assert (http.requests, http.errors) == (1, 0)
    assert fake_sleep.delays == []


@pytest.mark.parametrize("body", [[], {"apiVersion": "1"}, {"jobs": {}}, "text"])
def test_unexpected_listing_shape(body: object, http: HttpClient) -> None:
    with respx.mock:
        respx.get(LISTING).respond(json=body)
        with pytest.raises(UnexpectedPayloadError):
            CONNECTOR.list_postings(TARGET, http)


def test_item_without_id_makes_listing_incomplete(http: HttpClient) -> None:
    without_id = _job()
    del without_id["id"]
    with respx.mock, capture_logs() as logs:
        respx.get(LISTING).respond(json=_body(_job(), without_id, "not an object"))
        result = CONNECTOR.list_postings(TARGET, http)
    assert result.complete is False
    assert [item.external_id for item in result.items] == [JOB_ID]
    events = [log for log in logs if log["event"] == "listing_item_without_id"]
    assert len(events) == 2
    assert all((e["source"], e["board"]) == ("ashby", "acme") for e in events)


def test_unlisted_items_are_skipped_without_incompleteness(http: HttpClient) -> None:
    unlisted_without_id = _job(isListed=False)
    del unlisted_without_id["id"]
    no_flag = _job(id="3")
    del no_flag["isListed"]
    jobs = [_job(id="1"), _job(id="2", isListed=False), unlisted_without_id, no_flag]
    with respx.mock, capture_logs() as logs:
        respx.get(LISTING).respond(json=_body(*jobs))
        result = CONNECTOR.list_postings(TARGET, http)
    assert result.complete is True
    assert [item.external_id for item in result.items] == ["1", "3"]
    assert [log["count"] for log in logs if log["event"] == "listing_unlisted_skipped"] == [2]
    assert not [log for log in logs if log["event"] == "listing_item_without_id"]


@pytest.mark.parametrize("flag", ["false", None, 0])
def test_non_boolean_is_listed_counts_as_listed(flag: object, http: HttpClient) -> None:
    with respx.mock:
        respx.get(LISTING).respond(json=_body(_job(isListed=flag)))
        result = CONNECTOR.list_postings(TARGET, http)
    assert [item.external_id for item in result.items] == [JOB_ID]


def test_normalize_maps_fields() -> None:
    posting = CONNECTOR.normalize(_raw(_job()))
    assert (posting.source, posting.namespace, posting.external_id) == ("ashby", "acme", JOB_ID)
    assert posting.title == "Platform Engineer (m/w/d)"
    assert posting.hiring_organization.name == "Acme"
    assert posting.department == "Engineering"
    assert str(posting.url) == f"https://jobs.ashbyhq.com/acme/{JOB_ID}"
    assert str(posting.apply_url) == f"https://jobs.ashbyhq.com/acme/{JOB_ID}/application"
    assert posting.employment_types == {EmploymentType.FULL_TIME}
    assert posting.remote_policy is RemotePolicy.HYBRID
    assert [(loc.raw, loc.country) for loc in posting.locations] == [("Vienna", None), ("Berlin", None)]
    assert posting.date_posted == datetime(2026, 11, 20, 8, 30, tzinfo=UTC)
    assert posting.source_updated_at is None
    assert posting.base_salary is None
    assert posting.description_text == "We run the platform.\n\n• Kubernetes\n\n• Go"


def test_secondary_locations_are_deduplicated_and_junk_dropped() -> None:
    secondary = [{"location": "Berlin"}, {"location": "Vienna"}, {"location": " "}, "Graz", {"address": {}}]
    posting = CONNECTOR.normalize(_raw(_job(secondaryLocations=secondary)))
    assert [loc.raw for loc in posting.locations] == ["Vienna", "Berlin"]


def test_no_location_gives_no_locations() -> None:
    posting = CONNECTOR.normalize(_raw(_job(location=None, secondaryLocations=None)))
    assert posting.locations == ()


def test_department_falls_back_to_team() -> None:
    assert CONNECTOR.normalize(_raw(_job(department=None))).department == "Platform"


@pytest.mark.parametrize(
    ("workplace", "is_remote", "expected"),
    [
        ("OnSite", False, RemotePolicy.ONSITE),
        ("Remote", True, RemotePolicy.REMOTE),
        ("Hybrid", True, RemotePolicy.HYBRID),
        ("onsite", None, RemotePolicy.ONSITE),
        ("REMOTE", None, RemotePolicy.REMOTE),
        (None, False, RemotePolicy.ONSITE),
        (None, True, RemotePolicy.UNKNOWN),
        (None, None, RemotePolicy.UNKNOWN),
        ("Flexible", False, RemotePolicy.ONSITE),
        ("Flexible", True, RemotePolicy.UNKNOWN),
    ],
)
def test_workplace_type(workplace: str | None, is_remote: bool | None, expected: RemotePolicy) -> None:
    posting = CONNECTOR.normalize(_raw(_job(workplaceType=workplace, isRemote=is_remote)))
    assert posting.remote_policy is expected


@pytest.mark.parametrize(
    ("employment", "expected"),
    [
        ("FullTime", {EmploymentType.FULL_TIME}),
        ("PartTime", {EmploymentType.PART_TIME}),
        ("Intern", {EmploymentType.INTERN}),
        ("Contract", {EmploymentType.CONTRACTOR}),
        ("Temporary", {EmploymentType.TEMPORARY}),
        ("FULLTIME", {EmploymentType.FULL_TIME}),
        ("parttime", {EmploymentType.PART_TIME}),
        ("Werkstudent", set()),
        (None, set()),
    ],
)
def test_employment_type_table(employment: str | None, expected: set[EmploymentType]) -> None:
    assert CONNECTOR.normalize(_raw(_job(employmentType=employment))).employment_types == expected


def test_description_plain_fallback() -> None:
    posting = CONNECTOR.normalize(_raw(_job(descriptionHtml=None)))
    assert posting.description_text == "We run the platform. Kubernetes, Go"


def test_description_missing_is_empty() -> None:
    posting = CONNECTOR.normalize(_raw(_job(descriptionHtml=None, descriptionPlain=None)))
    assert posting.description_text == ""


def test_compensation_is_not_mapped() -> None:
    compensation = {
        "compensationTierSummary": "€60K - €80K",
        "summaryComponents": [
            {"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "EUR", "minValue": 60000}
        ],
    }
    assert CONNECTOR.normalize(_raw(_job(compensation=compensation))).base_salary is None


def test_unparseable_published_at_is_none() -> None:
    with capture_logs() as logs:
        posting = CONNECTOR.normalize(_raw(_job(publishedAt="sometime last week")))
    assert posting.date_posted is None
    assert [log["field"] for log in logs if log["event"] == "date_unparseable"] == ["publishedAt"]


@pytest.mark.parametrize("missing", ["title", "jobUrl"])
def test_missing_required_field_raises(missing: str) -> None:
    with pytest.raises(NormalizationError, match=missing):
        CONNECTOR.normalize(_raw(_job(**{missing: None})))


def test_non_object_payload_raises() -> None:
    with pytest.raises(NormalizationError):
        CONNECTOR.normalize(_raw(["not", "an", "object"]))


def test_fetch_detail_is_not_needed(http: HttpClient) -> None:
    assert CONNECTOR.fetch_detail(TARGET, PostingRef(external_id=JOB_ID), http) is None


def _no_database() -> None:
    raise AssertionError("a refused ingest must not read settings or open the database")


def test_ingest_refuses_ashby_without_dev(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "Settings", _no_database)
    exit_code = cli.main(["ingest", "--source", "ashby", "--board", "acme"])
    assert exit_code == cli.EXIT_REFUSED
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1
    assert "refusing to ingest from ashby: terms_status=to_verify" in err
