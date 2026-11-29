"""Shared test setup: a socket guard (no live network) and fixture loading."""

import json
import socket
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue

FIXTURES = Path(__file__).parent / "fixtures"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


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
