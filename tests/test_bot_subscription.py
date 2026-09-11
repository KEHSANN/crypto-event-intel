"""Subscription state, entitlements and per-user alert routing."""
import unittest
from datetime import datetime, timedelta

from app.telegram import subscription as sub
from app.telegram.config import BotConfig

NOW = datetime(2026, 9, 9, 12, 0, 0)


def cfg():
    return BotConfig.load(None)


def user(**kw):
    base = {'id': 1, 'telegram_user_id': 10, 'status': 'ACTIVE', 'plan': 'PRO',
            'alerts_enabled': True, 'preferred_assets': [], 'preferred_event_types': [],
            'min_priority': '', 'subscription_expires_at': NOW + timedelta(days=5)}
    base.update(kw)
    return base


def meta(**kw):
    base = {'priority': 'HIGH', 'event_type': 'EXCHANGE_HACK', 'assets': ['BTC'],
            'importance': 8.0, 'event_id': 88}
    base.update(kw)
    return base


class StateTests(unittest.TestCase):
    def test_active_paid_plan(self):
        state = sub.subscription_state(user(), NOW)
        self.assertEqual(state.status, 'ACTIVE')
        self.assertTrue(state.active)
        self.assertEqual(state.days_left, 5)

    def test_expired_paid_plan(self):
        state = sub.subscription_state(user(subscription_expires_at=NOW - timedelta(days=1)), NOW)
        self.assertEqual(state.status, 'EXPIRED')
        self.assertFalse(state.active)

    def test_free_is_always_active(self):
        state = sub.subscription_state(user(plan='FREE', subscription_expires_at=None), NOW)
        self.assertEqual(state.status, 'ACTIVE')

    def test_expired_user_falls_back_to_free_limits(self):
        plan = sub.effective_plan(user(subscription_expires_at=NOW - timedelta(days=1)), cfg(), NOW)
        self.assertEqual(plan.code, 'FREE')

    def test_iso_string_dates_supported(self):
        state = sub.subscription_state(user(subscription_expires_at='2026-09-20T00:00:00'), NOW)
        self.assertTrue(state.active)


class GroupingTests(unittest.TestCase):
    def test_asset_groups(self):
        self.assertEqual(sub.asset_group('btc'), 'BTC')
        self.assertEqual(sub.asset_group('USDT'), 'STABLES')
        self.assertEqual(sub.asset_group('SOL'), 'OTHER')

    def test_event_groups(self):
        self.assertEqual(sub.event_group('EXCHANGE_HACK'), 'SECURITY')
        self.assertEqual(sub.event_group('ETF_FLOWS'), 'ETF')
        self.assertEqual(sub.event_group('WHALE_MOVEMENT'), 'OTHER')

    def test_empty_preference_matches_everything(self):
        self.assertTrue(sub.asset_matches([], ['SOL']))
        self.assertTrue(sub.type_matches([], 'MACRO'))

    def test_unknown_exposure_is_never_filtered_out(self):
        self.assertTrue(sub.asset_matches(['BTC'], []))


class RoutingTests(unittest.TestCase):
    def route(self, u=None, m=None, **kw):
        return sub.route_alert(u or user(), m or meta(), cfg(), now=NOW, **kw)

    def test_pro_user_gets_realtime(self):
        routing = self.route()
        self.assertTrue(routing.deliver)
        self.assertEqual(routing.delay_minutes, 0)

    def test_free_user_is_delayed(self):
        routing = self.route(user(plan='FREE', subscription_expires_at=None))
        self.assertTrue(routing.deliver)
        self.assertEqual(routing.delay_minutes, 30)
        self.assertIn('delayed', routing.tags)

    def test_free_user_below_plan_floor_is_dropped(self):
        routing = self.route(user(plan='FREE', subscription_expires_at=None),
                             meta(priority='NORMAL'))
        self.assertFalse(routing.deliver)
        self.assertTrue(routing.reason.startswith('below_min_priority'))

    def test_critical_bypasses_free_delay_only_with_entitlement(self):
        free = self.route(user(plan='FREE', subscription_expires_at=None), meta(priority='CRITICAL'))
        self.assertEqual(free.delay_minutes, 30)
        elite = self.route(user(plan='ELITE'), meta(priority='CRITICAL'))
        self.assertEqual(elite.delay_minutes, 0)

    def test_alerts_switch_off_stops_everything(self):
        self.assertFalse(self.route(user(alerts_enabled=False)).deliver)
        self.assertFalse(self.route(user(alerts_enabled=False), watch_hit=True).deliver)

    def test_banned_and_blocked_never_receive(self):
        self.assertFalse(self.route(user(status='BANNED')).deliver)
        self.assertFalse(self.route(user(status='BLOCKED')).deliver)

    def test_user_priority_preference_is_stricter_than_plan(self):
        routing = self.route(user(min_priority='CRITICAL'), meta(priority='HIGH'))
        self.assertFalse(routing.deliver)

    def test_user_cannot_loosen_plan_floor(self):
        routing = self.route(user(plan='FREE', subscription_expires_at=None,
                                 min_priority='LOW'), meta(priority='NORMAL'))
        self.assertFalse(routing.deliver)

    def test_asset_and_type_filters(self):
        self.assertFalse(self.route(user(preferred_assets=['ETH'])).deliver)
        self.assertTrue(self.route(user(preferred_assets=['BTC'])).deliver)
        self.assertFalse(self.route(user(preferred_event_types=['ETF'])).deliver)
        self.assertTrue(self.route(user(preferred_event_types=['SECURITY'])).deliver)

    def test_daily_cap_applies_to_free_plan(self):
        free = user(plan='FREE', subscription_expires_at=None)
        self.assertFalse(self.route(free, sent_today=5).deliver)
        self.assertTrue(self.route(free, sent_today=4).deliver)

    def test_pro_has_no_cap(self):
        self.assertTrue(self.route(sent_today=9999).deliver)

    def test_watchlist_hit_bypasses_filters_not_the_switch(self):
        filtered = user(preferred_assets=['ETH'], preferred_event_types=['ETF'],
                        min_priority='CRITICAL')
        self.assertFalse(self.route(filtered, meta(priority='NORMAL')).deliver)
        routing = self.route(filtered, meta(priority='NORMAL'), watch_hit=True)
        self.assertTrue(routing.deliver)
        self.assertEqual(routing.kind, sub.KIND_WATCHLIST)

    def test_due_at_respects_delay(self):
        self.assertEqual(sub.due_at(NOW, 30), NOW + timedelta(minutes=30))
        self.assertEqual(sub.due_at(NOW, 0), NOW)

    def test_badges(self):
        self.assertIn('PRO', sub.plan_badge(cfg().plan('PRO'), sub.subscription_state(user(), NOW)))
        expired = sub.subscription_state(user(subscription_expires_at=NOW - timedelta(days=2)), NOW)
        self.assertIn('EXPIRED', sub.plan_badge(cfg().plan('PRO'), expired))


if __name__ == '__main__':
    unittest.main()
