"""Duplicate-click protection for callback buttons.

Telegram happily delivers the same callback twice (double tap, retry, an old
message re-opened). This is a small TTL cache of "already handled" keys so a
second identical press is acknowledged instead of executed again.

It is a UX guard, not a security control: authorization is re-checked on every
callback, and state changes are additionally guarded server-side (a decided PRO
request can never be decided twice).
"""
from __future__ import annotations

import time


class ActionGuard:
    def __init__(self, ttl_seconds=4.0, capacity=4096):
        self.ttl = float(ttl_seconds)
        self.capacity = int(capacity)
        self._seen = {}

    def _prune(self, now):
        if len(self._seen) <= self.capacity:
            dead = [k for k, ts in self._seen.items() if now-ts > self.ttl]
        else:
            dead = list(self._seen)
        for key in dead:
            self._seen.pop(key, None)

    def first_time(self, user_id, payload) -> bool:
        """True when this (user, payload) pair may run; False for a repeat."""
        now = time.monotonic()
        self._prune(now)
        key = (str(user_id), str(payload))
        last = self._seen.get(key)
        self._seen[key] = now
        return last is None or (now-last) > self.ttl
