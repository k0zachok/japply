import pytest

from jobman.http.ratelimit import RateLimiter
from tests_jobman.conftest import FakeSleep


def _limiter(sleep: FakeSleep, rate_per_s: float = 1.0, burst: int = 2) -> RateLimiter:
    return RateLimiter(rate_per_s=rate_per_s, burst=burst, clock=sleep.monotonic, sleep=sleep)


def test_burst_is_free_then_requests_are_paced(fake_sleep: FakeSleep) -> None:
    limiter = _limiter(fake_sleep)
    limiter.acquire("a")
    limiter.acquire("a")
    assert fake_sleep.delays == []
    limiter.acquire("a")
    limiter.acquire("a")
    assert fake_sleep.delays == [1.0, 1.0]


def test_rate_sets_the_spacing(fake_sleep: FakeSleep) -> None:
    limiter = _limiter(fake_sleep, rate_per_s=4.0, burst=1)
    for _ in range(3):
        limiter.acquire("a")
    assert fake_sleep.delays == [0.25, 0.25]


def test_idle_time_refills_only_up_to_burst(fake_sleep: FakeSleep) -> None:
    limiter = _limiter(fake_sleep)
    limiter.acquire("a")
    limiter.acquire("a")
    fake_sleep.now += 60.0
    for _ in range(3):
        limiter.acquire("a")
    assert fake_sleep.delays == [1.0]


def test_host_groups_are_independent(fake_sleep: FakeSleep) -> None:
    limiter = _limiter(fake_sleep)
    for _ in range(2):
        limiter.acquire("a")
    for _ in range(2):
        limiter.acquire("b")
    assert fake_sleep.delays == []


def test_block_delays_only_its_group(fake_sleep: FakeSleep) -> None:
    limiter = _limiter(fake_sleep)
    limiter.block("a", 30.0)
    limiter.acquire("b")
    assert fake_sleep.delays == []
    limiter.acquire("a")
    assert fake_sleep.delays == [30.0]
    limiter.acquire("a")  # the block is over and the bucket refilled while blocked
    assert fake_sleep.delays == [30.0]


def test_block_keeps_the_longer_block(fake_sleep: FakeSleep) -> None:
    limiter = _limiter(fake_sleep)
    limiter.block("a", 30.0)
    limiter.block("a", 5.0)
    limiter.acquire("a")
    assert fake_sleep.delays == [30.0]


@pytest.mark.parametrize(("rate", "burst"), [(0.0, 2), (-1.0, 2), (1.0, 0)])
def test_invalid_configuration_is_rejected(fake_sleep: FakeSleep, rate: float, burst: int) -> None:
    with pytest.raises(ValueError, match="must be"):
        _limiter(fake_sleep, rate_per_s=rate, burst=burst)
