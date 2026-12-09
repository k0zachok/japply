"""Workable behaviour on small inline payloads.

The bodies below are minimal synthetic dicts written from the official jobs endpoint docs
(https://workable.readme.io/reference/jobs-1), not recorded fixtures. Fixture-based tests follow after the
first confirmed recording session.
"""

from datetime import UTC, date, datetime

import pytest
import respx
from structlog.testing import capture_logs

from jobman import cli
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
from jobman.connectors.workable import WorkableConnector
from jobman.http.client import HttpClient
from jobman.model import RemotePolicy
from tests_jobman.conftest import FakeSleep

LISTING = "https://www.workable.com/api/accounts/acme"
CONNECTOR = WorkableConnector()
TARGET = CrawlTarget(source="workable", key="acme", company_name="Acme")
SHORTCODE = "A1B2C3D4E5"


def _job(**overrides: object) -> dict[str, object]:
    job: dict[str, object] = {
        "title": "Platform Engineer (m/w/d)",
        "shortcode": SHORTCODE,
        "country": "Austria",
        "state": "Vienna",
        "city": "Vienna",
        "employment_type": "Full-time",
        "telecommuting": True,
        "workplace_type": "hybrid",
        "published_on": "2026-11-20T09:30:00+01:00",
        "created_at": "2026-11-01",
        "url": f"https://apply.workable.com/acme/j/{SHORTCODE}/?utm_source=x",
        "application_url": f"https://apply.workable.com/acme/j/{SHORTCODE}/apply/",
        "shortlink": f"https://apply.workable.com/j/{SHORTCODE}",
        "description": "<p>We run the platform.</p><ul><li>Kubernetes</li><li>Go</li></ul>",
    }
    job.update(overrides)
    return job


def _body(*jobs: object) -> dict[str, object]:
    return {"name": "Acme GmbH", "description": "<p>About Acme.</p>", "jobs": list(jobs)}


def _raw(payload: object) -> RawPosting:
    return RawPosting.model_validate(
        {
            "source": "workable",
            "namespace": "acme",
            "external_id": SHORTCODE,
            "payload": payload,
            "fetched_at": datetime(2026, 12, 6, tzinfo=UTC),
            "org_name_hint": "Acme",
        }
    )


def _without(key: str, **overrides: object) -> dict[str, object]:
    job = _job(**overrides)
    del job[key]
    return job


def test_capabilities() -> None:
    assert CONNECTOR.source == "workable"
    assert CONNECTOR.snapshot is Snapshot.FULL
    assert CONNECTOR.id_scope is IdScope.BOARD
    assert CONNECTOR.host_group == "workable.com"
    assert CONNECTOR.normalizer_version == 1
    assert CONNECTOR.terms == SourceTerms(
        status=TermsStatus.TO_VERIFY,
        url="https://workable.readme.io/reference/jobs-1",
        checked_on=date(2026, 12, 6),
    )


def test_listing_request(http: HttpClient) -> None:
    job = _job()
    with respx.mock:
        route = respx.get(LISTING, params={"details": "true"}).respond(json=_body(job))
        result = CONNECTOR.list_postings(TARGET, http)
    assert route.call_count == 1
    assert route.calls.last.request.url.params["details"] == "true"
    assert (http.requests, http.errors) == (1, 0)
    assert result.complete is True
    assert result.params_update == {}
    assert [item.external_id for item in result.items] == [SHORTCODE]
    item = result.items[0]
    assert (item.source, item.namespace, item.org_name_hint) == ("workable", "acme", "Acme")
    assert item.payload == job


def test_404_is_board_not_found(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        respx.get(LISTING).respond(404, json={"error": "not-found"})
        with pytest.raises(BoardNotFoundError, match="acme"):
            CONNECTOR.list_postings(TARGET, http)
    assert (http.requests, http.errors) == (1, 0)
    assert fake_sleep.delays == []


@pytest.mark.parametrize("body", [[], {"name": "Acme GmbH"}, {"jobs": {}}, "text"])
def test_unexpected_listing_shape(body: object, http: HttpClient) -> None:
    with respx.mock:
        respx.get(LISTING).respond(json=body)
        with pytest.raises(UnexpectedPayloadError):
            CONNECTOR.list_postings(TARGET, http)


@pytest.mark.parametrize(
    "bad",
    [
        _without("shortcode", title="no shortcode"),
        _job(shortcode=""),
        _job(shortcode="   "),
        _job(shortcode=123),
        _job(shortcode=True),
        _job(shortcode=None),
        _without("shortcode", id="42", code="ENG-1"),
        "not an object",
    ],
    ids=["missing", "empty", "blank", "int", "bool", "null", "id_and_code_are_no_fallback", "non_object"],
)
def test_item_without_shortcode_makes_listing_incomplete(bad: object, http: HttpClient) -> None:
    with respx.mock, capture_logs() as logs:
        respx.get(LISTING).respond(json=_body(_job(), bad))
        result = CONNECTOR.list_postings(TARGET, http)
    assert result.complete is False
    assert [item.external_id for item in result.items] == [SHORTCODE]
    events = [log for log in logs if log["event"] == "listing_item_without_id"]
    assert [(e["source"], e["board"]) for e in events] == [("workable", "acme")]


def test_shortcode_is_stripped(http: HttpClient) -> None:
    with respx.mock:
        respx.get(LISTING).respond(json=_body(_job(shortcode=f"  {SHORTCODE} ")))
        result = CONNECTOR.list_postings(TARGET, http)
    assert result.complete is True
    assert [item.external_id for item in result.items] == [SHORTCODE]


def test_normalize_maps_fields() -> None:
    posting = CONNECTOR.normalize(_raw(_job()))
    assert (posting.source, posting.namespace, posting.external_id) == ("workable", "acme", SHORTCODE)
    assert posting.title == "Platform Engineer (m/w/d)"
    assert posting.hiring_organization.name == "Acme"
    assert posting.department is None
    assert str(posting.url) == f"https://apply.workable.com/acme/j/{SHORTCODE}/"
    assert str(posting.apply_url) == f"https://apply.workable.com/acme/j/{SHORTCODE}/apply/"
    assert posting.employment_types == frozenset()
    assert posting.remote_policy is RemotePolicy.HYBRID
    assert [(loc.raw, loc.country, loc.city) for loc in posting.locations] == [
        ("Vienna, Vienna, Austria", None, None)
    ]
    assert posting.date_posted == datetime(2026, 11, 20, 8, 30, tzinfo=UTC)
    assert posting.source_updated_at is None
    assert posting.base_salary is None
    assert posting.description_text == "We run the platform.\n\n• Kubernetes\n\n• Go"


def test_apply_url_is_optional() -> None:
    assert CONNECTOR.normalize(_raw(_job(application_url=None))).apply_url is None


@pytest.mark.parametrize(
    ("workplace", "telecommuting", "expected"),
    [
        ("on_site", False, RemotePolicy.ONSITE),
        ("hybrid", True, RemotePolicy.HYBRID),
        ("remote", True, RemotePolicy.REMOTE),
        ("ON_SITE", None, RemotePolicy.ONSITE),
        (" Remote ", None, RemotePolicy.REMOTE),
        (None, True, RemotePolicy.UNKNOWN),
        (None, False, RemotePolicy.UNKNOWN),
        (None, None, RemotePolicy.UNKNOWN),
        ("", False, RemotePolicy.UNKNOWN),
        ("flexible", True, RemotePolicy.UNKNOWN),
        ("onsite", False, RemotePolicy.UNKNOWN),
    ],
)
def test_workplace_type(workplace: str | None, telecommuting: bool | None, expected: RemotePolicy) -> None:
    job = _job(workplace_type=workplace, telecommuting=telecommuting)
    assert CONNECTOR.normalize(_raw(job)).remote_policy is expected


def test_missing_workplace_type_key_is_unknown() -> None:
    assert CONNECTOR.normalize(_raw(_without("workplace_type"))).remote_policy is RemotePolicy.UNKNOWN


@pytest.mark.parametrize("employment", ["Full-time", "Contract", "FULL_TIME", None])
def test_employment_type_is_not_mapped(employment: str | None) -> None:
    posting = CONNECTOR.normalize(_raw(_job(employment_type=employment)))
    assert posting.employment_types == frozenset()


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        ({"city": "Berlin", "state": None, "country": None}, ["Berlin"]),
        ({"city": None, "state": None, "country": "Germany"}, ["Germany"]),
        ({"city": "Berlin", "state": "", "country": "Germany"}, ["Berlin, Germany"]),
        ({"city": " Graz ", "state": 7, "country": ["AT"]}, ["Graz"]),
        ({"city": None, "state": " ", "country": None}, []),
    ],
)
def test_location_parts(parts: dict[str, object], expected: list[str]) -> None:
    posting = CONNECTOR.normalize(_raw(_job(**parts)))
    assert [loc.raw for loc in posting.locations] == expected
    assert all(loc.country is None for loc in posting.locations)


def test_date_only_published_on_is_utc_midnight() -> None:
    posting = CONNECTOR.normalize(_raw(_job(published_on="2026-11-20")))
    assert posting.date_posted == datetime(2026, 11, 20, tzinfo=UTC)


def test_created_at_is_not_a_fallback() -> None:
    posting = CONNECTOR.normalize(_raw(_job(published_on=None)))
    assert posting.date_posted is None
    assert posting.source_updated_at is None


def test_unparseable_published_on_is_none() -> None:
    with capture_logs() as logs:
        posting = CONNECTOR.normalize(_raw(_job(published_on="sometime last week")))
    assert posting.date_posted is None
    assert [log["field"] for log in logs if log["event"] == "date_unparseable"] == ["published_on"]


def test_description_missing_is_empty() -> None:
    assert CONNECTOR.normalize(_raw(_job(description=None))).description_text == ""


@pytest.mark.parametrize("missing", ["title", "url"])
def test_missing_required_field_raises(missing: str) -> None:
    with pytest.raises(NormalizationError, match=missing):
        CONNECTOR.normalize(_raw(_job(**{missing: None})))


def test_non_object_payload_raises() -> None:
    with pytest.raises(NormalizationError):
        CONNECTOR.normalize(_raw(["not", "an", "object"]))


def test_fetch_detail_is_not_needed(http: HttpClient) -> None:
    assert CONNECTOR.fetch_detail(TARGET, PostingRef(external_id=SHORTCODE), http) is None


def _no_database() -> None:
    raise AssertionError("a refused ingest must not read settings or open the database")


def test_ingest_refuses_workable_without_dev(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "Settings", _no_database)
    exit_code = cli.main(["ingest", "--source", "workable", "--board", "acme"])
    assert exit_code == cli.EXIT_REFUSED
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1
    assert "refusing to ingest from workable: terms_status=to_verify" in err
