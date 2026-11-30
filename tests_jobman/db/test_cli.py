import json

import pytest
import respx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from jobman import cli
from jobman.connectors.base import SourceTerms, TermsStatus
from jobman.connectors.greenhouse import GreenhouseConnector
from jobman.storage.tables import PostingRow
from tests_jobman.conftest import load_fixture

pytestmark = pytest.mark.postgres

LISTING = "https://boards-api.greenhouse.io/v1/boards/bitmovin/jobs"


def test_ingest_command_runs_one_crawl_and_prints_counters(
    sessions: sessionmaker[Session],
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    body = load_fixture("greenhouse", "bitmovin")
    assert isinstance(body, dict)
    assert isinstance(body["jobs"], list)
    count = len(body["jobs"])
    with respx.mock:
        respx.get(LISTING).respond(json=body)
        exit_code = cli.main(["ingest", "--source", "greenhouse", "--board", "bitmovin", "--dev"])
    assert exit_code == cli.EXIT_OK
    last_line = capsys.readouterr().out.strip().splitlines()[-1]
    assert last_line == (
        f"greenhouse/bitmovin: outcome=ok complete=yes seen={count} new={count} changed=0 "
        f"unchanged=0 missing=0 closed=0 reopened=0 parse_errors=0 http_requests=1 http_errors=0"
    )
    with sessions() as session:
        assert session.execute(select(func.count()).select_from(PostingRow)).scalar_one() == count


def test_ingest_command_exit_code_for_missing_board(
    sessions: sessionmaker[Session],
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    with respx.mock:
        respx.get("https://boards-api.greenhouse.io/v1/boards/nope/jobs").respond(404)
        exit_code = cli.main(["ingest", "--source", "greenhouse", "--board", "nope", "--dev"])
    assert exit_code == cli.EXIT_NOT_FOUND
    assert "outcome=not_found" in capsys.readouterr().out


def test_ingest_allows_to_verify_terms_with_dev_and_warns_terms_unverified(
    sessions: sessionmaker[Session],
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(
        GreenhouseConnector,
        "terms",
        SourceTerms(status=TermsStatus.TO_VERIFY, url=None, checked_on=None),
    )
    with respx.mock:
        respx.get(LISTING).respond(json={"jobs": []})
        exit_code = cli.main(["ingest", "--source", "greenhouse", "--board", "bitmovin", "--dev"])
    assert exit_code == cli.EXIT_OK
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    warning = next(event for event in events if event["event"] == "terms_unverified")
    assert (warning["level"], warning["source"], warning["terms_status"]) == (
        "warning",
        "greenhouse",
        "to_verify",
    )


def test_ingest_of_a_verified_source_needs_no_dev_and_logs_no_terms_warning(
    sessions: sessionmaker[Session],
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    assert GreenhouseConnector.terms.status is TermsStatus.VERIFIED
    with respx.mock:
        route = respx.get(LISTING).respond(json={"jobs": []})
        exit_code = cli.main(["ingest", "--source", "greenhouse", "--board", "bitmovin"])
    assert exit_code == cli.EXIT_OK
    assert route.call_count == 1
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    names = {event["event"] for event in events}
    assert "crawl_finished" in names
    assert "terms_unverified" not in names
