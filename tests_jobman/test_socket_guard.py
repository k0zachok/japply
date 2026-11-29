import socket

import pytest

from tests_jobman.conftest import LiveNetworkError


def test_connecting_to_a_non_local_host_is_blocked() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock, pytest.raises(LiveNetworkError):
        sock.connect(("93.184.215.14", 443))


def test_connect_ex_to_a_non_local_host_is_blocked() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock, pytest.raises(LiveNetworkError):
        sock.connect_ex(("example.com", 80))
