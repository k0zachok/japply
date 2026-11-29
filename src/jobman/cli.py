"""`jobman` command line."""

import argparse
import sys
from collections.abc import Sequence

import structlog

from jobman.config import Settings
from jobman.connectors.base import CrawlTarget, SourceTerms, TermsStatus
from jobman.connectors.registry import REGISTRY
from jobman.http.client import HttpClient
from jobman.http.ratelimit import RateLimiter
from jobman.observability.logging import configure_logging
from jobman.runtime.crawl import run_crawl
from jobman.storage.db import make_engine, make_session_factory
from jobman.storage.repository import FetchOutcome

EXIT_OK = 0
EXIT_NOT_FOUND = 3
EXIT_FAILED = 4
EXIT_REFUSED = 5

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
    return parser


def _terms_refusal(source: str, terms: SourceTerms, dev: bool) -> str | None:
    """The refusal message when the source's terms forbid this run, else None (ADR 0003 compliance gate)."""
    if terms.status is TermsStatus.BLOCKED:
        return f"jobman: refusing to ingest from {source}: terms_status=blocked (not even with --dev)"
    if terms.status is TermsStatus.TO_VERIFY and not dev:
        return (
            f"jobman: refusing to ingest from {source}: terms_status=to_verify "
            "(verified terms required; --dev allows to_verify for development)"
        )
    return None


def _ingest(source: str, board: str, company: str | None, dev: bool) -> int:
    connector = REGISTRY[source]
    if (refusal := _terms_refusal(source, connector.terms, dev)) is not None:
        print(refusal, file=sys.stderr)
        return EXIT_REFUSED
    if connector.terms.status is TermsStatus.TO_VERIFY:
        _log.warning("terms_unverified", source=source, terms_status=connector.terms.status.value)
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


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    configure_logging()
    return _ingest(args.source, args.board, args.company, args.dev)  # "ingest" is the only command so far


if __name__ == "__main__":
    sys.exit(main())
