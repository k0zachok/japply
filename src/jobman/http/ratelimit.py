"""Token bucket per host group (ADR 0004, HTTP resilience).

Single-threaded: no locking. Worker threads arrive in M6 and bring their own synchronisation.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(slots=True)
class _Bucket:
    tokens: float
    updated: float
    blocked_until: float


class RateLimiter:
    def __init__(
        self,
        *,
        rate_per_s: float,
        burst: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate_per_s <= 0:
            raise ValueError(f"rate_per_s must be positive, got {rate_per_s}")
        if burst < 1:
            raise ValueError(f"burst must be at least 1, got {burst}")
        self.rate_per_s = rate_per_s
        self.burst = burst
        self._clock = clock
        self._sleep = sleep
        self._buckets: dict[str, _Bucket] = {}

    def _bucket(self, host_group: str, now: float) -> _Bucket:
        bucket = self._buckets.get(host_group)
        if bucket is None:
            bucket = _Bucket(tokens=float(self.burst), updated=now, blocked_until=now)
            self._buckets[host_group] = bucket
        return bucket

    def acquire(self, host_group: str) -> None:
        """Wait until the group is unblocked and a token is free, then take it.

        Tokens may go negative: the debt is slept off right away and repaid by later refills.
        """
        now = self._clock()
        bucket = self._bucket(host_group, now)
        if now < bucket.blocked_until:
            self._sleep(bucket.blocked_until - now)
            now = bucket.blocked_until
        bucket.tokens = min(float(self.burst), bucket.tokens + (now - bucket.updated) * self.rate_per_s)
        bucket.updated = now
        bucket.tokens -= 1.0
        if bucket.tokens < 0:
            self._sleep(-bucket.tokens / self.rate_per_s)

    def block(self, host_group: str, seconds: float) -> None:
        """No request of the group starts before now + seconds; a longer existing block is kept."""
        now = self._clock()
        bucket = self._bucket(host_group, now)
        bucket.blocked_until = max(bucket.blocked_until, now + seconds)
