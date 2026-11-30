"""Lever behaviour on small inline payloads (recorded boards: test_lever.py)."""

from datetime import UTC, datetime
from decimal import Decimal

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
from jobman.connectors.lever import LeverConnector
from jobman.http.client import HttpClient, HttpStatusError
from jobman.model import EmploymentType, RemotePolicy, SalaryPeriod, ValueOrigin
from tests_jobman.conftest import FakeSleep

US = "https://api.lever.co/v0/postings/acme"
EU = "https://api.eu.lever.co/v0/postings/acme"
CONNECTOR = LeverConnector()
TARGET = CrawlTarget(source="lever", key="acme", company_name="Acme")


def _posting(**overrides: object) -> dict[str, object]:
    posting: dict[str, object] = {
        "id": "8f1c2b3a-0000-4000-8000-000000000001",
        "text": "Data Engineer",
        "categories": {
            "commitment": "Full-time",
            "department": "Data",
            "team": "Platform",
            "location": "Berlin",
            "allLocations": ["Berlin"],
        },
        "country": "DE",
        "workplaceType": "hybrid",
        "createdAt": 1767225600000,
        "description": "<div>We build pipelines.</div>",
        "lists": [{"text": "What you do", "content": "<li>Design</li><li>Ship</li>"}],
        "additional": "<div>Equal opportunity employer.</div>",
        "hostedUrl": "https://jobs.lever.co/acme/8f1c2b3a-0000-4000-8000-000000000001",
        "applyUrl": "https://jobs.lever.co/acme/8f1c2b3a-0000-4000-8000-000000000001/apply?lever-source=x",
    }
    posting.update(overrides)
    return posting


def _raw(payload: object) -> RawPosting:
    return RawPosting.model_validate(
        {
            "source": "lever",
            "namespace": "acme",
            "external_id": "8f1c2b3a-0000-4000-8000-000000000001",
            "payload": payload,
            "fetched_at": datetime(2026, 2, 2, tzinfo=UTC),
            "org_name_hint": "Acme",
        }
    )


def test_capabilities() -> None:
    assert CONNECTOR.source == "lever"
    assert CONNECTOR.snapshot is Snapshot.FULL
    assert CONNECTOR.id_scope is IdScope.BOARD
    assert CONNECTOR.host_group == "lever.co"


def test_us_board_uses_one_request(http: HttpClient) -> None:
    with respx.mock:
        us = respx.get(US, params={"mode": "json"}).respond(json=[_posting()])
        eu = respx.get(EU).respond(json=[])
        result = CONNECTOR.list_postings(TARGET, http)
    assert (us.call_count, eu.call_count) == (1, 0)
    assert result.complete is True
    assert [i.external_id for i in result.items] == ["8f1c2b3a-0000-4000-8000-000000000001"]
    assert result.items[0].org_name_hint == "Acme"
    assert result.params_update == {"lever_region": "us"}


def test_listing_item_without_id_makes_listing_incomplete(http: HttpClient) -> None:
    with respx.mock:
        respx.get(US).respond(json=[_posting(), {"text": "no id"}])
        result = CONNECTOR.list_postings(TARGET, http)
    assert result.complete is False
    assert len(result.items) == 1


def test_us_404_falls_back_to_eu(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        us = respx.get(US).respond(404, json={"ok": False, "error": "Document not found"})
        eu = respx.get(EU, params={"mode": "json"}).respond(json=[_posting()])
        result = CONNECTOR.list_postings(TARGET, http)
    assert (us.call_count, eu.call_count) == (1, 1)
    assert (http.requests, http.errors) == (2, 0)
    assert fake_sleep.delays == []
    assert len(result.items) == 1
    assert result.params_update == {"lever_region": "eu"}


def _with_region(region: str) -> CrawlTarget:
    return TARGET.model_copy(update={"params": {"lever_region": region}})


def test_lever_stored_region_is_tried_first(http: HttpClient) -> None:
    with respx.mock:
        us = respx.get(US).respond(json=[])
        eu = respx.get(EU, params={"mode": "json"}).respond(json=[_posting()])
        result = CONNECTOR.list_postings(_with_region("eu"), http)
    assert (us.call_count, eu.call_count) == (0, 1)
    assert (http.requests, http.errors) == (1, 0)
    assert result.params_update == {"lever_region": "eu"}


def test_lever_stale_region_falls_back_once_and_updates(http: HttpClient) -> None:
    with respx.mock:
        eu = respx.get(EU).respond(404)
        us = respx.get(US).respond(json=[_posting()])
        result = CONNECTOR.list_postings(_with_region("eu"), http)
    assert (eu.call_count, us.call_count) == (1, 1)
    assert (http.requests, http.errors) == (2, 0)
    assert result.params_update == {"lever_region": "us"}


def test_lever_without_stored_region_resolves_it(http: HttpClient) -> None:
    with respx.mock:
        respx.get(US).respond(404)
        respx.get(EU).respond(json=[])
        result = CONNECTOR.list_postings(TARGET, http)
    assert TARGET.params == {}
    assert result.params_update == {"lever_region": "eu"}


def test_lever_unknown_stored_region_is_ignored(http: HttpClient) -> None:
    with respx.mock:
        us = respx.get(US).respond(json=[])
        eu = respx.get(EU).respond(json=[])
        result = CONNECTOR.list_postings(_with_region("apac"), http)
    assert (us.call_count, eu.call_count) == (1, 0)
    assert result.params_update == {"lever_region": "us"}


def test_lever_404_on_both_hosts_with_stored_region_is_not_found(http: HttpClient) -> None:
    with respx.mock:
        eu = respx.get(EU).respond(404)
        us = respx.get(US).respond(404)
        with pytest.raises(BoardNotFoundError):
            CONNECTOR.list_postings(_with_region("eu"), http)
    assert (eu.call_count, us.call_count) == (1, 1)
    assert (http.requests, http.errors) == (2, 0)


def test_404_on_both_hosts_is_not_found(http: HttpClient) -> None:
    with respx.mock:
        respx.get(US).respond(404)
        respx.get(EU).respond(404)
        with pytest.raises(BoardNotFoundError):
            CONNECTOR.list_postings(TARGET, http)
    assert http.requests == 2


def test_other_errors_do_not_fall_back(http: HttpClient) -> None:
    with respx.mock:
        respx.get(US).respond(403)
        eu = respx.get(EU).respond(json=[])
        with pytest.raises(HttpStatusError):
            CONNECTOR.list_postings(TARGET, http)
    assert eu.call_count == 0


def test_unexpected_listing_shape(http: HttpClient) -> None:
    with respx.mock:
        respx.get(US).respond(json={"postings": []})
        with pytest.raises(UnexpectedPayloadError):
            CONNECTOR.list_postings(TARGET, http)


def test_normalize_maps_fields() -> None:
    posting = CONNECTOR.normalize(_raw(_posting()))
    assert posting.title == "Data Engineer"
    assert posting.hiring_organization.name == "Acme"
    assert posting.department == "Data"
    assert posting.employment_types == {EmploymentType.FULL_TIME}
    assert posting.remote_policy is RemotePolicy.HYBRID
    assert [(loc.raw, loc.country) for loc in posting.locations] == [("Berlin", "DE")]
    assert posting.date_posted == datetime(2026, 1, 1, tzinfo=UTC)
    assert posting.source_updated_at is None
    assert str(posting.url) == "https://jobs.lever.co/acme/8f1c2b3a-0000-4000-8000-000000000001"
    assert str(posting.apply_url) == "https://jobs.lever.co/acme/8f1c2b3a-0000-4000-8000-000000000001/apply"
    assert posting.description_text == (
        "We build pipelines.\n\nWhat you do\n• Design\n\n• Ship\n\nEqual opportunity employer."
    )


def test_multiple_locations_have_no_single_country() -> None:
    categories = {"location": "Berlin", "allLocations": ["Berlin", "Vienna", "Berlin"]}
    posting = CONNECTOR.normalize(_raw(_posting(categories=categories)))
    assert [(loc.raw, loc.country) for loc in posting.locations] == [("Berlin", None), ("Vienna", None)]


def test_location_without_all_locations() -> None:
    posting = CONNECTOR.normalize(_raw(_posting(categories={"location": "Remote"}, country=None)))
    assert [(loc.raw, loc.country) for loc in posting.locations] == [("Remote", None)]


def test_invalid_country_is_dropped() -> None:
    posting = CONNECTOR.normalize(_raw(_posting(country="XX")))
    assert posting.locations[0].country is None


def test_department_falls_back_to_team() -> None:
    posting = CONNECTOR.normalize(_raw(_posting(categories={"team": "Platform"})))
    assert posting.department == "Platform"


@pytest.mark.parametrize(
    ("workplace", "expected"),
    [
        ("onsite", RemotePolicy.ONSITE),
        ("remote", RemotePolicy.REMOTE),
        ("hybrid", RemotePolicy.HYBRID),
        ("unspecified", RemotePolicy.UNKNOWN),
        ("something-new", RemotePolicy.UNKNOWN),
        (None, RemotePolicy.UNKNOWN),
    ],
)
def test_workplace_type(workplace: str | None, expected: RemotePolicy) -> None:
    assert CONNECTOR.normalize(_raw(_posting(workplaceType=workplace))).remote_policy is expected


@pytest.mark.parametrize(
    ("commitment", "expected"),
    [
        ("Full-time", {EmploymentType.FULL_TIME}),
        ("FULL TIME", {EmploymentType.FULL_TIME}),
        ("Part-time", {EmploymentType.PART_TIME}),
        ("Internship", {EmploymentType.INTERN}),
        ("Contract", {EmploymentType.CONTRACTOR}),
        ("Temporary", {EmploymentType.TEMPORARY}),
        ("Werkstudent", set()),
        (None, set()),
    ],
)
def test_commitment_table(commitment: str | None, expected: set[EmploymentType]) -> None:
    categories = {"commitment": commitment, "location": "Berlin"}
    assert CONNECTOR.normalize(_raw(_posting(categories=categories))).employment_types == expected


@pytest.mark.parametrize(
    ("interval", "period"),
    [
        ("per-year-salary", SalaryPeriod.YEAR),
        ("per-month-salary", SalaryPeriod.MONTH),
        ("per-week-salary", SalaryPeriod.WEEK),
        ("per-day-wage", SalaryPeriod.DAY),
        ("per-hour-wage", SalaryPeriod.HOUR),
    ],
)
def test_salary_intervals(interval: str, period: SalaryPeriod) -> None:
    salary_range = {"currency": "EUR", "interval": interval, "min": 50000, "max": 65000.5}
    salary = CONNECTOR.normalize(_raw(_posting(salaryRange=salary_range))).base_salary
    assert salary is not None
    assert (salary.currency, salary.period, salary.origin) == ("EUR", period, ValueOrigin.SOURCE)
    assert (salary.min_amount, salary.max_amount) == (Decimal(50000), Decimal("65000.5"))


@pytest.mark.parametrize(
    "salary_range",
    [
        {"currency": "EUR", "interval": "one-time", "min": 1000, "max": 2000},
        {"currency": "€", "interval": "per-year-salary", "min": 1000, "max": 2000},
        {"interval": "per-year-salary", "min": 1000, "max": 2000},
        {"currency": "EUR", "interval": "per-year-salary"},
        {"currency": "EUR", "interval": "per-year-salary", "min": 3000, "max": 2000},
        "not an object",
    ],
)
def test_unmappable_salary_is_none(salary_range: object) -> None:
    assert CONNECTOR.normalize(_raw(_posting(salaryRange=salary_range))).base_salary is None


def test_description_plain_fallback() -> None:
    posting = CONNECTOR.normalize(
        _raw(_posting(description=None, descriptionPlain="Plain text", lists=None, additional=None))
    )
    assert posting.description_text == "Plain text"


@pytest.mark.parametrize("missing", ["text", "hostedUrl"])
def test_missing_required_field_raises(missing: str) -> None:
    with pytest.raises(NormalizationError, match=missing):
        CONNECTOR.normalize(_raw(_posting(**{missing: None})))


def test_fetch_detail_is_not_needed(http: HttpClient) -> None:
    assert CONNECTOR.fetch_detail(TARGET, PostingRef(external_id="x"), http) is None
