"""Greenhouse normalize on recorded boards (tests_jobman/fixtures/greenhouse, see README there)."""

from datetime import UTC, datetime
from typing import Any

import pytest
import respx

from jobman.connectors.base import CrawlTarget, RawPosting
from jobman.connectors.greenhouse import GreenhouseConnector
from jobman.http.client import HttpClient
from jobman.model import JobPosting, RemotePolicy
from tests_jobman.conftest import load_fixture

CONNECTOR = GreenhouseConnector()
BOARDS = ("bitmovin", "storyblok")


def _jobs(board: str) -> list[dict[str, Any]]:
    body = load_fixture("greenhouse", board)
    assert isinstance(body, dict)
    jobs = body["jobs"]
    assert isinstance(jobs, list)
    return jobs  # type: ignore[return-value]


def _normalize(board: str, external_id: str) -> JobPosting:
    job = next(j for j in _jobs(board) if str(j["id"]) == external_id)
    raw = RawPosting(
        source="greenhouse",
        namespace=board,
        external_id=external_id,
        payload=job,
        fetched_at=datetime(2026, 11, 29, tzinfo=UTC),
        org_name_hint=board,
    )
    return CONNECTOR.normalize(raw)


@pytest.mark.parametrize("board", BOARDS)
def test_listing_of_recorded_board(http: HttpClient, board: str) -> None:
    with respx.mock:
        respx.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs").respond(
            json=load_fixture("greenhouse", board)
        )
        result = CONNECTOR.list_postings(CrawlTarget(source="greenhouse", key=board), http)
    assert result.complete is True
    assert [item.external_id for item in result.items] == [str(j["id"]) for j in _jobs(board)]
    assert {item.namespace for item in result.items} == {board}


@pytest.mark.parametrize(("board", "external_id"), [(b, str(j["id"])) for b in BOARDS for j in _jobs(b)])
def test_every_recorded_posting_normalizes(board: str, external_id: str) -> None:
    posting = _normalize(board, external_id)
    assert posting.source == "greenhouse"
    assert posting.namespace == board
    assert posting.external_id == external_id
    assert posting.title
    assert posting.description_text
    assert "<" not in posting.description_text
    assert "&lt;" not in posting.description_text
    assert posting.date_posted is not None
    assert posting.source_updated_at is not None
    assert posting.date_posted <= posting.source_updated_at
    assert posting.remote_policy is RemotePolicy.UNKNOWN
    assert posting.employment_types == frozenset()
    assert posting.apply_url is None


def test_bitmovin_multi_city_intern() -> None:
    posting = _normalize("bitmovin", "8916614002")
    assert posting.title == "AI Intern - Product, Business & Marketing - Summer 2027 (AI & Beyond Incubator)"
    assert posting.hiring_organization.name == "Bitmovin"
    assert posting.department == "Engineering"
    assert [(loc.raw, loc.country) for loc in posting.locations] == [("Vienna; Klagenfurt; Berlin", None)]
    assert posting.date_posted == datetime(2026, 10, 26, 12, 29, 14, tzinfo=UTC)  # first_published
    assert posting.source_updated_at == datetime(2026, 11, 10, 21, 6, 8, tzinfo=UTC)  # updated_at
    assert str(posting.url) == "https://bitmovin.com/careers/8916614002?gh_jid=8916614002"
    assert posting.description_text.startswith("🚀 AI & Beyond Incubator - Summer Internship (10 Weeks)\n\n")


def test_bitmovin_posting_never_edited() -> None:
    posting = _normalize("bitmovin", "8729522002")
    assert posting.title == "Customer Technical Account Manager \u2013 OTT Cloud Streaming"
    assert posting.department == "Solutions"
    assert [loc.raw for loc in posting.locations] == ["Middle East"]
    assert posting.date_posted == posting.source_updated_at == datetime(2026, 8, 27, 14, 46, 52, tzinfo=UTC)
    assert str(posting.url) == "https://bitmovin.com/careers/8729522002?gh_jid=8729522002"


def test_bitmovin_trailing_separator_location_is_kept_raw() -> None:
    posting = _normalize("bitmovin", "8653416002")
    assert posting.title == "Senior Software Engineer (US Deployment/Relocation from Europe)"
    assert posting.department == "Encoding"
    assert [loc.raw for loc in posting.locations] == ["United States;"]
    assert posting.date_posted == datetime(2026, 7, 28, 13, 33, 2, tzinfo=UTC)
    assert posting.source_updated_at == datetime(2026, 9, 11, 15, 56, 9, tzinfo=UTC)


def test_storyblok_posting_with_old_first_publication() -> None:
    posting = _normalize("storyblok", "4749653101")
    assert posting.title == "Senior QA Engineer - Europe"
    assert posting.hiring_organization.name == "Storyblok"
    assert posting.department == "Product"
    assert [loc.raw for loc in posting.locations] == ["Remote"]
    # Greenhouse moved updated_at by ten months; the posting is still dated by first publication.
    assert posting.date_posted == datetime(2026, 1, 8, 12, 58, 48, tzinfo=UTC)
    assert posting.source_updated_at == datetime(2026, 11, 23, 10, 37, 17, tzinfo=UTC)
    assert str(posting.url) == "https://www.storyblok.com/job?gh_jid=4749653101"


@pytest.mark.parametrize("external_id", [str(j["id"]) for j in _jobs("storyblok")])
def test_storyblok_redacted_mailto_is_visible_as_placeholder(external_id: str) -> None:
    posting = _normalize("storyblok", external_id)
    assert "please email redacted@example.invalid" in posting.description_text
    assert "talent.acquisition" not in posting.description_text
