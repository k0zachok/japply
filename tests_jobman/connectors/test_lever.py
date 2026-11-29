"""Lever normalize on recorded boards (tests_jobman/fixtures/lever, see README there)."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
import respx

from jobman.connectors.base import CrawlTarget, RawPosting
from jobman.connectors.lever import LeverConnector
from jobman.http.client import HttpClient
from jobman.model import EmploymentType, JobPosting, RemotePolicy, SalaryPeriod, ValueOrigin
from tests_jobman.conftest import load_fixture

CONNECTOR = LeverConnector()
BOARDS = {"spotify": "Spotify", "unzer": "Unzer"}


def _postings(board: str) -> list[dict[str, Any]]:
    body = load_fixture("lever", board)
    assert isinstance(body, list)
    return body  # type: ignore[return-value]


def _normalize(board: str, external_id: str) -> JobPosting:
    item = next(p for p in _postings(board) if p["id"] == external_id)
    raw = RawPosting(
        source="lever",
        namespace=board,
        external_id=external_id,
        payload=item,
        fetched_at=datetime(2026, 11, 29, tzinfo=UTC),
        org_name_hint=BOARDS[board],
    )
    return CONNECTOR.normalize(raw)


def test_us_board_from_recording(http: HttpClient) -> None:
    with respx.mock:
        us = respx.get("https://api.lever.co/v0/postings/spotify").respond(
            json=load_fixture("lever", "spotify")
        )
        eu = respx.get("https://api.eu.lever.co/v0/postings/spotify")
        result = CONNECTOR.list_postings(CrawlTarget(source="lever", key="spotify"), http)
    assert (us.call_count, eu.call_count) == (1, 0)
    assert result.complete is True
    assert [i.external_id for i in result.items] == [p["id"] for p in _postings("spotify")]


def test_eu_board_falls_back_from_us_404(http: HttpClient) -> None:
    with respx.mock:
        us = respx.get("https://api.lever.co/v0/postings/unzer").respond(
            404, json={"ok": False, "error": "Document not found"}
        )
        eu = respx.get("https://api.eu.lever.co/v0/postings/unzer", params={"mode": "json"}).respond(
            json=load_fixture("lever", "unzer")
        )
        result = CONNECTOR.list_postings(CrawlTarget(source="lever", key="unzer", company_name="Unzer"), http)
    assert (us.call_count, eu.call_count) == (1, 1)
    assert (http.requests, http.errors) == (2, 0)  # the expected US 404 is not an error
    assert result.params_update == {"lever_region": "eu"}
    assert result.complete is True
    assert len(result.items) == len(_postings("unzer"))
    assert {i.org_name_hint for i in result.items} == {"Unzer"}


@pytest.mark.parametrize(("board", "external_id"), [(b, p["id"]) for b in BOARDS for p in _postings(b)])
def test_every_recorded_posting_normalizes(board: str, external_id: str) -> None:
    posting = _normalize(board, external_id)
    assert (posting.source, posting.namespace, posting.external_id) == ("lever", board, external_id)
    assert posting.hiring_organization.name == BOARDS[board]
    assert posting.title
    assert posting.description_text
    assert "<" not in posting.description_text
    assert posting.locations
    assert posting.remote_policy is not RemotePolicy.UNKNOWN
    assert posting.date_posted is not None
    assert posting.source_updated_at is None  # the v0 postings API has no edit date
    host = "jobs.lever.co" if board == "spotify" else "jobs.eu.lever.co"
    assert str(posting.url) == f"https://{host}/{board}/{external_id}"
    assert str(posting.apply_url) == f"https://{host}/{board}/{external_id}/apply"


def test_spotify_salary_posting() -> None:
    posting = _normalize("spotify", "b24fe5e5-dcb2-4238-a883-5fdb6bd404db")
    assert posting.title == "Accounting Analyst, Content Accounting"
    assert posting.department == "Finance"
    assert [(loc.raw, loc.country) for loc in posting.locations] == [("New York, NY", "US")]
    assert posting.remote_policy is RemotePolicy.HYBRID
    assert posting.employment_types == frozenset()  # no commitment given
    assert posting.date_posted == datetime(2026, 11, 13, 10, 27, 28, 197000, tzinfo=UTC)
    salary = posting.base_salary
    assert salary is not None
    assert (salary.currency, salary.min_amount, salary.max_amount) == ("USD", Decimal(75645), Decimal(94556))
    assert (salary.period, salary.origin) == (SalaryPeriod.YEAR, ValueOrigin.SOURCE)


def test_spotify_multi_location_remote_posting() -> None:
    posting = _normalize("spotify", "cf13d272-92ac-407d-89bf-7f20d20f7961")
    assert posting.title == "Account Executive - Enterprise, Spotify Technology"
    assert posting.department == "Operations and Business Support"
    # Several locations: the posting-level country is not attributed to any one of them.
    assert [(loc.raw, loc.country) for loc in posting.locations] == [
        ("New York, NY", None),
        ("San Francisco, CA", None),
    ]
    assert posting.remote_policy is RemotePolicy.REMOTE
    assert posting.employment_types == frozenset()  # "Permanent" is not in the exact-match table
    assert posting.date_posted == datetime(2026, 10, 23, 14, 56, 33, 133000, tzinfo=UTC)
    assert posting.base_salary is None


def test_spotify_multi_location_hybrid_posting() -> None:
    posting = _normalize("spotify", "71eb64a0-ce99-4166-8462-bad3901a967c")
    assert posting.title == "Backend Engineer - Platform Security"
    assert [loc.raw for loc in posting.locations] == ["London", "Stockholm"]
    assert posting.remote_policy is RemotePolicy.HYBRID


def test_spotify_short_term_onsite_posting() -> None:
    posting = _normalize("spotify", "bb2c10a2-2bf8-4b21-901e-48b0e2e09cc8")
    assert posting.title == "Client Partner ANZ"
    assert posting.department == "Advertising"
    assert [(loc.raw, loc.country) for loc in posting.locations] == [("Sydney", "AU")]
    assert posting.remote_policy is RemotePolicy.ONSITE
    assert posting.employment_types == frozenset()  # "Short Term" is not in the exact-match table
    assert posting.date_posted == datetime(2026, 10, 15, 7, 24, 26, 202000, tzinfo=UTC)


def test_spotify_plain_single_location_posting() -> None:
    posting = _normalize("spotify", "93b9a474-0e4e-4214-9c9a-974496478068")
    assert posting.title == "Artist & Label Partnerships Manager - GSA (15-month fixed-term)"
    assert posting.department == "Content"
    assert [(loc.raw, loc.country) for loc in posting.locations] == [("Berlin", "DE")]
    assert posting.remote_policy is RemotePolicy.ONSITE


def test_unzer_part_time_vienna_posting() -> None:
    posting = _normalize("unzer", "3b79bee1-4a71-4808-a56c-85b655469f77")
    assert posting.title == "Fraud Analyst (m/f/d) \u2013 Part-Time (20h/week)"
    assert posting.hiring_organization.name == "Unzer"
    assert posting.department == "Risk Control"  # Lever team; the board sets no department
    assert [(loc.raw, loc.country) for loc in posting.locations] == [("Vienna", "AT")]
    assert posting.remote_policy is RemotePolicy.HYBRID
    assert posting.employment_types == {EmploymentType.PART_TIME}
    assert posting.date_posted == datetime(2026, 9, 4, 12, 41, 52, 852000, tzinfo=UTC)
    assert str(posting.url) == "https://jobs.eu.lever.co/unzer/3b79bee1-4a71-4808-a56c-85b655469f77"


def test_unzer_full_time_berlin_posting() -> None:
    posting = _normalize("unzer", "84474e6f-2960-4a58-98c5-da5b64dd9a97")
    assert posting.title == "(Senior) Data Engineer - Data Platform (m/f/d)"
    assert posting.department == "Engineering"
    assert [(loc.raw, loc.country) for loc in posting.locations] == [("Berlin", "DE")]
    assert posting.employment_types == {EmploymentType.FULL_TIME}
    assert posting.date_posted == datetime(2026, 11, 24, 20, 18, 2, 301000, tzinfo=UTC)
    assert posting.description_text.startswith("ABOUT US\n\nUnzer is a leading European fintech company")


def test_unzer_onsite_part_time_denmark_posting() -> None:
    posting = _normalize("unzer", "38efcb1e-09f3-4db4-95f4-ba0467488ea4")
    assert posting.title == "Workplace Experience Manager (m/f/d) (part-time)"
    assert [(loc.raw, loc.country) for loc in posting.locations] == [("Aarhus", "DK")]
    assert posting.remote_policy is RemotePolicy.ONSITE
    assert posting.employment_types == {EmploymentType.PART_TIME}


def test_unzer_german_description_and_non_place_location() -> None:
    german = _normalize("unzer", "59cf609b-9997-43ab-8bef-1b621f7d42ab")
    assert german.title == "Junior Sales Manager (m/w/d)"
    assert german.description_text.startswith("Über uns\n\nUnzer ist ein führendes FinTech-Unternehmen")
    vague = _normalize("unzer", "ac31ca0f-6e7a-4407-95da-919d5cb936ea")
    assert [(loc.raw, loc.country) for loc in vague.locations] == [("Some Unzer Locations", "DE")]
