"""Access guards: two plans, PRO data never reachable by a NORMAL callback."""
import asyncio
import unittest

from tests.support import FakeSettings, build_admin, build_service, context_for
from app.telegram import access_policy, keyboards, plans
from app.telegram.callbacks import CallbackCodec, CallbackError
from app.telegram.plans import PLAN_NORMAL, PLAN_PRO

PRO_ONLY_FEATURES = (plans.FEATURE_NEWS_ALL, plans.FEATURE_FULL_ANALYSIS,
                     plans.FEATURE_SEARCH, plans.FEATURE_WATCHLIST,
                     plans.FEATURE_CUSTOM_FILTERS, plans.FEATURE_RELATED_EVENTS,
                     plans.FEATURE_ADVANCED_INTELLIGENCE, plans.FEATURE_SOURCES,
                     plans.FEATURE_CRITICAL_ALERTS, plans.FEATURE_REALTIME)


class PlanModelTest(unittest.TestCase):
    def test_exactly_two_plans(self):
        self.assertEqual(plans.PLANS, (PLAN_NORMAL, PLAN_PRO))
        self.assertEqual(set(plans.PLAN_FEATURES), {PLAN_NORMAL, PLAN_PRO})

    def test_unknown_or_legacy_tier_names_degrade_to_normal(self):
        for value in ('FREE', 'PREMIUM', 'ELITE', 'vip', '', None, 'pro '):
            self.assertIn(plans.normalize_plan(value), (PLAN_NORMAL, PLAN_PRO))
        for value in ('FREE', 'PREMIUM', 'ELITE', 'vip', '', None):
            self.assertEqual(plans.normalize_plan(value), PLAN_NORMAL, value)

    def test_normal_has_no_pro_feature(self):
        for feature in PRO_ONLY_FEATURES:
            self.assertFalse(plans.has_feature(PLAN_NORMAL, feature), feature)
            self.assertTrue(plans.has_feature(PLAN_PRO, feature), feature)

    def test_no_third_tier_in_the_live_telegram_modules(self):
        # Scoped to the modules main.py actually wires up.
        import pathlib
        live = ['plans.py', 'access_policy.py', 'service.py', 'admin.py', 'views.py',
                'keyboards.py', 'bot.py', 'dispatcher.py', 'search_input.py',
                'pro_flow.py', 'idempotency.py']
        root = pathlib.Path(__file__).resolve().parents[1]/'app'/'telegram'
        for name in live:
            body = (root/name).read_text()
            for line in body.splitlines():
                if line.strip().startswith(('#', '*', '"""')) or 'No FREE' in line:
                    continue
                for tier in ('PREMIUM', 'ELITE'):
                    self.assertNotIn(tier, line, f'{name}: {line}')


class KeyboardTest(unittest.TestCase):
    def test_normal_dashboard_exposes_no_pro_action(self):
        rows = keyboards.dashboard(PLAN_NORMAL)
        actions = {action for row in rows for _l, action, _a in row}
        for pro_action in ('fa', 'src', 'rel', 'wl', 'intel', 'crit'):
            self.assertNotIn(pro_action, actions)
        self.assertIn('up', actions)

    def test_pro_dashboard_exposes_the_pro_surface(self):
        actions = {action for row in keyboards.dashboard(PLAN_PRO) for _l, action, _a in row}
        for pro_action in ('search', 'wl', 'intel', 'crit'):
            self.assertIn(pro_action, actions)

    def test_admin_button_only_for_admins(self):
        plain = {action for row in keyboards.dashboard(PLAN_PRO) for _l, action, _a in row}
        admin = {action for row in keyboards.dashboard(PLAN_PRO, is_admin=True)
                 for _l, action, _a in row}
        self.assertNotIn('adm', plain)
        self.assertIn('adm', admin)

    def test_event_buttons_are_plan_shaped(self):
        normal = {action for row in keyboards.event_actions(7, PLAN_NORMAL) for _l, action, _a in row}
        self.assertEqual(normal, {'up', 'menu'})
        pro = {action for row in keyboards.event_actions(7, PLAN_PRO) for _l, action, _a in row}
        self.assertTrue({'fa', 'src', 'rel'} <= pro)

    def test_every_screen_offers_a_way_home(self):
        # The dashboard itself is home, so it is not in this list.
        for rows in (keyboards.ADMIN_MENU,
                     keyboards.home_only(), keyboards.news_pager(0, True),
                     keyboards.event_actions(1, PLAN_PRO), keyboards.search_results(),
                     keyboards.locked_event(), keyboards.pro_upgrade(None)):
            actions = {action for row in rows for _l, action, _a in row}
            self.assertTrue({'menu'} & actions or {'adm'} & actions, rows)

    def test_admin_panel_has_the_seven_sections(self):
        sections = {args[0] for row in keyboards.ADMIN_MENU for _l, action, args in row
                    if action == 'adm'}
        self.assertEqual(sections, {'users', 'preq', 'models', 'live', 'alerts', 'logs',
                                    'analytics'})


class CallbackSecurityTest(unittest.TestCase):
    def setUp(self):
        self.codec = CallbackCodec('bot-token')

    def test_tampered_payload_is_rejected(self):
        data = self.codec.encode('adm', 'users', '0')
        body, signature = data.rsplit(':', 1)
        with self.assertRaises(CallbackError):
            self.codec.decode('adm:pro_on:42:'+signature)
        with self.assertRaises(CallbackError):
            self.codec.decode(body+':'+('0'*len(signature)))

    def test_payload_from_another_bot_token_is_rejected(self):
        other = CallbackCodec('different-token')
        with self.assertRaises(CallbackError):
            self.codec.decode(other.encode('adm', 'home'))

    def test_unknown_action_is_rejected(self):
        with self.assertRaises(CallbackError):
            self.codec.encode('sudo', '1')


class ServerSideAccessTest(unittest.TestCase):
    def setUp(self):
        self.service, self.db = build_service()
        self.normal = context_for(self.service, self.db, plan=PLAN_NORMAL)
        self.pro = context_for(self.service, self.db, plan=PLAN_PRO, telegram_user_id=1001)
        self.db.add_event(10, importance=1.0, priority='LOW', title='Public event')
        self.db.add_event(11, importance=9.0, priority='CRITICAL', critical=True,
                          title='Secret PRO event')

    def test_tiers_are_derived_from_the_plan(self):
        self.assertEqual(self.normal.tiers, (access_policy.TIER_PUBLIC,))
        self.assertEqual(set(self.pro.tiers), set(access_policy.TIERS))

    def test_normal_cannot_open_a_pro_event_by_id(self):
        text, allowed, detail = self.service.event_view(self.normal, 11)
        self.assertFalse(allowed)
        self.assertIsNone(detail)
        self.assertNotIn('Secret PRO event', text)
        self.assertNotIn('Secret PRO analysis body', text)
        self.assertEqual(self.db.detail_loads, [])       # payload never even loaded

    def test_pro_can_open_the_same_event(self):
        text, allowed, _detail = self.service.event_view(self.pro, 11)
        self.assertTrue(allowed)
        self.assertIn('Secret PRO event', text)

    def test_normal_full_analysis_is_refused(self):
        text = self.service.full_analysis(self.normal, 11)
        self.assertNotIn('Secret PRO analysis body', text)
        self.assertIn('PRO', text)

    def test_locked_event_is_logged(self):
        self.service.event_view(self.normal, 11)
        self.assertTrue(self.db.actions('event_locked'))

    def test_pagination_cannot_widen_visibility(self):
        for page in (0, 1, 5, 999):
            self.service.news(self.normal, page=page)
            self.assertEqual(self.db.last_feed_tiers, (access_policy.TIER_PUBLIC,))

    def test_normal_feed_never_contains_pro_rows(self):
        feed = self.service.news(self.normal)
        titles = [row.get('title') for row in feed['rows']]
        self.assertIn('Public event', titles)
        self.assertNotIn('Secret PRO event', titles)

    def test_search_is_tier_filtered_for_pro_too(self):
        self.service.run_search(self.pro, 'BTC')
        self.assertEqual(set(self.db.last_search_tiers), set(access_policy.TIERS))

    def test_every_pro_feature_is_gated_for_normal(self):
        for feature in PRO_ONLY_FEATURES:
            if feature in (plans.FEATURE_CRITICAL_ALERTS, plans.FEATURE_REALTIME):
                continue
            gate = self.service.feature_gate(self.normal, feature)
            self.assertIsNotNone(gate, feature)
            self.assertIsNone(self.service.feature_gate(self.pro, feature), feature)

    def test_admin_panel_is_admin_only(self):
        gate = self.service.admin_gate(self.normal)
        self.assertIsNotNone(gate)
        self.assertNotIn('Admin', gate.message)          # leaks nothing about the panel
        self.assertTrue(self.db.actions('admin_denied'))
        admin_ctx = context_for(self.service, self.db, admin=True)
        self.assertIsNone(self.service.admin_gate(admin_ctx))

    def test_guard_blocks_a_banned_account_first(self):
        banned = context_for(self.service, self.db, plan=PLAN_PRO, telegram_user_id=1003)
        self.db.users[banned.id]['is_banned'] = True
        banned.is_banned = True
        gate = asyncio.run(self.service.guard(banned, feature=plans.FEATURE_SEARCH))
        self.assertIsNotNone(gate)
        self.assertEqual(gate.kind, 'banned')


class AdminServiceAccessTest(unittest.TestCase):
    def setUp(self):
        self.admin, self.db = build_admin()
        self.admin_id = list(FakeSettings.telegram_admin_ids)[0]

    def test_admin_identity_comes_from_configuration_only(self):
        self.assertTrue(self.admin.is_admin(self.admin_id))
        self.assertFalse(self.admin.is_admin(4242))
        self.db.add_user(4242, plan=PLAN_PRO)
        self.assertFalse(self.admin.is_admin(4242))

    def test_every_mutation_rechecks_the_actor(self):
        user = self.db.add_user(5555)
        for action in ('pro_on', 'pro_off', 'extend', 'expire', 'ban', 'unban'):
            with self.assertRaises(PermissionError):
                self.admin.act(4242, action, user['id'])
        self.assertEqual(self.db.bot_user_by_id(user['id'])['plan'], PLAN_NORMAL)


if __name__ == '__main__':
    unittest.main()
