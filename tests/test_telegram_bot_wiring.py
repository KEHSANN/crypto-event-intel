"""Handler wiring: which message does what, and which keyboard comes back."""
import asyncio
import unittest

import telegram_stub
telegram_stub.install()

from bot_fakes import FakeRepo, Settings                             # noqa: E402
from telegram_stub import Context, FakeUpdate, Photo                 # noqa: E402

from app.telegram.bot import TelegramBot                             # noqa: E402
from app.telegram.callbacks import CallbackCodec                     # noqa: E402

USER = 1001
ADMIN = 99
CARDS = [{'event_id': 24, 'title': 'Nasdaq files for a spot product', 'event_type': 'REGULATION',
          'importance': 4.0, 'alert_priority': 'LOW', 'created_at': '2026-09-10T09:00:00',
          'locked': False}]


class Repo(FakeRepo):
    """FakeRepo plus the few read methods the Telegram handlers touch."""

    def upsert_bot_user(self, telegram_user_id, chat_id=None, username='', first_name='',
                        language_code=''):
        return {'id': 1, 'telegram_user_id': telegram_user_id, 'chat_id': chat_id or telegram_user_id,
                'plan': self.plans.get(1, 'PRO'), 'is_banned': False,
                'subscription_status': 'ACTIVE', 'activated_at': None, 'expires_at': None,
                'reference': '', 'created_at': '2026-01-01T00:00:00'}

    def bot_prefs(self, user_id):
        return {'assets': [], 'event_types': [], 'min_priority': 'LOW',
                'realtime_enabled': True, 'stickers_enabled': True}

    def news_feed(self, **kwargs):
        return {'rows': [dict(c) for c in CARDS], 'has_next': True, 'locked_count': 0}

    def backfill_event_access(self, settings=None):
        return 0


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


def bot(repo):
    settings = Settings()
    settings.telegram_bot_token = 'test-token'
    settings.telegram_alert_chat_id = ''
    return TelegramBot(settings, repo, router=None)


class WiringTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.bot = bot(self.repo)
        self.codec = CallbackCodec('test-token')

    def press(self, action, *args, user_id=USER):
        update = FakeUpdate(user_id, callback=self.codec.encode(action, *args))
        run(self.bot.on_callback(update, Context()))
        return update

    def say(self, text, user_id=USER):
        update = FakeUpdate(user_id, text=text)
        run(self.bot.on_text(update, Context()))
        return update

    def send_photo(self, file_id='AgACphoto', caption='', user_id=USER):
        update = FakeUpdate(user_id, caption=caption, photo=[Photo(file_id)])
        run(self.bot.on_photo(update, Context()))
        return update

    # -------------------------------------------------------------- search
    def test_plain_text_alone_does_not_search(self):
        update = self.say('BTC')
        self.assertEqual(self.repo.search_calls, [])
        self.assertIn('Tap <b>Search</b>', update.last_text())

    def test_search_button_then_next_message_searches(self):
        opened = self.press('search')
        self.assertIn('Send anything you want to search for', opened.last_text())
        self.assertEqual(self.repo.search_calls, [])
        result = self.say('Ethereum ETF approval')
        self.assertEqual([c['term'] for c in self.repo.search_calls], ['Ethereum ETF approval'])
        self.assertIn('Results for', result.last_text())
        # State consumed: the next message is ordinary chat again.
        self.say('thanks')
        self.assertEqual(len(self.repo.search_calls), 1)

    def test_cancel_button_leaves_the_search_state(self):
        self.press('search')
        cancelled = self.press('search', 'cancel')
        self.assertIn('cancelled', cancelled.last_text().lower())
        self.say('BTC')
        self.assertEqual(self.repo.search_calls, [])

    def test_no_screen_teaches_angle_brackets(self):
        for update in (self.press('search'), self.say('hello'), self.press('help')):
            self.assertNotIn('&lt;', update.last_text())

    # ---------------------------------------------------------------- news
    def test_news_buttons_open_their_event(self):
        update = self.press('news', '0')
        buttons = update.last_buttons()
        opens = [self.codec.decode(data) for _t, data, _u in buttons if data]
        self.assertIn(('ev', ('24',)), [(c.action, c.args) for c in opens])
        label = [t for t, data, _u in buttons if data and self.codec.decode(data).action == 'ev'][0]
        self.assertIn('#24', label)
        self.assertIn('Nasdaq', label)
        actions = [self.codec.decode(data).action for _t, data, _u in buttons if data]
        self.assertEqual(actions.count('news'), 1)      # only Next, page 0 has no Previous
        self.assertIn('menu', actions)

    # ----------------------------------------------------------- PRO flow
    def test_request_pro_shows_everything_then_accepts_a_screenshot(self):
        self.repo.plans[1] = 'NORMAL'
        screen = self.press('up')
        for expected in ('10', 'USDT', 'TXtestwallet', 'TRC20', '30 days'):
            self.assertIn(expected, screen.last_text())
        paid = self.press('pro', 'paid')
        self.assertIn('payment proof', paid.last_text().lower())
        sent = self.send_photo(caption='paid, tx 0x'+'ab'*32)
        self.assertIn('Payment proof received', sent.last_text())
        request = self.repo.pro_request(1)
        self.assertEqual(request['status'], 'SUBMITTED')
        self.assertEqual(request['screenshot'], 'AgACphoto')
        self.assertEqual(request['tx_hash'], '0x'+'ab'*32)
        # The admin was paged with the review card.
        cards = self.bot.app.bot.photos+self.bot.app.bot.messages
        self.assertTrue(cards)
        self.assertTrue(any(str(ADMIN) == str(card['chat_id']) for card in cards))

    def test_text_only_proof_still_reaches_the_admin(self):
        self.repo.plans[1] = 'NORMAL'
        self.press('pro', 'paid')
        self.say('I paid this morning, please check the wallet')
        self.assertEqual(self.repo.pro_request(1)['status'], 'SUBMITTED')
        self.assertTrue(self.bot.app.bot.messages or self.bot.app.bot.photos)


if __name__ == '__main__':
    unittest.main()
