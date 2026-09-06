import logging
import threading
import time
from dataclasses import dataclass, field
from typing import List, Optional

log = logging.getLogger(__name__)


class KeyExhausted(Exception):
    """همه کلیدهای یک provider در حالت cooldown/disabled هستند."""


@dataclass
class KeyStatus:
    index: int
    key: str
    failures: int = 0
    cooldown_until: float = 0.0
    disabled_until: float = 0.0
    total_ok: int = 0
    total_fail: int = 0
    last_error: str = ""

    @property
    def masked(self) -> str:
        return f"{self.key[:4]}...{self.key[-4:]}" if len(self.key) > 10 else "***"

    def is_available(self, now: Optional[float] = None) -> bool:
        now = now or time.time()
        return self.cooldown_until <= now and self.disabled_until <= now


@dataclass
class KeyPool:
    provider: str
    keys: List[str]
    base_cooldown: float = 30.0
    max_cooldown: float = 900.0
    auth_disable: float = 3600.0
    _states: List[KeyStatus] = field(default_factory=list, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def __post_init__(self) -> None:
        self._states = [KeyStatus(i + 1, k) for i, k in enumerate(self.keys)]

    def __len__(self) -> int:
        return len(self._states)

    def available(self) -> List[KeyStatus]:
        """کلیدهای سالم به ترتیب اولویت. همیشه از KEY_1 شروع می‌شود."""
        now = time.time()
        with self._lock:
            return [s for s in self._states if s.is_available(now)]

    def seconds_until_next_available(self) -> float:
        now = time.time()
        with self._lock:
            if any(s.is_available(now) for s in self._states):
                return 0.0
            waits = [max(s.cooldown_until, s.disabled_until) - now for s in self._states]
            return max(0.0, min(waits)) if waits else float("inf")

    def mark_success(self, ks: KeyStatus) -> None:
        with self._lock:
            ks.failures = 0
            ks.cooldown_until = 0.0
            ks.total_ok += 1

    def mark_failure(self, ks: KeyStatus, status_code: Optional[int], error: str = "") -> None:
        now = time.time()
        with self._lock:
            ks.failures += 1
            ks.total_fail += 1
            ks.last_error = f"{status_code}: {error[:120]}"
            if status_code in (401, 403):
                ks.disabled_until = now + self.auth_disable
                reason = f"disabled {int(self.auth_disable)}s (auth)"
            elif status_code == 429:
                cd = min(self.base_cooldown * (2 ** (ks.failures - 1)), self.max_cooldown)
                ks.cooldown_until = now + cd
                reason = f"cooldown {int(cd)}s (rate limit)"
            elif status_code is None or status_code >= 500:
                cd = min(self.base_cooldown * ks.failures, self.max_cooldown)
                ks.cooldown_until = now + cd
                reason = f"cooldown {int(cd)}s (server/network)"
            else:
                reason = "no cooldown (request error)"
        log.warning("[%s] key#%d %s failed -> %s | %s", self.provider, ks.index, ks.masked, reason, error[:150])

    def snapshot(self) -> List[dict]:
        now = time.time()
        with self._lock:
            return [{
                "index": s.index, "key": s.masked, "available": s.is_available(now),
                "failures": s.failures, "ok": s.total_ok, "fail": s.total_fail,
                "cooldown_s": max(0, int(max(s.cooldown_until, s.disabled_until) - now)),
                "last_error": s.last_error,
            } for s in self._states]
