"""Ashby listing and normalize on recorded boards (tests_jobman/fixtures/ashby, see README there)."""

from datetime import UTC, datetime
from typing import Any

import pytest
import respx

from jobman.connectors.ashby import AshbyConnector
from jobman.connectors.base import CrawlTarget, RawPosting
from jobman.http.client import HttpClient
from jobman.model import EmploymentType, JobPosting, RemotePolicy
from tests_jobman.conftest import load_fixture

CONNECTOR = AshbyConnector()
BOARDS = {"n8n": "n8n", "linear": "Linear"}
LISTING = "https://api.ashbyhq.com/posting-api/job-board"

N8N_REMOTE_EUROPE = "92208273-951b-4388-935b-037624fe1725"
N8N_TALENT_POOL = "a259b31d-3df5-4bc0-9feb-865e85016fba"
N8N_US_EAST = "53da0231-00c9-4aae-80e3-16d3a93c3381"
N8N_HEAD_OF_DESIGN = "eee6e2dc-c565-4cef-adee-a054b59b1c28"
N8N_DESIGN_MANAGER = "10ad6075-8917-4812-af67-d83e25ac1031"
N8N_SDR_DACH = "dbc78a40-2efd-43ca-bb33-fb7cb0583cb8"
LINEAR_ENGINEER_EUROPE = "069c4628-88d7-4e4d-b393-c996fc7f3076"
LINEAR_ENGINEER_NORTH_AMERICA = "12f8f208-0b9c-4569-bb3d-41c8a197029e"
LINEAR_MARKETING_LONDON = "b3346acf-44be-4565-b1c0-10d482d3ad4e"
LINEAR_SUPPORT_APAC = "aa0673c5-9e06-42f8-a720-6c2e43930c5a"
LINEAR_DEAL_DESK = "1aa6f672-5917-49aa-b015-70ebff901923"
LINEAR_ACCOUNT_EXECUTIVE = "6dd5500a-4bd4-4f57-ba09-7b07acefecf4"


def _jobs(board: str) -> list[dict[str, Any]]:
    body = load_fixture("ashby", board)
    assert isinstance(body, dict)
    jobs = body["jobs"]
    assert isinstance(jobs, list)
    return jobs  # type: ignore[return-value]


def _job(board: str, external_id: str) -> dict[str, Any]:
    return next(j for j in _jobs(board) if j["id"] == external_id)


def _normalize(board: str, external_id: str) -> JobPosting:
    raw = RawPosting(
        source="ashby",
        namespace=board,
        external_id=external_id,
        payload=_job(board, external_id),
        fetched_at=datetime(2026, 12, 5, tzinfo=UTC),
        org_name_hint=BOARDS[board],
    )
    return CONNECTOR.normalize(raw)


def _locations(posting: JobPosting) -> list[str]:
    return [loc.raw for loc in posting.locations]


def _components(board: str, external_id: str) -> list[dict[str, Any]]:
    tiers = _job(board, external_id)["compensation"]["compensationTiers"]
    return [component for tier in tiers for component in tier["components"]]


@pytest.mark.parametrize("board", BOARDS)
def test_board_listing_from_recording(board: str, http: HttpClient) -> None:
    with respx.mock:
        route = respx.get(f"{LISTING}/{board}", params={"includeCompensation": "true"}).respond(
            json=load_fixture("ashby", board)
        )
        result = CONNECTOR.list_postings(
            CrawlTarget(source="ashby", key=board, company_name=BOARDS[board]), http
        )
    assert route.call_count == 1
    assert (http.requests, http.errors) == (1, 0)
    assert result.complete is True
    assert result.params_update == {}
    assert [i.external_id for i in result.items] == [j["id"] for j in _jobs(board)]
    assert [i.payload for i in result.items] == _jobs(board)
    assert {(i.namespace, i.org_name_hint) for i in result.items} == {(board, BOARDS[board])}


@pytest.mark.parametrize(("board", "external_id"), [(b, j["id"]) for b in BOARDS for j in _jobs(b)])
def test_every_recorded_posting_normalizes(board: str, external_id: str) -> None:
    job = _job(board, external_id)
    posting = _normalize(board, external_id)
    assert (posting.source, posting.namespace, posting.external_id) == ("ashby", board, external_id)
    assert posting.hiring_organization.name == BOARDS[board]
    assert posting.title == job["title"]
    assert str(posting.url) == job["jobUrl"]
    assert str(posting.apply_url) == job["applyUrl"]
    assert posting.description_text
    assert "<" not in posting.description_text
    assert posting.locations
    # addressCountry holds names and regions, not ISO codes: country stays unmapped until geocoding (M4).
    assert all(loc.country is None for loc in posting.locations)
    assert (
        posting.remote_policy
        is {"Remote": RemotePolicy.REMOTE, "Hybrid": RemotePolicy.HYBRID}[job["workplaceType"]]
    )
    assert posting.employment_types == {EmploymentType.FULL_TIME}
    assert posting.date_posted is not None
    assert posting.date_posted.utcoffset() == UTC.utcoffset(None)
    assert posting.source_updated_at is None
    assert posting.base_salary is None  # compensation mapping is a later slice


def test_n8n_remote_europe_posting_with_many_locations() -> None:
    posting = _normalize("n8n", N8N_REMOTE_EUROPE)
    assert posting.title == "Senior Solutions Engineer (Remote Europe)"
    assert posting.department == "Sales"
    locations = _locations(posting)
    # The primary location plus 32 secondary ones; the recording has no duplicates (that is covered inline).
    assert len(locations) == 33
    assert len(set(locations)) == 33
    assert locations[:4] == ["Germany", "Bosnia", "Romania", "Norway"]
    assert posting.remote_policy is RemotePolicy.REMOTE
    assert posting.date_posted == datetime(2026, 11, 26, 16, 16, 41, 328000, tzinfo=UTC)
    assert posting.description_text.startswith("The AI orchestration of your wildest imagination.")
    assert str(posting.url) == f"https://jobs.ashbyhq.com/n8n/{N8N_REMOTE_EUROPE}"
    assert str(posting.apply_url) == f"https://jobs.ashbyhq.com/n8n/{N8N_REMOTE_EUROPE}/application"


def test_n8n_talent_pool_pseudo_posting() -> None:
    posting = _normalize("n8n", N8N_TALENT_POOL)
    assert posting.title == "GTM (German-speaking) Talent Pool"
    assert posting.department == "Sales"
    assert _locations(posting) == ["Germany"]
    assert posting.remote_policy is RemotePolicy.REMOTE
    assert posting.date_posted == datetime(2025, 10, 9, 8, 50, 25, 191000, tzinfo=UTC)


def test_n8n_us_east_coast_posting() -> None:
    posting = _normalize("n8n", N8N_US_EAST)
    assert posting.title == "Senior Solutions Engineer | East Coast/Central - Remote"
    assert posting.department == "Sales"
    locations = _locations(posting)
    assert len(locations) == 11
    assert len(set(locations)) == 11
    assert locations[:2] == ["Boston, Massachusetts, United States", "Pennsylvania, United States"]
    assert posting.remote_policy is RemotePolicy.REMOTE
    assert posting.date_posted == datetime(2026, 12, 1, 18, 32, 50, 694000, tzinfo=UTC)


def test_n8n_head_of_product_design_posting() -> None:
    posting = _normalize("n8n", N8N_HEAD_OF_DESIGN)
    assert posting.title == "Head of Product Design"
    assert posting.department == "Product"
    locations = _locations(posting)
    assert len(locations) == 18
    assert locations[:2] == ["Germany", "Romania"]
    assert posting.date_posted == datetime(2026, 11, 19, 19, 57, 37, 797000, tzinfo=UTC)


def test_n8n_plain_single_location_posting() -> None:
    posting = _normalize("n8n", N8N_DESIGN_MANAGER)
    assert posting.title == "Product Design Manager"
    assert posting.department == "Product"
    assert _locations(posting) == ["Germany"]
    assert posting.remote_policy is RemotePolicy.REMOTE
    assert posting.date_posted == datetime(2026, 11, 19, 19, 57, 25, 824000, tzinfo=UTC)


def test_n8n_hybrid_berlin_posting() -> None:
    posting = _normalize("n8n", N8N_SDR_DACH)
    assert posting.title == "Sales Development Representative DACH"
    assert posting.department == "Sales"
    assert _locations(posting) == ["Berlin, Germany"]
    assert posting.remote_policy is RemotePolicy.HYBRID
    assert posting.date_posted == datetime(2026, 9, 23, 13, 17, 56, 917000, tzinfo=UTC)


def test_linear_same_title_in_two_locations_is_two_postings() -> None:
    europe = _normalize("linear", LINEAR_ENGINEER_EUROPE)
    america = _normalize("linear", LINEAR_ENGINEER_NORTH_AMERICA)
    assert europe.title == america.title == "Senior / Staff Product Engineer"
    assert europe.department == america.department == "Product"
    assert _locations(europe) == ["Europe"]
    assert _locations(america) == ["North America"]
    assert europe.external_id != america.external_id
    assert europe.url != america.url
    assert europe.date_posted == datetime(2022, 1, 22, 8, 49, 37, 626000, tzinfo=UTC)
    assert america.date_posted == datetime(2026, 3, 4, 2, 8, 44, 483000, tzinfo=UTC)
    assert europe.description_text.startswith("At Linear, we're building the product development system for")


def test_linear_london_posting_with_compensation() -> None:
    posting = _normalize("linear", LINEAR_MARKETING_LONDON)
    assert posting.title == "Product Marketing Manager"
    assert posting.department == "Product"
    assert _locations(posting) == ["London"]
    assert posting.remote_policy is RemotePolicy.REMOTE
    assert posting.date_posted == datetime(2026, 7, 1, 19, 2, 18, 122000, tzinfo=UTC)


def test_linear_apac_posting_with_one_secondary_location() -> None:
    posting = _normalize("linear", LINEAR_SUPPORT_APAC)
    assert posting.title == "Product Support Specialist, APAC"
    assert posting.department == "GTM"
    assert _locations(posting) == ["Australia", "Singapore"]
    assert posting.date_posted == datetime(2026, 10, 21, 23, 23, 40, 829000, tzinfo=UTC)


def test_linear_deal_desk_posting() -> None:
    posting = _normalize("linear", LINEAR_DEAL_DESK)
    assert posting.title == "Deal Desk"
    assert posting.department == "Operations"
    assert _locations(posting) == ["North America"]
    assert posting.date_posted == datetime(2026, 8, 10, 22, 8, 32, 546000, tzinfo=UTC)


def test_linear_hybrid_singapore_posting() -> None:
    posting = _normalize("linear", LINEAR_ACCOUNT_EXECUTIVE)
    assert posting.title == "Account Executive, Enterprise"
    assert posting.department == "GTM"
    assert _locations(posting) == ["Singapore"]
    assert posting.remote_policy is RemotePolicy.HYBRID
    assert posting.date_posted == datetime(2026, 10, 6, 0, 55, 56, 942000, tzinfo=UTC)


def test_compensation_is_recorded_but_not_mapped() -> None:
    # Salary mapping is deferred (ROADMAP, M2d); these postings show what the later slice has to handle.
    us_east = _components("n8n", N8N_US_EAST)
    assert {c["compensationType"] for c in us_east} == {"Salary", "Commission", "EquityCashValue"}
    ote = next(c for c in us_east if c["compensationType"] == "Salary")
    assert (ote["currencyCode"], ote["minValue"], ote["maxValue"]) == ("USD", 275000, 295000)
    assert "Total OTE" in ote["summary"]
    assert len(_job("n8n", N8N_HEAD_OF_DESIGN)["compensation"]["compensationTiers"]) == 5
    deal_desk = _job("linear", LINEAR_DEAL_DESK)
    assert deal_desk["shouldDisplayCompensationOnJobPostings"] is True
    assert deal_desk["compensation"]["compensationTiers"] == []
    for board, external_id in [
        ("n8n", N8N_US_EAST),
        ("n8n", N8N_HEAD_OF_DESIGN),
        ("linear", LINEAR_MARKETING_LONDON),
        ("linear", LINEAR_DEAL_DESK),
    ]:
        assert _normalize(board, external_id).base_salary is None
