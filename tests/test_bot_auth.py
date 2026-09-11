"""Authorization: admin identity, callback gating, rate limiting, ownership."""
import os
import unittest

from app.telegram import auth, callbacks as cb
from app.telegram.config import BotConfig


def config(admins='', chat=''):
    os.environ['TELEGRAM_ADMIN_IDS'] = admins
    os.environ['TELEGRAM_ALERT_CHAT_ID'] = chat
    cfg = BotConfig.load(None)
    os.environ.pop('TELEGRAM_ADMIN_IDS', None)
    os.environ.pop('TELEGRAM_ALERT_CHAT_ID', None)
    return cfg


class AdminIdentityTests(unittest.TestCase):
    def test_admin_only_from_configuration(self):
        cfg = config('111,222')
        self.assertTrue(auth.is_admin(111, cfg))
        self.assertTrue(auth.is_admin('222', cfg))
        self.assertFalse(auth.is_admin(333, cfg))
        self.assertFalse(auth.is_admin(None, cfg))

    def test_private_alert_chat_owner_is_admin_for_compatibility(self):
        cfg = config('', '4242')
        self.assertTrue(auth.is_admin(4242, cfg))

    def test_group_alert_chat_grants_nobody(self):
        cfg = config('', '-100999')
        self.assertFalse(auth.is_admin(999, cfg))
        self.assertFalse(auth.is_admin(-100999, cfg))


class CallbackAuthorizationTests(unittest.TestCase):
    def test_user_cannot_reach_admin_namespace(self):
        parsed = cb.parse('admin:users')
        self.assertFalse(auth.authorize_callback(parsed, admin=False))
        self.assertEqual(auth.authorize_callback(parsed, admin=False).reason, 'admin_only')
        self.assertTrue(auth.authorize_callback(parsed, admin=True))

    def test_stale_callback_rejected(self):
        self.assertFalse(auth.authorize_callback(None, admin=True))

    def test_user_namespace_allowed(self):
        self.assertTrue(auth.authorize_callback(cb.parse('alerts:latest:1'), admin=False))


class AccountGateTests(unittest.TestCase):
    def test_banned_user_blocked_but_admin_not_locked_out(self):
        user = {'id': 1, 'status': 'BANNED'}
        self.assertFalse(auth.authorize_user(user))
        self.assertTrue(auth.authorize_user(user, admin=True))

    def test_feature_gate(self):
        cfg = config('')
        free, pro = cfg.plan('FREE'), cfg.plan('PRO')
        self.assertFalse(auth.authorize_feature({}, 'search', free))
        self.assertTrue(auth.authorize_feature({}, 'search', free, admin=True))
        self.assertTrue(auth.authorize_feature({}, 'search', pro))
        self.assertTrue(auth.authorize_feature({}, 'search', free, admin=True).allowed)
        self.assertTrue(auth.authorize_feature({}, 'search', free).upgrade)

    def test_ownership_blocks_cross_user_access(self):
        self.assertTrue(auth.owns({'id': 5}, 5))
        self.assertTrue(auth.owns({'id': 5}, '5'))
        self.assertFalse(auth.owns({'id': 5}, 6))
        self.assertFalse(auth.owns(None, 5))


class RateLimitTests(unittest.TestCase):
    def test_burst_then_throttle_then_recover(self):
        limiter = auth.RateLimiter(per_minute=60, burst=3)
        now = 1000.0
        self.assertTrue(all(limiter.allow(7, now) for _ in range(3)))
        self.assertFalse(limiter.allow(7, now))
        self.assertTrue(limiter.allow(7, now + 1.1))

    def test_users_are_independent(self):
        limiter = auth.RateLimiter(per_minute=60, burst=1)
        self.assertTrue(limiter.allow(1, 0))
        self.assertTrue(limiter.allow(2, 0))
        self.assertFalse(limiter.allow(1, 0))


if __name__ == '__main__':
    unittest.main()
