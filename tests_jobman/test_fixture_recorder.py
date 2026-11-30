"""`jobman fixtures record` (ROADMAP M2c): capture, scrub, atomic write, refusals; respx, no network."""

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
import respx
from pydantic import JsonValue

from jobman import cli
from jobman.connectors.base import CrawlTarget, ListingResult, SourceTerms, TermsStatus
from jobman.connectors.greenhouse import GreenhouseConnector
from jobman.connectors.lever import LeverConnector
from jobman.fixtures.recorder import RecordingHttpClient
from jobman.fixtures.scrub import EMAIL_PLACEHOLDER, PHONE_PLACEHOLDER
from jobman.http.client import HttpClient, RetryPolicy
from jobman.http.ratelimit import RateLimiter
from tests_jobman.conftest import CONTACT_URL, FakeSleep, fake_limiter

GH_URL = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
LEVER_US = "https://api.lever.co/v0/postings/acme"
LEVER_EU = "https://api.eu.lever.co/v0/postings/acme"

GH_BODY: JsonValue = {
    "jobs": [
        {
            "id": 101,
            "title": "Entwickler:in (m/w/d)",
            "location": {"name": "Zürich"},
            "content": "&lt;p&gt;Hi",
        },
        {"id": 102, "title": "Data Engineer", "location": {"name": "Wien; Graz"}, "content": "x"},
    ],
    "meta": {"total": 2},
}
LEVER_BODY: JsonValue = [
    {"id": "3b79bee1-4a71-4808-a56c-85b655469f77", "text": "Fraud Analyst \u2013 Teilzeit", "country": "AT"},
]


@dataclass
class Recorder:
    fixtures_dir: Path
    fake_sleep: FakeSleep
    clients: list[dict[str, Any]] = field(default_factory=list)

    def run(self, *args: str) -> int:
        return cli.main(["fixtures", "record", *args, "--fixtures-dir", str(self.fixtures_dir)])

    def path(self, source: str) -> Path:
        return self.fixtures_dir / source / "acme.json"


@pytest.fixture
def rec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_sleep: FakeSleep) -> Recorder:
    """cwd = tmp_path (no .env), DATABASE_URL unset; the CLI's client keeps its retry and timeout but runs on
    the fake clock (no real sleeping) with deterministic jitter."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("JOBMAN_CONTACT_URL", CONTACT_URL)
    monkeypatch.setenv("JOBMAN_HTTP_TIMEOUT_S", "12.5")
    monkeypatch.chdir(tmp_path)
    fixtures_dir = tmp_path / "fx"
    fixtures_dir.mkdir()
    recorder = Recorder(fixtures_dir=fixtures_dir, fake_sleep=fake_sleep)

    class FakeClockClient(RecordingHttpClient):
        def __init__(
            self,
            *,
            contact_url: str,
            limiter: RateLimiter,
            timeout_s: float,
            retry: RetryPolicy,
            sleep: Callable[[float], None] = fake_sleep,
            rng: Callable[[], float] = lambda: 1.0,
        ) -> None:
            recorder.clients.append({"contact_url": contact_url, "timeout_s": timeout_s, "retry": retry})
            super().__init__(
                contact_url=contact_url,
                limiter=fake_limiter(fake_sleep),
                timeout_s=timeout_s,
                retry=retry,
                sleep=sleep,
                rng=rng,
            )

    monkeypatch.setattr(cli, "RecordingHttpClient", FakeClockClient)
    return recorder


def _summary(out: str) -> list[str]:
    """Stdout without the structlog JSON lines."""
    return [line for line in out.splitlines() if not line.startswith("{")]


def _expected_text(body: JsonValue) -> str:
    return json.dumps(body, indent=2, ensure_ascii=False) + "\n"


def _no_files(directory: Path) -> bool:
    return not any(p.is_file() for p in directory.rglob("*"))


def test_greenhouse_recording(rec: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    with respx.mock:
        route = respx.get(GH_URL, params={"content": "true"}).respond(json=GH_BODY)
        assert rec.run("--source", "greenhouse", "--board", "acme") == cli.EXIT_OK
    text = rec.path("greenhouse").read_text(encoding="utf-8")
    assert text == _expected_text(GH_BODY)
    assert text.startswith('{\n  "jobs": [\n    {\n      "id": 101,')
    assert '"name": "Zürich"' in text  # non-ASCII kept literally
    assert text.endswith("}\n")
    assert json.loads(text) == GH_BODY
    assert route.calls.last.request.headers["User-Agent"] == f"JobMan/0.1 (+{CONTACT_URL})"
    assert rec.clients == [
        {"contact_url": CONTACT_URL, "timeout_s": 12.5, "retry": RetryPolicy(max_attempts=2)}
    ]
    assert _summary(capsys.readouterr().out) == [
        f"recorded greenhouse/acme -> {rec.path('greenhouse')}",
        f"request: GET {GH_URL}?content=true",
        "postings: 2, requests: 1",
        "scrubbed: emails=0 phones=0",
        "review before commit: recruiter names and trimming (at most 20 postings) are manual, "
        "see tests_jobman/fixtures/README.md",
    ]


def test_lever_recording(rec: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    with respx.mock:
        respx.get(LEVER_US, params={"mode": "json"}).respond(json=LEVER_BODY)
        assert rec.run("--source", "lever", "--board", "acme") == cli.EXIT_OK
    text = rec.path("lever").read_text(encoding="utf-8")
    assert text == _expected_text(LEVER_BODY)
    assert text.startswith('[\n  {\n    "id": ')
    assert "Analyst \u2013 Teilzeit" in text  # non-ASCII kept literally
    summary = _summary(capsys.readouterr().out)
    assert summary[1:3] == [f"request: GET {LEVER_US}?mode=json", "postings: 1, requests: 1"]


def test_lever_eu_fallback_records_only_the_eu_body(
    rec: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    with respx.mock:
        us = respx.get(LEVER_US).respond(404, json={"ok": False, "error": "Document not found"})
        eu = respx.get(LEVER_EU).respond(json=LEVER_BODY)
        assert rec.run("--source", "lever", "--board", "acme") == cli.EXIT_OK
    assert (us.call_count, eu.call_count) == (1, 1)
    assert rec.path("lever").read_text(encoding="utf-8") == _expected_text(LEVER_BODY)
    summary = _summary(capsys.readouterr().out)
    assert summary[1:3] == [f"request: GET {LEVER_EU}?mode=json", "postings: 1, requests: 2"]


def test_one_retry_after_5xx(rec: Recorder) -> None:
    with respx.mock:
        route = respx.get(GH_URL).mock(side_effect=[httpx.Response(503), httpx.Response(200, json=GH_BODY)])
        assert rec.run("--source", "greenhouse", "--board", "acme") == cli.EXIT_OK
    assert route.call_count == 2
    assert rec.fake_sleep.delays == [2.0]  # one backoff, on the fake clock
    assert rec.path("greenhouse").read_text(encoding="utf-8") == _expected_text(GH_BODY)


def test_5xx_twice_fails_without_writing(rec: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    with respx.mock:
        route = respx.get(GH_URL).respond(500)
        assert rec.run("--source", "greenhouse", "--board", "acme") == cli.EXIT_FAILED
    assert route.call_count == 2  # at most one retry
    assert _no_files(rec.fixtures_dir)
    err = capsys.readouterr().err
    assert err.strip().splitlines() == [f"jobman: greenhouse/acme: HTTP 500 for {GH_URL}"]


@pytest.mark.parametrize(("source", "urls"), [("greenhouse", [GH_URL]), ("lever", [LEVER_US, LEVER_EU])])
def test_board_not_found(
    source: str, urls: list[str], rec: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    with respx.mock:
        routes = [respx.get(url).respond(404) for url in urls]
        assert rec.run("--source", source, "--board", "acme") == cli.EXIT_NOT_FOUND
    assert [r.call_count for r in routes] == [1] * len(urls)
    assert _no_files(rec.fixtures_dir)
    assert len(capsys.readouterr().err.strip().splitlines()) == 1


def test_unexpected_payload_fails_without_writing(rec: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    with respx.mock:
        respx.get(GH_URL).respond(json={"meta": {"total": 0}})
        assert rec.run("--source", "greenhouse", "--board", "acme") == cli.EXIT_FAILED
    assert _no_files(rec.fixtures_dir)
    assert "expected an object with a 'jobs' list" in capsys.readouterr().err


class _StubConnector(GreenhouseConnector):
    """Greenhouse terms and host group, but a listing made of the given GETs."""

    urls: ClassVar[list[str]] = []

    def list_postings(self, target: CrawlTarget, http: HttpClient) -> ListingResult:
        for url in self.urls:
            http.get_json(url, host_group=self.host_group)
        return ListingResult(items=(), complete=True)


def _stub(monkeypatch: pytest.MonkeyPatch, *urls: str) -> None:
    monkeypatch.setattr(_StubConnector, "urls", list(urls))
    monkeypatch.setattr(cli, "REGISTRY", {"greenhouse": _StubConnector()})


def test_more_than_one_response_fails_without_writing(
    rec: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _stub(monkeypatch, "https://ats.example.invalid/list", "https://ats.example.invalid/detail/1")
    with respx.mock:
        respx.get("https://ats.example.invalid/list").respond(json=[{"id": 1}])
        respx.get("https://ats.example.invalid/detail/1").respond(json={"id": 1})
        assert rec.run("--source", "greenhouse", "--board", "acme") == cli.EXIT_FAILED
    assert _no_files(rec.fixtures_dir)
    assert capsys.readouterr().err.strip().splitlines() == [
        "jobman: greenhouse/acme: listing produced 2 successful responses "
        "(https://ats.example.invalid/list, https://ats.example.invalid/detail/1); "
        "the recorder supports exactly one per listing"
    ]


def test_postings_count_is_na_for_other_shapes(
    rec: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _stub(monkeypatch, "https://ats.example.invalid/list")
    with respx.mock:
        respx.get("https://ats.example.invalid/list").respond(json={"items": []})
        assert rec.run("--source", "greenhouse", "--board", "acme") == cli.EXIT_OK
    summary = _summary(capsys.readouterr().out)
    assert summary[1:3] == ["request: GET https://ats.example.invalid/list", "postings: n/a, requests: 1"]


def test_scrubs_before_writing(rec: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    body: JsonValue = {
        "jobs": [
            {"id": 1, "content": '&lt;a href="mailto:jane.doe@acme.com"&gt;Jane&lt;/a&gt; +43 664 1234567'}
        ]
    }
    with respx.mock:
        respx.get(GH_URL).respond(json=body)
        assert rec.run("--source", "greenhouse", "--board", "acme") == cli.EXIT_OK
    written = json.loads(rec.path("greenhouse").read_text(encoding="utf-8"))
    assert written["jobs"][0]["content"] == (
        f'&lt;a href="mailto:{EMAIL_PLACEHOLDER}"&gt;Jane&lt;/a&gt; {PHONE_PLACEHOLDER}'
    )
    assert "scrubbed: emails=1 phones=1" in _summary(capsys.readouterr().out)


def test_existing_file_is_refused_before_any_request(
    rec: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    existing = rec.path("greenhouse")
    existing.parent.mkdir()
    existing.write_text("old\n", encoding="utf-8")
    with respx.mock:
        route = respx.get(GH_URL).respond(json=GH_BODY)
        assert rec.run("--source", "greenhouse", "--board", "acme") == cli.EXIT_OUTPUT
    assert route.call_count == 0
    assert existing.read_text(encoding="utf-8") == "old\n"
    assert capsys.readouterr().err.strip().splitlines() == [
        f"jobman: {existing} already exists (use --force to replace it)"
    ]


def test_force_replaces_existing_file(rec: Recorder) -> None:
    existing = rec.path("greenhouse")
    existing.parent.mkdir()
    existing.write_text("old\n", encoding="utf-8")
    with respx.mock:
        respx.get(GH_URL).respond(json=GH_BODY)
        assert rec.run("--source", "greenhouse", "--board", "acme", "--force") == cli.EXIT_OK
    assert existing.read_text(encoding="utf-8") == _expected_text(GH_BODY)
    assert os.stat(existing).st_mode & 0o777 == 0o644
    assert sorted(p.name for p in existing.parent.iterdir()) == ["acme.json"]


def test_failed_forced_run_leaves_existing_file_unchanged(rec: Recorder) -> None:
    existing = rec.path("greenhouse")
    existing.parent.mkdir()
    existing.write_text("old\n", encoding="utf-8")
    with respx.mock:
        respx.get(GH_URL).respond(500)
        assert rec.run("--source", "greenhouse", "--board", "acme", "--force") == cli.EXIT_FAILED
    assert existing.read_text(encoding="utf-8") == "old\n"


def test_failed_replace_leaves_existing_file_and_no_temp_file(
    rec: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    existing = rec.path("greenhouse")
    existing.parent.mkdir()
    existing.write_text("old\n", encoding="utf-8")

    def failing_replace(src: str | Path, dst: str | Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", failing_replace)
    with respx.mock:
        respx.get(GH_URL).respond(json=GH_BODY)
        assert rec.run("--source", "greenhouse", "--board", "acme", "--force") == cli.EXIT_FAILED
    assert existing.read_text(encoding="utf-8") == "old\n"
    assert sorted(p.name for p in existing.parent.iterdir()) == ["acme.json"]
    assert capsys.readouterr().err.strip().splitlines() == [f"jobman: cannot write {existing}: disk full"]


def test_missing_fixtures_dir_is_refused(rec: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    missing = rec.fixtures_dir / "nope"
    with respx.mock:
        route = respx.get(GH_URL).respond(json=GH_BODY)
        exit_code = cli.main(
            [
                "fixtures",
                "record",
                "--source",
                "greenhouse",
                "--board",
                "acme",
                "--fixtures-dir",
                str(missing),
            ]
        )
    assert exit_code == cli.EXIT_OUTPUT
    assert route.call_count == 0
    assert not missing.exists()
    assert capsys.readouterr().err.strip().splitlines() == [
        f"jobman: fixtures directory {missing} does not exist"
    ]


def test_default_fixtures_dir_is_relative_to_cwd(rec: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    # cwd is tmp_path, which has no tests_jobman/fixtures: refused, nothing created.
    assert cli.main(["fixtures", "record", "--source", "greenhouse", "--board", "acme"]) == cli.EXIT_OUTPUT
    assert "jobman: fixtures directory tests_jobman/fixtures does not exist" in capsys.readouterr().err
    assert not Path("tests_jobman").exists()


@pytest.mark.parametrize("board", ["../acme", "a/b", ".hidden", ""])
def test_unsafe_board_names_are_rejected(board: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["fixtures", "record", "--source", "greenhouse", "--board", board])
    assert caught.value.code == 2
    assert "invalid board name" in capsys.readouterr().err


def _no_settings() -> None:
    raise AssertionError("a refused recording must not read settings, touch files or the network")


def _terms(status: TermsStatus) -> SourceTerms:
    return SourceTerms(status=status, url="https://example.invalid/terms", checked_on=date(2026, 11, 30))


@pytest.mark.parametrize("dev", [[], ["--dev"]])
def test_blocked_is_refused_even_with_dev(
    dev: list[str], rec: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "HttpSettings", _no_settings)
    monkeypatch.setattr(LeverConnector, "terms", _terms(TermsStatus.BLOCKED))
    with respx.mock:
        route = respx.get(LEVER_US).respond(json=LEVER_BODY)
        assert rec.run("--source", "lever", "--board", "acme", *dev) == cli.EXIT_REFUSED
    assert route.call_count == 0
    assert _no_files(rec.fixtures_dir)
    assert capsys.readouterr().err.strip().splitlines() == [
        "jobman: refusing to record fixtures from lever: terms_status=blocked (not even with --dev)"
    ]


def test_to_verify_is_refused_without_dev(
    rec: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "HttpSettings", _no_settings)
    monkeypatch.setattr(GreenhouseConnector, "terms", _terms(TermsStatus.TO_VERIFY))
    with respx.mock:
        route = respx.get(GH_URL).respond(json=GH_BODY)
        assert rec.run("--source", "greenhouse", "--board", "acme") == cli.EXIT_REFUSED
    assert route.call_count == 0
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1
    assert err[0].startswith("jobman: refusing to record fixtures from greenhouse: terms_status=to_verify")


def test_to_verify_is_recorded_with_dev(
    rec: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(GreenhouseConnector, "terms", _terms(TermsStatus.TO_VERIFY))
    with respx.mock:
        respx.get(GH_URL).respond(json=GH_BODY)
        assert rec.run("--source", "greenhouse", "--board", "acme", "--dev") == cli.EXIT_OK
    assert rec.path("greenhouse").read_text(encoding="utf-8") == _expected_text(GH_BODY)
    logs = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert {"event": "terms_unverified", "source": "greenhouse", "terms_status": "to_verify"}.items() <= next(
        log for log in logs if log["event"] == "terms_unverified"
    ).items()
