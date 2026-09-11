"""Presentation guarantees: safe HTML, no internals leaked, no duplicate actions."""
import unittest

from tests.support import build_admin, build_service, context_for
from app.telegram import idempotency, views
from app.telegram.plans import PLAN_NORMAL, PLAN_PRO


class EscapingTest(unittest.TestCase):
    def setUp(self):
        self.admin, self.db = build_admin()
        self.user = self.db.add_user(777, username='<b>evil</b>')
        self.db.set_pro_config(actor=999, price='10', wallet='<script>x</script>')

    def test_hostile_username_is_escaped_on_the_admin_card(self):
        request = self.db.create_pro_request(self.user['id'])
        self.db.attach_pro_payment(self.user['id'], screenshot='f',
                                   tx_hash='0xabcdef1234567890')
        self.db.submit_pro_request(self.user['id'])
        text, _keyboard, _data = self.admin.pro_request_card(request['id'])
        self.assertNotIn('<b>evil</b>', text)
        self.assertIn('&lt;b&gt;evil&lt;/b&gt;', text)

    def test_hostile_wallet_is_escaped_on_the_upgrade_screen(self):
        text = views.pro_upgrade(self.db.pro_config())
        self.assertNotIn('<script>', text)
        self.assertIn('&lt;script&gt;', text)

    def test_search_query_is_escaped_in_results(self):
        text = views.search_results('<img src=x>', {'events': [], 'assets': [],
                                                    'news': [], 'sources': []})
        self.assertNotIn('<img', text)
        self.assertIn('&lt;img', text)

    def test_search_syntax_is_shown_as_escaped_entities(self):
        for text in (views.search_screen(), views.search_locked()):
            self.assertIn('&lt;', text)
            self.assertNotIn('<your query>', text)


class NoInternalsTest(unittest.TestCase):
    def setUp(self):
        self.service, self.db = build_service()
        self.normal = context_for(self.service, self.db, plan=PLAN_NORMAL)

    def test_denied_message_is_short_and_user_friendly(self):
        text = views.denied('Search across news, events, assets and sources is PRO.')
        self.assertLess(len(text.splitlines()), 8)
        for forbidden in ('Traceback', 'sqlite', 'sqlalchemy', 'Exception', 'SELECT'):
            self.assertNotIn(forbidden, text)

    def test_missing_event_answer_reveals_nothing(self):
        text, allowed, detail = self.service.event_view(self.normal, 4242)
        self.assertFalse(allowed)
        self.assertIsNone(detail)
        self.assertEqual(text, '❓ Event not found.')

    def test_chat_nudge_points_at_navigation(self):
        text = views.chat_nudge()
        self.assertIn('/start', text)
        self.assertIn('/search', text)

    def test_dashboard_labels_are_consistent_per_plan(self):
        pro = context_for(self.service, self.db, plan=PLAN_PRO, telegram_user_id=1234)
        self.assertIn('NORMAL', views.dashboard(self.normal))
        self.assertIn('PRO', views.dashboard(pro))
        self.assertNotIn('FREE', views.dashboard(self.normal))


class DuplicateActionTest(unittest.TestCase):
    def test_identical_callback_runs_once(self):
        guard = idempotency.ActionGuard(ttl_seconds=60)
        self.assertTrue(guard.first_time(1, 'adm:papr:5:sig'))
        self.assertFalse(guard.first_time(1, 'adm:papr:5:sig'))
        self.assertTrue(guard.first_time(2, 'adm:papr:5:sig'))
        self.assertTrue(guard.first_time(1, 'adm:prej:5:sig'))

    def test_expired_entries_are_allowed_again(self):
        guard = idempotency.ActionGuard(ttl_seconds=0)
        self.assertTrue(guard.first_time(1, 'menu:sig'))
        self.assertTrue(guard.first_time(1, 'menu:sig'))


if __name__ == '__main__':
    unittest.main()
