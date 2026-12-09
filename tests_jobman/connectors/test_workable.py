"""Workable listing and normalize on recorded boards (tests_jobman/fixtures/workable, see README there)."""

from datetime import UTC, datetime
from typing import Any

import pytest
import respx

from jobman.connectors.base import CrawlTarget, RawPosting
from jobman.connectors.workable import WorkableConnector
from jobman.http.client import HttpClient
from jobman.model import JobPosting, RemotePolicy
from tests_jobman.conftest import load_fixture

CONNECTOR = WorkableConnector()
BOARDS = {"huggingface": "Hugging Face", "prosapient": "proSapient"}
LISTING = "https://www.workable.com/api/accounts"

HF_ML_PARIS = "81B46579FE"
HF_ML_NEW_YORK = "19A136F8E2"
HF_PYTHON_FRANCE = "DB4D7C0EC8"
HF_BOT_EMEA = "2F83B48969"
HF_BOT_US = "2EC9909936"
HF_WILD_CARD = "0BD8C06DB3"
PS_CSA_LONDON = "019A1441E6"
PS_CSA_LISBON = "51ECCE7D5E"
PS_DUTCH = "940864A6AD"
PS_TORONTO = "456DD3DA39"
PS_COMMERCIAL = "3BCC510385"
PS_SEARCH_LEAD = "4D7938CC55"


def _jobs(board: str) -> list[dict[str, Any]]:
    body = load_fixture("workable", board)
    assert isinstance(body, dict)
    jobs = body["jobs"]
    assert isinstance(jobs, list)
    return jobs  # type: ignore[return-value]


def _job(board: str, shortcode: str) -> dict[str, Any]:
    return next(j for j in _jobs(board) if j["shortcode"] == shortcode)


def _normalize_payload(board: str, shortcode: str, payload: dict[str, Any]) -> JobPosting:
    raw = RawPosting(
        source="workable",
        namespace=board,
        external_id=shortcode,
        payload=payload,
        fetched_at=datetime(2026, 12, 8, tzinfo=UTC),
        org_name_hint=BOARDS[board],
    )
    return CONNECTOR.normalize(raw)


def _normalize(board: str, shortcode: str) -> JobPosting:
    return _normalize_payload(board, shortcode, _job(board, shortcode))


def _locations(posting: JobPosting) -> list[str]:
    return [loc.raw for loc in posting.locations]


def _longest_description(board: str) -> str:
    return str(max(_jobs(board), key=lambda j: len(j["description"]))["shortcode"])


@pytest.mark.parametrize("board", BOARDS)
def test_board_listing_from_recording(board: str, http: HttpClient) -> None:
    with respx.mock:
        route = respx.get(f"{LISTING}/{board}", params={"details": "true"}).respond(
            json=load_fixture("workable", board)
        )
        result = CONNECTOR.list_postings(
            CrawlTarget(source="workable", key=board, company_name=BOARDS[board]), http
        )
    assert route.call_count == 1
    assert (http.requests, http.errors) == (1, 0)
    assert result.complete is True
    assert result.params_update == {}
    assert [i.external_id for i in result.items] == [j["shortcode"] for j in _jobs(board)]
    assert [i.payload for i in result.items] == _jobs(board)
    assert {(i.namespace, i.org_name_hint) for i in result.items} == {(board, BOARDS[board])}


@pytest.mark.parametrize(("board", "shortcode"), [(b, j["shortcode"]) for b in BOARDS for j in _jobs(b)])
def test_every_recorded_posting_normalizes(board: str, shortcode: str) -> None:
    job = _job(board, shortcode)
    posting = _normalize(board, shortcode)
    assert (posting.source, posting.namespace, posting.external_id) == ("workable", board, shortcode)
    assert posting.hiring_organization.name == BOARDS[board]
    assert posting.title == job["title"]
    assert str(posting.url) == job["url"] == f"https://apply.workable.com/j/{shortcode}"
    assert str(posting.apply_url) == job["application_url"] == f"{posting.url}/apply"
    assert posting.description_text
    assert "<" not in posting.description_text
    # country and state hold names, not ISO codes: country stays unmapped until geocoding (M4).
    assert len(posting.locations) == 1
    assert posting.locations[0].country is None
    # workplace_type is absent in every recording, and telecommuting is deliberately unused.
    assert "workplace_type" not in job
    assert posting.remote_policy is RemotePolicy.UNKNOWN
    assert posting.employment_types == frozenset()
    published = datetime.strptime(job["published_on"], "%Y-%m-%d").replace(tzinfo=UTC)
    assert posting.date_posted == published
    assert posting.source_updated_at is None
    assert posting.base_salary is None


def test_huggingface_same_description_in_two_locations() -> None:
    paris = _normalize("huggingface", HF_ML_PARIS)
    new_york = _normalize("huggingface", HF_ML_NEW_YORK)
    assert paris.title == "Open-Source Machine Learning Engineer - EMEA Remote"
    assert new_york.title == "Open-Source Machine Learning Engineer - US Remote"
    assert (
        _job("huggingface", HF_ML_PARIS)["description"] == _job("huggingface", HF_ML_NEW_YORK)["description"]
    )
    assert paris.description_text == new_york.description_text
    assert _locations(paris) == ["Paris, Île-de-France, France"]
    assert _locations(new_york) == ["New York, New York, United States"]
    assert paris.external_id != new_york.external_id
    assert paris.url != new_york.url
    assert paris.date_posted == new_york.date_posted == datetime(2026, 5, 29, tzinfo=UTC)


def test_huggingface_hidden_location_with_country_only() -> None:
    for shortcode in (HF_PYTHON_FRANCE, HF_BOT_EMEA):
        job = _job("huggingface", shortcode)
        assert (job["city"], job["state"]) == ("", "")
        assert job["locations"][0]["hidden"] is True
        assert _locations(_normalize("huggingface", shortcode)) == ["France"]
    python = _normalize("huggingface", HF_PYTHON_FRANCE)
    assert python.title == "Senior Open-Source Python Engineer, ML Developer Tools - EMEA Remote"
    assert python.date_posted == datetime(2026, 9, 21, tzinfo=UTC)
    assert _longest_description("huggingface") == HF_PYTHON_FRANCE


def test_huggingface_hidden_location_still_carries_city() -> None:
    emea = _normalize("huggingface", HF_BOT_EMEA)
    us = _normalize("huggingface", HF_BOT_US)
    assert _job("huggingface", HF_BOT_US)["locations"][0]["hidden"] is True
    assert _locations(us) == ["New York, New York, United States"]
    # same description, titles differ only by the region suffix
    title = "Senior Software Engineer, Bot Detection (Client-Side & Signals)"
    assert (emea.title, us.title) == (f"{title} - EMEA Remote", f"{title} - US Remote")
    assert _job("huggingface", HF_BOT_EMEA)["description"] == _job("huggingface", HF_BOT_US)["description"]
    assert emea.description_text == us.description_text
    assert emea.date_posted == us.date_posted == datetime(2026, 11, 20, tzinfo=UTC)


def test_huggingface_wild_card_date_from_published_on() -> None:
    job = _job("huggingface", HF_WILD_CARD)
    posting = _normalize("huggingface", HF_WILD_CARD)
    assert posting.title == "Wild Card"
    assert (job["published_on"], job["created_at"]) == ("2024-10-17", "2022-10-19")
    assert posting.date_posted == datetime(2024, 10, 17, tzinfo=UTC)
    assert _locations(posting) == ["United States"]
    assert posting.description_text.startswith("If you don't see the perfect job position")


def test_prosapient_same_title_in_london_and_lisbon() -> None:
    london = _normalize("prosapient", PS_CSA_LONDON)
    lisbon = _normalize("prosapient", PS_CSA_LISBON)
    assert london.title == lisbon.title == "Client Services Associate (Entry Level - 2027 Start)"
    assert _locations(london) == ["London, England, United Kingdom"]
    assert _locations(lisbon) == ["Lisbon, Lisbon, Portugal"]
    assert london.external_id != lisbon.external_id
    assert london.url != lisbon.url
    assert london.date_posted == datetime(2026, 9, 11, tzinfo=UTC)
    assert lisbon.date_posted == datetime(2026, 10, 30, tzinfo=UTC)


def test_prosapient_dutch_speaking_posting() -> None:
    posting = _normalize("prosapient", PS_DUTCH)
    assert posting.title == "Client Services Associate - Dutch Speaking - (Entry Level 2027)"
    assert _locations(posting) == ["London, England, United Kingdom"]
    assert posting.date_posted == datetime(2026, 9, 29, tzinfo=UTC)


def test_prosapient_toronto_posting() -> None:
    posting = _normalize("prosapient", PS_TORONTO)
    assert posting.title == "Client Services Associate - March 2027"
    assert _locations(posting) == ["Toronto, Ontario, Canada"]
    assert posting.date_posted == datetime(2026, 11, 30, tzinfo=UTC)
    assert _job("prosapient", PS_TORONTO)["function"] == "Customer Service"
    assert _longest_description("prosapient") == PS_TORONTO


def test_prosapient_empty_employment_type() -> None:
    assert _job("prosapient", PS_COMMERCIAL)["employment_type"] == ""
    posting = _normalize("prosapient", PS_COMMERCIAL)
    assert posting.title == "Commercial Development Executive"
    assert posting.employment_types == frozenset()


def test_prosapient_telecommuting_true_is_still_unknown() -> None:
    # The public page of this posting shows the label "Remote" (checked 2026-12-08); mapping telecommuting is
    # deferred to a follow-up slice (ROADMAP, first Workable recording session).
    job = _job("prosapient", PS_SEARCH_LEAD)
    assert job["telecommuting"] is True
    assert "workplace_type" not in job
    posting = _normalize("prosapient", PS_SEARCH_LEAD)
    assert posting.title == "Search & AI Retrieval Lead"
    assert posting.remote_policy is RemotePolicy.UNKNOWN


@pytest.mark.parametrize(
    ("shortcode", "published", "created"),
    [(PS_CSA_LISBON, "2026-10-30", "2026-09-11"), (PS_SEARCH_LEAD, "2026-09-28", "2026-03-16")],
)
def test_created_at_is_never_a_fallback(shortcode: str, published: str, created: str) -> None:
    job = _job("prosapient", shortcode)
    assert (job["published_on"], job["created_at"]) == (published, created)
    posting = _normalize("prosapient", shortcode)
    assert posting.date_posted == datetime.strptime(published, "%Y-%m-%d").replace(tzinfo=UTC)
    assert posting.source_updated_at is None
    without_published = {key: value for key, value in job.items() if key != "published_on"}
    assert _normalize_payload("prosapient", shortcode, without_published).date_posted is None
