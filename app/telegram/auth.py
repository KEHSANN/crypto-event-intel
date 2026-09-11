"""Authorization and rate limiting for the bot. Pure logic, no I/O.

Two independent gates:
  * identity  - admin status comes from BotConfig (env), never from callback data,
  * access    - subscription/plan entitlements for user-facing features.
"""
import time
from dataclasses import dataclass, field
from typing import Dict

from . import callbacks

STATUS_ACTIVE = 'ACTIVE'
STATUS_BANNED = 'BANNED'
STATUS_BLOCKED = 'BLOCKED'      # user blocked the bot in Telegram


@dataclass(frozen=True)
class Access:
    allowed: bool
    reason: str = ''
    upgrade: bool = False       # deny caused by plan, not by identity

    def __bool__(self):
        return self.allowed


ALLOW = Access(True)


def is_admin(telegram_user_id, config):
    """Single server-side source of truth for admin identity."""
    return bool(config) and config.is_admin(telegram_user_id)


def authorize_callback(cb, *, admin):
    """Reject admin namespaces for non-admins before any handler runs."""
    if cb is None:
        return Access(False, 'stale')
    if callbacks.is_admin_namespace(cb.ns) and not admin:
        return Access(False, 'admin_only')
    if cb.ns not in callbacks.KNOWN_NAMESPACES:
        return Access(False, 'unknown')
    return ALLOW


def authorize_user(user, *, admin=False):
    """Account level gate. Admins are never locked out by their own account row."""
    if user is None:
        return Access(False, 'unknown_user')
    status = str(user.get('status') or STATUS_ACTIVE).upper()
    if status == STATUS_BANNED and not admin:
        return Access(False, 'banned')
    return ALLOW


def authorize_feature(user, feature, plan_spec, *, admin=False):
    """Plan entitlement gate for a user-facing feature."""
    if admin:
        return ALLOW
    if plan_spec is None:
        return Access(False, 'no_plan', upgrade=True)
    if plan_spec.has(feature):
        return ALLOW
    return Access(False, feature, upgrade=True)


def owns(user, owner_id):
    """Prevent one user reading another user's private rows."""
    if user is None or owner_id is None:
        return False
    try:
        return int(user.get('id')) == int(owner_id)
    except (TypeError, ValueError):
        return False


@dataclass
class RateLimiter:
    """Token bucket per Telegram user id. Cheap, in-memory, self-pruning."""
    per_minute: int = 30
    burst: int = 12
    _buckets: Dict[int, list] = field(default_factory=dict)

    def allow(self, key, now=None):
        now = time.monotonic() if now is None else now
        rate = max(0.1, self.per_minute / 60.0)
        tokens, stamp = self._buckets.get(key, (float(self.burst), now))
        tokens = min(float(self.burst), tokens + (now - stamp) * rate)
        if tokens < 1.0:
            self._buckets[key] = (tokens, now)
            return False
        self._buckets[key] = (tokens - 1.0, now)
        if len(self._buckets) > 5000:
            self._prune(now)
        return True

    def _prune(self, now):
        for key, (tokens, stamp) in list(self._buckets.items()):
            if now - stamp > 600:
                self._buckets.pop(key, None)
