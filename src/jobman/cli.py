"""`jobman` command line."""

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path

import structlog

from jobman.config import HttpSettings, Settings
from jobman.connectors.base import BoardNotFoundError, ConnectorError, CrawlTarget, SourceTerms, TermsStatus
from jobman.connectors.registry import REGISTRY
from jobman.fixtures.recorder import (
    RecorderError,
    RecordingHttpClient,
    postings_count,
    record_listing,
    write_fixture,
)
from jobman.fixtures.scrub import scrub_json
from jobman.http.client import HttpClient, HttpError, RetryPolicy
from jobman.http.ratelimit import RateLimiter
from jobman.observability.logging import configure_logging
from jobman.runtime.crawl import run_crawl
from jobman.storage.db import make_engine, make_session_factory
from jobman.storage.repository import FetchOutcome

EXIT_OK = 0
EXIT_NOT_FOUND = 3
EXIT_FAILED = 4
EXIT_REFUSED = 5
EXIT_OUTPUT = 6  # fixture output refused: directory missing, or file exists without --force

DEFAULT_FIXTURES_DIR = Path("tests_jobman/fixtures")
RECORD_RETRY = RetryPolicy(max_attempts=2)  # one request per board plus at most one retry (ROADMAP Decisions)
_BOARD_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")

_log = structlog.get_logger(__name__)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jobman", description="JobMan job ingestion platform")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest", help="crawl one board end to end and print counters")
    ingest.add_argument("--source", required=True, choices=sorted(REGISTRY))
    ingest.add_argument("--board", required=True, help="board token (Greenhouse) or site name (Lever)")
    ingest.add_argument("--company", help="employer name, used when the source gives none")
    ingest.add_argument(
        "--dev", action="store_true", help="allow sources whose terms are not verified yet (development only)"
    )
    fixtures = commands.add_parser("fixtures", help="connector test fixtures")
    fixtures_commands = fixtures.add_subparsers(dest="fixtures_command", required=True)
    record = fixtures_commands.add_parser(
        "record",
        help="record one board's listing response, scrubbed, as a fixture file (review before commit)",
    )
    record.add_argument("--source", required=True, choices=sorted(REGISTRY))
    record.add_argument("--board", required=True, type=_board_name, help="board token or site name")
    record.add_argument(
        "--dev", action="store_true", help="allow sources whose terms are not verified yet (development only)"
    )
    record.add_argument("--force", action="store_true", help="replace an existing fixture file")
    record.add_argument(
        "--fixtures-dir",
        type=Path,
        default=DEFAULT_FIXTURES_DIR,
        help=f"existing fixtures directory (default: {DEFAULT_FIXTURES_DIR})",
    )
    return parser


def _board_name(value: str) -> str:
    """A board that is safe as a file name: letters, digits, '.', '_', '-', not starting with '.'."""
    if _BOARD_NAME.fullmatch(value) is None:
        raise argparse.ArgumentTypeError(f"invalid board name {value!r}")
    return value


def _terms_refusal(source: str, terms: SourceTerms, dev: bool, *, action: str) -> str | None:
    """The refusal message when the source's terms forbid this run, else None (ADR 0003 compliance gate)."""
    if terms.status is TermsStatus.BLOCKED:
        return f"jobman: refusing to {action} from {source}: terms_status=blocked (not even with --dev)"
    if terms.status is TermsStatus.TO_VERIFY and not dev:
        return (
            f"jobman: refusing to {action} from {source}: terms_status=to_verify "
            "(verified terms required; --dev allows to_verify for development)"
        )
    return None


def _terms_gate(source: str, terms: SourceTerms, dev: bool, *, action: str) -> int | None:
    """EXIT_REFUSED (after printing why) when the terms forbid the run; else None, warning on to_verify."""
    if (refusal := _terms_refusal(source, terms, dev, action=action)) is not None:
        print(refusal, file=sys.stderr)
        return EXIT_REFUSED
    if terms.status is TermsStatus.TO_VERIFY:
        _log.warning("terms_unverified", source=source, terms_status=terms.status.value)
    return None


def _ingest(source: str, board: str, company: str | None, dev: bool) -> int:
    connector = REGISTRY[source]
    if (refused := _terms_gate(source, connector.terms, dev, action="ingest")) is not None:
        return refused
    settings = Settings()
    engine = make_engine(settings.database_url)
    try:
        target = CrawlTarget(source=source, key=board, company_name=company)
        limiter = RateLimiter(
            rate_per_s=settings.jobman_rate_limit_per_s, burst=settings.jobman_rate_limit_burst
        )
        with HttpClient(
            contact_url=settings.jobman_contact_url,
            limiter=limiter,
            timeout_s=settings.jobman_http_timeout_s,
        ) as http:
            counters = run_crawl(make_session_factory(engine), connector, target, http)
    finally:
        engine.dispose()
    print(f"{source}/{board}: {counters.summary()}")
    if counters.outcome is FetchOutcome.OK:
        return EXIT_OK
    return EXIT_NOT_FOUND if counters.outcome is FetchOutcome.NOT_FOUND else EXIT_FAILED


def _record(source: str, board: str, *, dev: bool, force: bool, fixtures_dir: Path) -> int:
    """Record one listing response, scrub it and write it atomically; nothing is written on any failure."""
    connector = REGISTRY[source]
    if (refused := _terms_gate(source, connector.terms, dev, action="record fixtures")) is not None:
        return refused
    if not fixtures_dir.is_dir():
        print(f"jobman: fixtures directory {fixtures_dir} does not exist", file=sys.stderr)
        return EXIT_OUTPUT
    path = fixtures_dir / source / f"{board}.json"
    if path.exists() and not force:
        print(f"jobman: {path} already exists (use --force to replace it)", file=sys.stderr)
        return EXIT_OUTPUT
    settings = HttpSettings()
    limiter = RateLimiter(rate_per_s=settings.jobman_rate_limit_per_s, burst=settings.jobman_rate_limit_burst)
    try:
        with RecordingHttpClient(
            contact_url=settings.jobman_contact_url,
            limiter=limiter,
            timeout_s=settings.jobman_http_timeout_s,
            retry=RECORD_RETRY,
        ) as http:
            capture = record_listing(connector, source, board, http)
    except BoardNotFoundError as exc:
        _log.info("fixture_record_not_found", source=source, board=board)
        print(f"jobman: {exc}", file=sys.stderr)
        return EXIT_NOT_FOUND
    except (ConnectorError, HttpError, RecorderError) as exc:
        _log.warning("fixture_record_failed", source=source, board=board, error_class=type(exc).__name__)
        print(f"jobman: {source}/{board}: {exc}", file=sys.stderr)
        return EXIT_FAILED
    body, counts = scrub_json(capture.body)
    try:
        path.parent.mkdir(exist_ok=True)
        write_fixture(path, body)
    except OSError as exc:
        _log.warning("fixture_write_failed", path=str(path), error_class=type(exc).__name__)
        print(f"jobman: cannot write {path}: {exc}", file=sys.stderr)
        return EXIT_FAILED
    count = postings_count(body)
    print(f"recorded {source}/{board} -> {path}")
    print(f"request: GET {capture.request_url}")
    print(f"postings: {'n/a' if count is None else count}, requests: {http.requests}")
    print(f"scrubbed: emails={counts.emails} phones={counts.phones}")
    print(
        "review before commit: recruiter names and trimming (at most 20 postings) are manual, "
        "see tests_jobman/fixtures/README.md"
    )
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    configure_logging()
    if args.command == "ingest":
        return _ingest(args.source, args.board, args.company, args.dev)
    return _record(  # "fixtures record" is the only fixtures command
        args.source, args.board, dev=args.dev, force=args.force, fixtures_dir=args.fixtures_dir
    )


if __name__ == "__main__":
    sys.exit(main())
