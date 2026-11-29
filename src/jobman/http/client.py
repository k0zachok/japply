"""HTTP client wrapper: timeouts, User-Agent, per-host-group rate limit, retry with backoff, Retry-After.

The circuit breaker comes in M6.
"""

import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from types import TracebackType
from typing import Final, Self

import httpx
import structlog
from pydantic import JsonValue, TypeAdapter, ValidationError

from jobman.http.ratelimit import RateLimiter

_log = structlog.get_logger(__name__)
_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)

VERSION = "0.1"
MAX_RETRY_AFTER_S: Final = 120.0
RETRY_AFTER_STATUSES: Final = frozenset({429, 503})


class HttpError(Exception):
    """Base class of HTTP layer failures."""

    def __init__(self, message: str, url: str) -> None:
        super().__init__(message)
        self.url = url


class HttpStatusError(HttpError):
    def __init__(self, status: int, url: str) -> None:
        super().__init__(f"HTTP {status} for {url}", url)
        self.status = status


class HttpNotFoundError(HttpStatusError):
    """HTTP 404: a board-lifecycle signal (ADR 0004), never counted as an error."""

    def __init__(self, url: str) -> None:
        super().__init__(404, url)


class HttpTransportError(HttpError):
    """Connection failure, timeout, or a body that is not valid JSON."""


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay_s: float = 2.0
    max_delay_s: float = 60.0

    def delay(self, attempt: int, rng: Callable[[], float]) -> float:
        """Full jitter: uniform in [0, min(cap, base * 2**(attempt-1))]."""
        return rng() * min(self.max_delay_s, self.base_delay_s * 2.0 ** (attempt - 1))


def _retryable(status: int) -> bool:
    return status in (408, 429) or status >= 500


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _retry_after_s(value: str | None, now: datetime) -> float | None:
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP-date); None if absent or malformed."""
    if value is None:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - now).total_seconds())


class HttpClient:
    """One wrapper used by every connector. Counts requests and errors for the fetch_run row."""

    def __init__(
        self,
        *,
        contact_url: str,
        limiter: RateLimiter,
        timeout_s: float = 30.0,
        retry: RetryPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: Callable[[], float] = random.random,
        transport: httpx.BaseTransport | None = None,
        wall_clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.user_agent = f"JobMan/{VERSION} (+{contact_url})"
        self.retry = retry or RetryPolicy()
        self.limiter = limiter
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._rng = rng
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout_s),
            headers={"User-Agent": self.user_agent, "Accept": "application/json"},
            follow_redirects=True,
            transport=transport,
        )
        self.requests = 0
        self.errors = 0

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def reset_counters(self) -> None:
        self.requests = 0
        self.errors = 0

    def get_json(self, url: str, params: Mapping[str, str] | None = None, *, host_group: str) -> JsonValue:
        """GET and decode JSON, paced by the host group's token bucket.

        Retries 408/429/5xx and transport errors; raises HttpError subclasses (HttpNotFoundError for 404).
        """
        response = self._get(url, params, host_group)
        try:
            return _JSON.validate_json(response.content)
        except ValidationError as exc:
            self.errors += 1
            _log.warning("http_invalid_json", url=url, error=str(exc.errors()[0]["msg"]))
            raise HttpTransportError(f"invalid JSON from {url}", url) from exc

    def _get(self, url: str, params: Mapping[str, str] | None, host_group: str) -> httpx.Response:
        attempt = 0
        while True:
            attempt += 1
            self.limiter.acquire(host_group)
            self.requests += 1
            started = time.monotonic()
            try:
                response = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                self.errors += 1
                _log.warning(
                    "http_transport_error",
                    url=url,
                    host_group=host_group,
                    attempt=attempt,
                    error_class=type(exc).__name__,
                    duration_ms=round((time.monotonic() - started) * 1000),
                )
                if attempt >= self.retry.max_attempts:
                    raise HttpTransportError(f"{type(exc).__name__} for {url}", url) from exc
                self._sleep(self.retry.delay(attempt, self._rng))
                continue
            status = response.status_code
            _log.info(
                "http_request",
                url=url,
                host=response.url.host,
                host_group=host_group,
                status=status,
                attempt=attempt,
                duration_ms=round((time.monotonic() - started) * 1000),
            )
            if status < 400:
                return response
            if status == 404:
                _log.info("http_not_found", url=url, host_group=host_group)
                raise HttpNotFoundError(url)
            self.errors += 1
            if status in RETRY_AFTER_STATUSES:
                wait = _retry_after_s(response.headers.get("Retry-After"), self._wall_clock())
                if wait is not None:
                    self._honour_retry_after(url, host_group, status, attempt, wait)
                    continue
            if not _retryable(status) or attempt >= self.retry.max_attempts:
                raise HttpStatusError(status, url)
            self._sleep(self.retry.delay(attempt, self._rng))

    def _honour_retry_after(self, url: str, host_group: str, status: int, attempt: int, wait: float) -> None:
        """Block the host group for the Retry-After period; the next acquire() does the waiting."""
        if wait > MAX_RETRY_AFTER_S:
            _log.warning(
                "http_retry_after_too_long", url=url, host_group=host_group, status=status, retry_after_s=wait
            )
            raise HttpStatusError(status, url)
        self.limiter.block(host_group, wait)
        _log.info("http_retry_after", url=url, host_group=host_group, status=status, retry_after_s=wait)
        if attempt >= self.retry.max_attempts:
            raise HttpStatusError(status, url)
