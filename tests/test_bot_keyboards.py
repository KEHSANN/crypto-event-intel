"""Keyboard layouts: every button parses, and locks follow entitlements."""
import unittest

from app.telegram import callbacks as cb, keyboards as kb
from app.telegram.config import BotConfig
from app.telegram.formatters import paginate

CFG = BotConfig.load(None)


def all_buttons(rows):
    return [item for row in rows for item in row if item]


def assert_parseable(case, rows):
    for item in all_buttons(rows):
        if item.get('url'):
            continue
        parsed = cb.parse(item['cb'])
        case.assertIsNotNone(parsed, item)
        case.assertLessEqual(len(item['cb'].encode()), cb.MAX_BYTES)


class MainMenuTests(unittest.TestCase):
    def test_menu_is_valid_and_admin_only_for_admins(self):
        rows = kb.main_menu(CFG.plan('PRO'))
        assert_parseable(self, rows)
        labels = [b['text'] for b in all_buttons(rows)]
        self.assertNotIn('🛡️ Admin Panel', labels)
        admin_rows = kb.main_menu(CFG.plan('PRO'), admin=True)
        self.assertIn('🛡️ Admin Panel', [b['text'] for b in all_buttons(admin_rows)])
        self.assertTrue(any(b['cb'] == 'admin:home' for b in all_buttons(admin_rows)))

    def test_free_plan_shows_locks(self):
        labels = [b['text'] for b in all_buttons(kb.main_menu(CFG.plan('FREE')))]
        self.assertTrue(any(label.startswith(kb.LOCK) for label in labels))
        elite = [b['text'] for b in all_buttons(kb.main_menu(CFG.plan('ELITE')))]
        self.assertFalse(any(label.startswith(kb.LOCK) for label in elite))


class NavigationTests(unittest.TestCase):
    def test_pager_arrows_follow_bounds(self):
        first = kb.pager(cb.NS_ALERTS, 'latest', paginate(20, 1, 5))
        self.assertEqual([b['text'] for b in first][0], '· 1/4 ·')
        middle = kb.pager(cb.NS_ALERTS, 'latest', paginate(20, 2, 5))
        self.assertEqual([b['text'] for b in middle], ['◀', '· 2/4 ·', '▶'])
        last = kb.pager(cb.NS_ALERTS, 'latest', paginate(20, 4, 5))
        self.assertEqual([b['text'] for b in last][-1], '· 4/4 ·')

    def test_event_actions_and_alert_buttons(self):
        rows = kb.event_actions(88, CFG.plan('ELITE'), watching=True)
        assert_parseable(self, rows)
        self.assertIn('event:unwatch:88', [b['cb'] for b in all_buttons(rows)])
        alert_rows = kb.alert_message(88, CFG.plan('PRO'))
        assert_parseable(self, alert_rows)
        self.assertIsNone(kb.alert_message(None, CFG.plan('PRO'), has_event=False))

    def test_settings_toggles_carry_codes(self):
        user = {'preferred_assets': ['BTC'], 'preferred_event_types': [], 'regions': [],
                'min_priority': 'HIGH', 'language': 'en', 'alerts_enabled': True}
        for rows in (kb.settings_menu(user, CFG.plan('ELITE')), kb.settings_assets(user),
                     kb.settings_types(user), kb.settings_priority(user),
                     kb.settings_language(user), kb.settings_regions(user)):
            assert_parseable(self, rows)
        selected = [b['text'] for b in all_buttons(kb.settings_assets(user)) if b['text'].startswith('✅')]
        self.assertEqual(len(selected), 1)

    def test_watchlist_delete_buttons_are_scoped_to_ids(self):
        rows = kb.watchlist([{'id': 3, 'value': 'BTC'}])
        assert_parseable(self, rows)
        self.assertIn('watch:del:3', [b['cb'] for b in all_buttons(rows)])


class AdminKeyboardTests(unittest.TestCase):
    def test_every_admin_button_is_namespaced_admin(self):
        info = paginate(30, 2, 8)
        layouts = [kb.admin_home(), kb.admin_users(),
                   kb.admin_user_list([{'id': 1, 'plan': 'PRO', 'first_name': 'A'}], info, 'all'),
                   kb.admin_user(1), kb.admin_user_plan(1, list(CFG.plans.values())),
                   kb.admin_user_extend(1), kb.admin_paid(info), kb.admin_models(),
                   kb.admin_logs(info, 'errors'), kb.admin_live(),
                   kb.admin_events([{'id': 5}], info), kb.admin_event(5), kb.admin_alerts(),
                   kb.admin_simple()]
        for rows in layouts:
            assert_parseable(self, rows)
            for item in all_buttons(rows):
                parsed = cb.parse(item['cb'])
                self.assertIn(parsed.ns, {cb.NS_ADMIN, cb.NS_DASHBOARD, cb.NS_EVENT, cb.NS_NOOP})


if __name__ == '__main__':
    unittest.main()
