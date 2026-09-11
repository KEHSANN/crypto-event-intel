"""The definition of "critical" is the pipeline's. The UI only reports it.

Critical for the bot means: Alert Priority == CRITICAL, OR the heavy analysis set
is_critical = true. Nothing in the Telegram layer may add a third rule, and price
impact must never become one.
"""
import unittest

from bot_fakes import Settings

from app.telegram import access_policy, stickers
from app.telegram.dispatcher import AlertDispatcher

THRESHOLDS = access_policy.AccessThresholds.from_settings(Settings())


def detail(**over):
    base = {'event_id': 7, 'title': 'Exchange halts withdrawals', 'event_type': 'EXCHANGE_HACK',
            'importance': 8.0, 'alert_priority': 'HIGH', 'novelty': 'NEW',
            'price_impact': 'LOW', 'is_critical': False, 'has_analysis': True,
            'source_count': 3, 'article_count': 4, 'created_at': '2026-09-10T09:00:00',
            'sources': [], 'assets': {}, 'key_risks': []}
    base.update(over)
    return base


def render(priority, is_critical=False, price_impact='LOW', plan='PRO'):
    dispatcher = AlertDispatcher(Settings(), db=None, sender=None, thresholds=THRESHOLDS)
    delivery = {'plan': plan, 'priority': priority, 'kind': 'NEW', 'stickers_enabled': False}
    text, _keyboard, _sticker = dispatcher._render(
        delivery, detail(alert_priority=priority, is_critical=is_critical,
                         price_impact=price_impact))
    return text


class CriticalDefinitionTests(unittest.TestCase):
    def test_critical_priority_is_critical(self):
        self.assertIn('CRITICAL EVENT', render('CRITICAL'))
        self.assertTrue(stickers.is_critical('CRITICAL'))

    def test_heavy_is_critical_flag_is_critical(self):
        self.assertIn('CRITICAL EVENT', render('HIGH', is_critical=True))
        verdict = access_policy.classify_pipeline_output(
            heavy={'is_critical': True, 'event_importance': 6.0},
            alert={'priority': 'NORMAL'}, thresholds=THRESHOLDS)
        self.assertTrue(verdict.is_critical)

    def test_price_impact_alone_is_never_critical(self):
        for impact in ('EXTREME', 'HIGH', 'MEDIUM'):
            self.assertNotIn('CRITICAL EVENT', render('NORMAL', price_impact=impact))
        verdict = access_policy.classify(importance=3.0, alert_priority='LOW',
                                        is_critical=False, price_impact='EXTREME',
                                        thresholds=THRESHOLDS)
        self.assertFalse(verdict.is_critical)
        self.assertEqual(verdict.tier, access_policy.TIER_PUBLIC)

    def test_high_priority_alone_is_not_critical(self):
        self.assertNotIn('CRITICAL EVENT', render('HIGH'))

    def test_normal_users_only_receive_critical_pushes(self):
        high = access_policy.classify(importance=8.0, alert_priority='HIGH',
                                      thresholds=THRESHOLDS)
        critical = access_policy.classify(importance=8.0, alert_priority='CRITICAL',
                                         thresholds=THRESHOLDS)
        # Product default keeps NORMAL out of pushes entirely.
        self.assertFalse(access_policy.should_push('NORMAL', high, THRESHOLDS))
        self.assertFalse(access_policy.should_push('NORMAL', critical, THRESHOLDS))
        self.assertTrue(access_policy.should_push('PRO', critical, THRESHOLDS))

    def test_configured_thresholds_are_untouched(self):
        settings = Settings()
        self.assertEqual(settings.critical_min_importance, 5.0)
        self.assertEqual(settings.alert_min_priority, 'NORMAL')
        self.assertEqual(settings.bot_critical_alert_min_priority, 'CRITICAL')
        self.assertEqual(THRESHOLDS.critical_alert_min_priority, 'CRITICAL')


class SeparateConceptsTests(unittest.TestCase):
    def test_low_price_impact_can_still_be_pro_only(self):
        verdict = access_policy.classify(importance=8.0, alert_priority='HIGH',
                                        price_impact='LOW', thresholds=THRESHOLDS)
        self.assertEqual(verdict.tier, access_policy.TIER_PRO_ONLY)
        self.assertEqual(verdict.price_impact, 'LOW')

    def test_tiers_per_plan_are_unchanged(self):
        self.assertEqual(access_policy.visible_tiers('NORMAL'), ('PUBLIC',))
        self.assertEqual(access_policy.visible_tiers('PRO'), ('PUBLIC', 'PRO_ONLY'))

    def test_importance_and_priority_are_independent_gates(self):
        by_importance = access_policy.classify(importance=9.0, alert_priority='LOW',
                                              thresholds=THRESHOLDS)
        by_priority = access_policy.classify(importance=1.0, alert_priority='CRITICAL',
                                            thresholds=THRESHOLDS)
        self.assertEqual(by_importance.tier, access_policy.TIER_PRO_ONLY)
        self.assertEqual(by_priority.tier, access_policy.TIER_PRO_ONLY)


if __name__ == '__main__':
    unittest.main()
