"""Minimal HTTP client wrapper: timeouts, User-Agent, retry with backoff (M1 scope).

Per-host-group rate limiting, Retry-After and the circuit breaker come in M2/M6.
"""

import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import Self

import httpx
import structlog
from pydantic import JsonValue, TypeAdapter, ValidationError

_log = structlog.get_logger(__name__)
_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)

VERSION = "0.1"


class HttpError(Exception):
    """Base class of HTTP layer failures."""

    def __init__(self, message: str, url: str) -> None:
        super().__init__(message)
        self.url = url


class HttpStatusError(HttpError):
    def __init__(self, status: int, url: str) -> None:
        super().__init__(f"HTTP {status} for {url}", url)
        self.status = status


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


class HttpClient:
    """One wrapper used by every connector. Counts requests and errors for the fetch_run row."""

    def __init__(
        self,
        *,
        contact_url: str,
        timeout_s: float = 30.0,
        retry: RetryPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: Callable[[], float] = random.random,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.user_agent = f"JobMan/{VERSION} (+{contact_url})"
        self.retry = retry or RetryPolicy()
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

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> JsonValue:
        """GET and decode JSON. Retries 408/429/5xx and transport errors; raises HttpError subclasses."""
        response = self._get(url, params)
        try:
            return _JSON.validate_json(response.content)
        except ValidationError as exc:
            self.errors += 1
            _log.warning("http_invalid_json", url=url, error=str(exc.errors()[0]["msg"]))
            raise HttpTransportError(f"invalid JSON from {url}", url) from exc

    def _get(self, url: str, params: Mapping[str, str] | None) -> httpx.Response:
        attempt = 0
        while True:
            attempt += 1
            self.requests += 1
            started = time.monotonic()
            try:
                response = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                self.errors += 1
                _log.warning(
                    "http_transport_error",
                    url=url,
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
                status=status,
                attempt=attempt,
                duration_ms=round((time.monotonic() - started) * 1000),
            )
            if status < 400:
                return response
            self.errors += 1
            if not _retryable(status) or attempt >= self.retry.max_attempts:
                raise HttpStatusError(status, url)
            self._sleep(self.retry.delay(attempt, self._rng))
