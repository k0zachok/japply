"""Shared test setup: a socket guard (no live network) and fixture loading."""

import json
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue

from jobman.http.client import HttpClient, RetryPolicy

FIXTURES = Path(__file__).parent / "fixtures"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
CONTACT_URL = "https://example.invalid/jobman-tests"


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
    def __init__(self) -> None:
        self.delays: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


@pytest.fixture
def fake_sleep() -> FakeSleep:
    return FakeSleep()


@pytest.fixture
def http(fake_sleep: FakeSleep) -> Iterator[HttpClient]:
    """Client with deterministic jitter (rng = 1.0, so the delay is the cap of each step) and no sleeping."""
    with HttpClient(
        contact_url=CONTACT_URL, retry=RetryPolicy(), sleep=fake_sleep, rng=lambda: 1.0
    ) as client:
        yield client
