"""Shared test setup: a socket guard (no live network) and fixture loading."""

import json
import socket
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue

from jobman.http.client import HttpClient, RetryPolicy
from jobman.http.ratelimit import RateLimiter

FIXTURES = Path(__file__).parent / "fixtures"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
CONTACT_URL = "https://example.invalid/jobman-tests"
WALL_CLOCK = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)


class LiveNetworkError(RuntimeError):
    """A test tried to open a socket to a non-local host."""


_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _check(sock: socket.socket, address: Any) -> None:
    if sock.family == getattr(socket, "AF_UNIX", None):
        return
    host = address[0] if isinstance(address, tuple) else address
    if host not in LOCAL_HOSTS:
        raise LiveNetworkError(f"live network access blocked in tests: {address!r}")


def _guarded_connect(self: socket.socket, address: Any) -> None:
    _check(self, address)
    _real_connect(self, address)


def _guarded_connect_ex(self: socket.socket, address: Any) -> int:
    _check(self, address)
    return _real_connect_ex(self, address)


@pytest.fixture(autouse=True)
def _no_live_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _guarded_connect_ex)


def load_fixture(source: str, board: str) -> JsonValue:
    data: JsonValue = json.loads((FIXTURES / source / f"{board}.json").read_text(encoding="utf-8"))
    return data


class FakeSleep:
    """Records sleeps and is also the monotonic clock they advance, so nothing really sleeps."""

    def __init__(self) -> None:
        self.delays: list[float] = []
        self.now = 1000.0

    def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)
        self.now += seconds

    def monotonic(self) -> float:
        return self.now


def fake_limiter(fake_sleep: FakeSleep) -> RateLimiter:
    """The production defaults (1 request/s, burst 2) on the fake clock."""
    return RateLimiter(rate_per_s=1.0, burst=2, clock=fake_sleep.monotonic, sleep=fake_sleep)


@pytest.fixture
def fake_sleep() -> FakeSleep:
    return FakeSleep()


@pytest.fixture
def http(fake_sleep: FakeSleep) -> Iterator[HttpClient]:
    """Client with deterministic jitter (rng = 1.0, so the delay is the cap of each step) and no sleeping."""
    with HttpClient(
        contact_url=CONTACT_URL,
        limiter=fake_limiter(fake_sleep),
        retry=RetryPolicy(),
        sleep=fake_sleep,
        rng=lambda: 1.0,
        wall_clock=lambda: WALL_CLOCK,
    ) as client:
        yield client
