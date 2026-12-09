"""Source terms declared by connectors and the ingest compliance gate (ADR 0003); no database needed."""

from datetime import date

import pytest

from jobman import cli
from jobman.connectors.base import SourceTerms, TermsStatus
from jobman.connectors.greenhouse import GreenhouseConnector
from jobman.connectors.registry import REGISTRY


def _no_database() -> None:
    raise AssertionError("a refused ingest must not read settings or open the database")


def _verified(url: str) -> SourceTerms:
    return SourceTerms(status=TermsStatus.VERIFIED, url=url, checked_on=date(2026, 11, 29))


def test_every_connector_declares_terms() -> None:
    assert {source: connector.terms for source, connector in REGISTRY.items()} == {
        "greenhouse": _verified("https://docs.greenhouse.io/job-board.html"),
        "lever": _verified("https://github.com/lever/postings-api"),
        "ashby": SourceTerms(
            status=TermsStatus.TO_VERIFY,
            url="https://developers.ashbyhq.com/docs/public-job-posting-api",
            checked_on=date(2026, 12, 5),
        ),
        "workable": SourceTerms(
            status=TermsStatus.TO_VERIFY,
            url="https://workable.readme.io/reference/jobs-1",
            checked_on=date(2026, 12, 6),
        ),
    }


def test_terms_status_values_match_adr_0003() -> None:
    assert [s.value for s in TermsStatus] == ["verified", "to_verify", "blocked"]


@pytest.mark.parametrize("source", ["greenhouse", "lever"])
def test_ingest_refuses_to_verify_terms_without_dev(
    source: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "Settings", _no_database)
    monkeypatch.setattr(
        type(REGISTRY[source]),
        "terms",
        SourceTerms(status=TermsStatus.TO_VERIFY, url=None, checked_on=None),
    )
    exit_code = cli.main(["ingest", "--source", source, "--board", "acme"])
    assert exit_code == cli.EXIT_REFUSED
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1
    assert f"refusing to ingest from {source}: terms_status=to_verify" in err


@pytest.mark.parametrize("dev", [[], ["--dev"]])
def test_ingest_refuses_blocked_terms_even_with_dev(
    dev: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "Settings", _no_database)
    monkeypatch.setattr(
        GreenhouseConnector,
        "terms",
        SourceTerms(status=TermsStatus.BLOCKED, url="https://example.invalid/terms", checked_on=None),
    )
    exit_code = cli.main(["ingest", "--source", "greenhouse", "--board", "acme", *dev])
    assert exit_code == cli.EXIT_REFUSED
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1
    assert "refusing to ingest from greenhouse: terms_status=blocked" in err
