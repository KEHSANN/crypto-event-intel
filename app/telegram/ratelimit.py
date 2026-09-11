"""In-process token bucket. Cheap protection against command floods.

Server-side only: the limit is enforced before any handler touches the DB, and
the clock is injectable so tests never sleep.
"""
from __future__ import annotations

import time
from collections import OrderedDict


class RateLimiter:
    def __init__(self, per_minute=20, burst=None, clock=time.monotonic, max_tracked=20000):
        self.rate = max(1, int(per_minute))/60.0
        self.burst = float(burst or max(3, int(per_minute)))
        self.clock = clock
        self.max_tracked = max_tracked
        self._buckets = OrderedDict()

    def allow(self, key, cost=1.0) -> bool:
        now = self.clock()
        tokens, stamp = self._buckets.pop(key, (self.burst, now))
        tokens = min(self.burst, tokens+(now-stamp)*self.rate)
        allowed = tokens >= cost
        if allowed:
            tokens -= cost
        self._buckets[key] = (tokens, now)
        while len(self._buckets) > self.max_tracked:
            self._buckets.popitem(last=False)
        return allowed

    def retry_after(self, key) -> int:
        tokens, stamp = self._buckets.get(key, (self.burst, self.clock()))
        deficit = max(0.0, 1.0-tokens)
        return int(deficit/self.rate)+1 if deficit else 0
