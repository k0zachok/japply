"""Record what a connector receives from its listing endpoint, as a fixture file (ROADMAP M2).

The connector's own `list_postings` runs against a `RecordingHttpClient`, so the recording is exactly the body
the connector decoded. One successful response per listing is supported; the file is written atomically.
"""

import json
import os
import random
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

from pydantic import JsonValue

from jobman.connectors.base import Connector, CrawlTarget
from jobman.http.client import HttpClient, RetryPolicy
from jobman.http.ratelimit import RateLimiter

FIXTURE_MODE = 0o644


class RecorderError(Exception):
    """The listing cannot be recorded as one fixture file."""


@dataclass(frozen=True, slots=True)
class Capture:
    """One successful GET as the connector received it."""

    url: str
    params: Mapping[str, str]
    body: JsonValue

    @property
    def request_url(self) -> str:
        """The URL with its query string, for display."""
        return f"{self.url}?{urlencode(self.params)}" if self.params else self.url


class RecordingHttpClient(HttpClient):
    """HttpClient that keeps every successfully decoded JSON response; behaviour is otherwise unchanged."""

    def __init__(
        self,
        *,
        contact_url: str,
        limiter: RateLimiter,
        timeout_s: float,
        retry: RetryPolicy,
        sleep: Callable[[float], None] = time.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        super().__init__(
            contact_url=contact_url, limiter=limiter, timeout_s=timeout_s, retry=retry, sleep=sleep, rng=rng
        )
        self.captures: list[Capture] = []

    def get_json(self, url: str, params: Mapping[str, str] | None = None, *, host_group: str) -> JsonValue:
        body = super().get_json(url, params, host_group=host_group)  # raises on 404 and errors: not captured
        self.captures.append(Capture(url=url, params=dict(params or {}), body=body))
        return body


def record_listing(connector: Connector, source: str, board: str, http: RecordingHttpClient) -> Capture:
    """Run the connector's listing and return its single successful response.

    Connector and HTTP errors propagate. More (or fewer) than one successful response raises RecorderError.
    """
    connector.list_postings(CrawlTarget(source=source, key=board), http)
    if len(http.captures) != 1:
        urls = ", ".join(capture.request_url for capture in http.captures) or "none"
        raise RecorderError(
            f"listing produced {len(http.captures)} successful responses ({urls}); "
            "the recorder supports exactly one per listing"
        )
    return http.captures[0]


def postings_count(body: JsonValue) -> int | None:
    """Postings in a listing body: a top-level list, or the Greenhouse `jobs` list; None for other shapes."""
    if isinstance(body, list):
        return len(body)
    if isinstance(body, dict) and isinstance(jobs := body.get("jobs"), list):
        return len(jobs)
    return None


def write_fixture(path: Path, body: JsonValue) -> None:
    """Write 2-space indented UTF-8 JSON with a trailing newline, atomically (temp file, then replace)."""
    text = json.dumps(body, indent=2, ensure_ascii=False) + "\n"
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp:
            tmp.write(text)
            tmp.flush()
            os.fsync(tmp.fileno())
        tmp_path.chmod(FIXTURE_MODE)  # mkstemp creates 0600
        os.replace(tmp_path, path)
    except OSError:
        tmp_path.unlink(missing_ok=True)
        raise
