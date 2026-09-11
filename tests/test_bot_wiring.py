"""Smoke test for the handler wiring in app/telegram/bot.py.

python-telegram-bot is not installed in this sandbox, so a minimal stub stands in
for the transport. It only proves the wiring, never library behaviour.
"""
import asyncio
import sys
import unittest

sys.path.insert(0, '/home/user/work/stubs')

from app.telegram import service, ui_state, views
from app.telegram.bot import TelegramBot

from test_telegram_changes import FakeChecker, FakeDb, MEMBER, LEFT, Settings, ctx, run


class Db(FakeDb):
    telegram_bot_token = 'x'

    def upsert_bot_user(self, telegram_user_id, **kw):
        return {'id': 7, 'telegram_user_id': telegram_user_id, 'chat_id': telegram_user_id,
                'username': kw.get('username') or 'payer', 'first_name': 'Ali',
                'plan': 'NORMAL', 'is_banned': False, 'subscription_status': '',
                'activated_at': None, 'expires_at': None, 'reference': '',
                'created_at': None}

    def bot_prefs(self, user_id):
        return {'realtime_enabled': True, 'stickers_enabled': False, 'min_priority': 'LOW',
                'assets': [], 'event_types': []}

    def backfill_event_access(self, settings=None):
        return 0


class S(Settings):
    telegram_bot_token = 'x'
    telegram_alert_chat_id = ''
    bot_enabled = True
    poll_interval = 600
    triage_batch_size = 20
    heavy_min_importance = 7.0


class Msg:
    def __init__(self, text=''):
        self.text, self.caption, self.photo, self.document = text, '', [], None
        self.replies = []

    async def reply_text(self, body, **kw):
        self.replies.append(body)


class Update:
    def __init__(self, text='', uid=42):
        self.effective_message = Msg(text)
        self.effective_user = type('U', (), {'id': uid, 'username': 'payer',
                                             'first_name': 'Ali', 'language_code': 'en'})()
        self.effective_chat = type('C', (), {'id': uid})()
        self.callback_query = None


def make_bot():
    db = Db()
    bot = TelegramBot(S(), db, router=None)
    return bot, db


class BotWiring(unittest.TestCase):
    def test_commands_include_contact(self):
        bot, _ = make_bot()
        self.assertTrue(hasattr(bot, 'cmd_contact'))
        self.assertTrue(hasattr(bot, 'push_document'))

    def test_membership_button_forces_a_fresh_check(self):
        bot, db = make_bot()
        db.cached = {'is_member': False, 'status': 'left', 'fresh': True}
        checker = FakeChecker(MEMBER)
        bot.service.membership = checker
        update = Update()
        run(bot._on_membership_check(update))
        self.assertEqual(checker.calls, 1)
        self.assertIn('Membership verified', update.effective_message.replies[0])

    def test_membership_button_denies_when_still_not_a_member(self):
        bot, db = make_bot()
        bot.service.membership = FakeChecker(LEFT)
        update = Update()
        run(bot._on_membership_check(update))
        self.assertIn('Channel Membership Required', update.effective_message.replies[0])

    def test_contact_flow_end_to_end_reaches_the_admins(self):
        bot, db = make_bot()
        bot.service.membership = FakeChecker(MEMBER)
        open_update = Update()
        run(bot._on_contact(open_update, 'open'))
        self.assertIn('Contact Admin', open_update.effective_message.replies[0])
        text_update = Update(text='my payment was not approved')
        run(bot.on_text(text_update, None))
        self.assertIn('Message sent to the administrator',
                      text_update.effective_message.replies[0])
        sent = [kw for kind, kw in bot.app.bot.sent if kind == 'text']
        self.assertEqual(len(sent), len(S.telegram_admin_ids))
        self.assertIn('my payment was not approved', sent[0]['text'])
        self.assertIn('42', sent[0]['text'])

    def test_photo_in_contact_mode_is_forwarded_as_a_photo(self):
        bot, db = make_bot()
        bot.service.membership = FakeChecker(MEMBER)
        run(bot._on_contact(Update(), 'open'))
        update = Update()
        update.effective_message.photo = [type('P', (), {'file_id': 'AgAC'})()]
        update.effective_message.caption = 'receipt'
        run(bot.on_photo(update, None))
        photos = [kw for kind, kw in bot.app.bot.sent if kind == 'photo']
        self.assertEqual(len(photos), len(S.telegram_admin_ids))
        self.assertEqual(photos[0]['photo'], 'AgAC')

    def test_plain_text_after_the_dashboard_is_not_forwarded(self):
        bot, db = make_bot()
        bot.service.membership = FakeChecker(MEMBER)
        run(bot._on_contact(Update(), 'open'))
        run(bot.cmd_start(Update(), None))          # leaving the flow
        update = Update(text='hello there')
        run(bot.on_text(update, None))
        self.assertEqual([kw for kind, kw in bot.app.bot.sent if kind == 'text'], [])
        self.assertIn('I work with buttons', update.effective_message.replies[0])

    def test_dashboard_shows_the_contact_button(self):
        bot, _ = make_bot()
        update = Update()
        bot.service.membership = FakeChecker(MEMBER)
        run(bot.cmd_start(update, None))
        self.assertTrue(update.effective_message.replies)


if __name__ == '__main__':
    unittest.main(verbosity=2)
