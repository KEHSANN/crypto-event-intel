"""Handler wiring: which message shapes reach the search backend, and who may act."""
import asyncio
import unittest
from unittest import mock

from tests import telegram_stubs
from tests.support import FakeBotDb, FakeSettings

telegram_stubs.ensure_telegram_module()

from tests.telegram_stubs import FakeContext, FakePhoto, FakeUpdate     # noqa: E402
from app.telegram import pro_flow                                      # noqa: E402
from app.telegram.plans import PLAN_NORMAL, PLAN_PRO                   # noqa: E402

NORMAL_ID = 5001
PRO_ID = 5002
ADMIN_ID = list(FakeSettings.telegram_admin_ids)[0]


def build_bot(db=None):
    from app.telegram.bot import TelegramBot
    settings = FakeSettings()
    db = db or FakeBotDb(settings)
    with mock.patch('app.telegram.bot.Application') as application, \
            mock.patch('app.telegram.bot.AlertDispatcher'), \
            mock.patch('app.telegram.bot.MembershipChecker'):
        application.builder.return_value.token.return_value.build.return_value = mock.MagicMock()
        bot = TelegramBot(settings, db, router=None)
    return bot, db


def run(coro):
    return asyncio.run(coro)


class TextRoutingTest(unittest.TestCase):
    def setUp(self):
        self.bot, self.db = build_bot()
        self.db.add_user(NORMAL_ID, plan=PLAN_NORMAL)
        self.db.add_user(PRO_ID, plan=PLAN_PRO)

    def test_bracketed_message_from_pro_searches(self):
        update = FakeUpdate(PRO_ID, text='<BTC>')
        run(self.bot.on_text(update, FakeContext()))
        self.assertEqual(self.db.searches, ['BTC'])
        self.assertIn('Results for', update.last)

    def test_plain_message_never_searches(self):
        for text in ['BTC', 'hello', 'show bitcoin news', 'what happened today']:
            update = FakeUpdate(PRO_ID, text=text)
            run(self.bot.on_text(update, FakeContext()))
            self.assertIn('buttons', update.last)
        self.assertEqual(self.db.searches, [])

    def test_malformed_message_never_searches(self):
        for text in ['<>', '<BTC', '>BTC>', '<<BTC>>']:
            update = FakeUpdate(PRO_ID, text=text)
            run(self.bot.on_text(update, FakeContext()))
            self.assertIn('Search syntax', update.last)
        self.assertEqual(self.db.searches, [])

    def test_normal_user_gets_the_upsell_instead_of_results(self):
        update = FakeUpdate(NORMAL_ID, text='<BTC>')
        run(self.bot.on_text(update, FakeContext()))
        self.assertIn('PRO', update.last)
        self.assertEqual(self.db.searches, [])

    def test_slash_search_shows_the_screen_even_with_arguments(self):
        update = FakeUpdate(PRO_ID, text='/search BTC')
        run(self.bot.cmd_search(update, FakeContext(args=['BTC'])))
        self.assertIn('NEUROPULSE SEARCH', update.last)
        self.assertEqual(self.db.searches, [])

    def test_search_callback_shows_the_screen(self):
        data = self.bot.codec.encode('search')
        update = FakeUpdate(PRO_ID, callback_data=data)
        run(self.bot.on_callback(update, FakeContext()))
        self.assertIn('NEUROPULSE SEARCH', update.last)
        self.assertEqual(self.db.searches, [])


class ProRequestHandlerTest(unittest.TestCase):
    def setUp(self):
        self.bot, self.db = build_bot()
        self.db.add_user(NORMAL_ID, plan=PLAN_NORMAL)
        self.db.set_pro_config(actor=ADMIN_ID, price='49', currency='USDT',
                               wallet='TWallet', duration_days='30')
        self.sent = []

        async def fake_push(chat_id, text, keyboard=None, sticker=None):
            self.sent.append((chat_id, text))
            return True

        async def fake_push_photo(chat_id, photo, caption='', keyboard=None):
            self.sent.append((chat_id, caption))
            return True

        self.bot.push = fake_push
        self.bot.push_photo = fake_push_photo

    def _user_id(self):
        return self.db.find_bot_user(NORMAL_ID)['id']

    def test_upgrade_screen_reads_admin_settings(self):
        update = FakeUpdate(NORMAL_ID)
        run(self.bot.cmd_upgrade(update, FakeContext()))
        self.assertIn('TWallet', update.last)
        self.assertIn('49', update.last)

    def test_photo_is_accepted_only_as_payment_proof(self):
        update = FakeUpdate(NORMAL_ID, photo=[FakePhoto('file-xyz')])
        run(self.bot.on_photo(update, FakeContext()))
        self.assertIn('buttons', update.last)            # no open request yet

        run(self.bot._on_pro(FakeUpdate(NORMAL_ID, callback_data=None), 'start'))
        update = FakeUpdate(NORMAL_ID, photo=[FakePhoto('file-xyz')])
        run(self.bot.on_photo(update, FakeContext()))
        self.assertIn('Screenshot received', update.last)
        self.assertEqual(self.db.open_pro_request(self._user_id())['screenshot'], 'file-xyz')

    def test_transaction_hash_typed_as_text_is_stored_not_searched(self):
        run(self.bot._on_pro(FakeUpdate(NORMAL_ID), 'start'))
        update = FakeUpdate(NORMAL_ID, text='0xabcdef1234567890')
        run(self.bot.on_text(update, FakeContext()))
        self.assertIn('Transaction hash received', update.last)
        self.assertEqual(self.db.searches, [])

    def test_submitting_pages_every_admin(self):
        run(self.bot._on_pro(FakeUpdate(NORMAL_ID), 'start'))
        run(self.bot.on_photo(FakeUpdate(NORMAL_ID, photo=[FakePhoto('file-1')]),
                              FakeContext()))
        run(self.bot.on_text(FakeUpdate(NORMAL_ID, text='0xabcdef1234567890'), FakeContext()))
        update = FakeUpdate(NORMAL_ID)
        run(self.bot._on_pro(update, 'submit'))
        self.assertIn('Payment submitted', update.last)
        self.assertEqual([chat for chat, _text in self.sent], [ADMIN_ID])
        self.assertIn('PRO Request', self.sent[0][1])

    def test_admin_approval_activates_pro_and_notifies_the_user(self):
        run(self.bot._on_pro(FakeUpdate(NORMAL_ID), 'start'))
        run(self.bot.on_photo(FakeUpdate(NORMAL_ID, photo=[FakePhoto('file-1')]),
                              FakeContext()))
        run(self.bot.on_text(FakeUpdate(NORMAL_ID, text='0xabcdef1234567890'), FakeContext()))
        run(self.bot._on_pro(FakeUpdate(NORMAL_ID), 'submit'))
        request_id = self.db.list_pro_requests(pro_flow.STATUS_SUBMITTED)[0]['id']
        self.sent.clear()
        data = self.bot.codec.encode('adm', 'papr', str(request_id))
        update = FakeUpdate(ADMIN_ID, callback_data=data)
        run(self.bot.on_callback(update, FakeContext()))
        self.assertIn('PRO activated', update.last)
        self.assertEqual(self.db.bot_user_by_id(self._user_id())['plan'], PLAN_PRO)
        self.assertEqual([chat for chat, _t in self.sent], [NORMAL_ID])
        self.assertIn('PRO activated', self.sent[0][1])

    def test_second_approval_tap_is_ignored(self):
        run(self.bot._on_pro(FakeUpdate(NORMAL_ID), 'start'))
        run(self.bot.on_photo(FakeUpdate(NORMAL_ID, photo=[FakePhoto('file-1')]),
                              FakeContext()))
        run(self.bot.on_text(FakeUpdate(NORMAL_ID, text='0xabcdef1234567890'), FakeContext()))
        run(self.bot._on_pro(FakeUpdate(NORMAL_ID), 'submit'))
        request_id = self.db.list_pro_requests(pro_flow.STATUS_SUBMITTED)[0]['id']
        data = self.bot.codec.encode('adm', 'papr', str(request_id))
        run(self.bot.on_callback(FakeUpdate(ADMIN_ID, callback_data=data), FakeContext()))
        second = FakeUpdate(ADMIN_ID, callback_data=data)
        run(self.bot.on_callback(second, FakeContext()))
        self.assertEqual(len(self.db.plan_writes), 1)

    def test_rejection_keeps_the_user_normal(self):
        run(self.bot._on_pro(FakeUpdate(NORMAL_ID), 'start'))
        run(self.bot.on_photo(FakeUpdate(NORMAL_ID, photo=[FakePhoto('file-1')]),
                              FakeContext()))
        run(self.bot.on_text(FakeUpdate(NORMAL_ID, text='0xabcdef1234567890'), FakeContext()))
        run(self.bot._on_pro(FakeUpdate(NORMAL_ID), 'submit'))
        request_id = self.db.list_pro_requests(pro_flow.STATUS_SUBMITTED)[0]['id']
        self.sent.clear()
        data = self.bot.codec.encode('adm', 'prej', str(request_id))
        update = FakeUpdate(ADMIN_ID, callback_data=data)
        run(self.bot.on_callback(update, FakeContext()))
        self.assertIn('rejected', update.last.lower())
        self.assertEqual(self.db.bot_user_by_id(self._user_id())['plan'], PLAN_NORMAL)
        self.assertEqual(self.db.plan_writes, [])


class AdminOnlyTest(unittest.TestCase):
    def setUp(self):
        self.bot, self.db = build_bot()
        self.db.add_user(NORMAL_ID, plan=PLAN_NORMAL)
        self.db.add_user(PRO_ID, plan=PLAN_PRO)

    def test_admin_panel_callback_is_refused_for_non_admins(self):
        data = self.bot.codec.encode('adm', 'users', '0')
        for user_id in (NORMAL_ID, PRO_ID):
            update = FakeUpdate(user_id, callback_data=data)
            run(self.bot.on_callback(update, FakeContext()))
            self.assertIn('Unknown command', update.last)
        self.assertTrue(self.db.actions('admin_denied'))

    def test_admin_panel_command_is_refused_for_non_admins(self):
        update = FakeUpdate(PRO_ID)
        run(self.bot.cmd_admin(update, FakeContext()))
        self.assertIn('Unknown command', update.last)

    def test_admin_sees_the_panel(self):
        update = FakeUpdate(ADMIN_ID)
        run(self.bot.cmd_admin(update, FakeContext()))
        self.assertIn('Admin Panel', update.last)

    def test_plan_change_callback_from_a_non_admin_changes_nothing(self):
        target = self.db.find_bot_user(NORMAL_ID)['id']
        data = self.bot.codec.encode('adm', 'pro_on', str(target))
        update = FakeUpdate(PRO_ID, callback_data=data)
        run(self.bot.on_callback(update, FakeContext()))
        self.assertEqual(self.db.bot_user_by_id(target)['plan'], PLAN_NORMAL)
        self.assertEqual(self.db.plan_writes, [])

    def test_forged_callback_is_never_executed(self):
        update = FakeUpdate(NORMAL_ID, callback_data='adm:pro_on:1:deadbeef00')
        run(self.bot.on_callback(update, FakeContext()))
        self.assertEqual(self.db.plan_writes, [])
        self.assertIn('no longer valid', (update.callback_query.answers or [''])[0])

    def test_normal_cannot_open_pro_event_content_through_a_callback(self):
        self.db.add_event(21, importance=9.0, priority='CRITICAL', critical=True,
                          title='Secret PRO event')
        data = self.bot.codec.encode('ev', '21')
        update = FakeUpdate(NORMAL_ID, callback_data=data)
        run(self.bot.on_callback(update, FakeContext()))
        self.assertNotIn('Secret PRO event', update.last)
        self.assertIn('PRO', update.last)
        self.assertEqual(self.db.detail_loads, [])

    def test_normal_cannot_open_full_analysis_through_a_callback(self):
        self.db.add_event(22, importance=9.0, priority='CRITICAL', critical=True)
        data = self.bot.codec.encode('fa', '22')
        update = FakeUpdate(NORMAL_ID, callback_data=data)
        run(self.bot.on_callback(update, FakeContext()))
        self.assertNotIn('Secret PRO analysis body', update.last)

    def test_duplicate_callback_is_acknowledged_once(self):
        data = self.bot.codec.encode('menu')
        update = FakeUpdate(PRO_ID, callback_data=data)
        run(self.bot.on_callback(update, FakeContext()))
        repeat = FakeUpdate(PRO_ID, callback_data=data)
        run(self.bot.on_callback(repeat, FakeContext()))
        self.assertEqual(repeat.sent, [])
        self.assertIn('Already done.', repeat.callback_query.answers)


if __name__ == '__main__':
    unittest.main()
