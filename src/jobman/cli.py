"""`jobman` command line."""

import argparse
import sys
from collections.abc import Sequence

from jobman.config import Settings
from jobman.connectors.base import CrawlTarget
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jobman", description="JobMan job ingestion platform")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest", help="crawl one board end to end and print counters")
    ingest.add_argument("--source", required=True, choices=sorted(REGISTRY))
    ingest.add_argument("--board", required=True, help="board token (Greenhouse) or site name (Lever)")
    ingest.add_argument("--company", help="employer name, used when the source gives none")
    return parser


def _ingest(source: str, board: str, company: str | None) -> int:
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
            counters = run_crawl(make_session_factory(engine), REGISTRY[source], target, http)
    finally:
        engine.dispose()
    print(f"{source}/{board}: {counters.summary()}")
    if counters.outcome is FetchOutcome.OK:
        return EXIT_OK
    return EXIT_NOT_FOUND if counters.outcome is FetchOutcome.NOT_FOUND else EXIT_FAILED


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    configure_logging()
    return _ingest(args.source, args.board, args.company)  # "ingest" is the only command in M1


if __name__ == "__main__":
    sys.exit(main())
