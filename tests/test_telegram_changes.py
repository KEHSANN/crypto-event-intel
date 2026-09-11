"""Focused tests for the four requested Telegram changes.

Kept OUTSIDE the repository on purpose: the production diff stays limited to
app/telegram. Run with PYTHONPATH pointing at the project root.
"""
import asyncio
import re
import sys
import unittest

from app.telegram import (access_policy, callbacks, dispatcher, keyboards, membership,
                          service, ui_state, views)

PERSIAN = re.compile('[\u0600-\u06FF\uFB50-\uFDFF\uFE70-\uFEFF]')


class Settings:
    bot_require_channel = True
    bot_channel_id = '@neuropulse_channel'
    bot_channel_url = 'https://t.me/neuropulse_channel'
    bot_membership_ttl_seconds = 600
    bot_page_size = 5
    bot_rate_limit_per_minute = 60
    telegram_admin_ids = (777001, 555000)
    bot_normal_max_importance = 5.0
    bot_normal_max_priority = 'LOW'
    bot_normal_locked_teaser = True
    bot_critical_alerts_for_normal = False
    bot_critical_alert_min_priority = 'CRITICAL'
    bot_news_max_age_days = 7
    bot_dispatch_interval_seconds = 20
    bot_dispatch_batch = 25
    bot_delivery_max_attempts = 8


class FakeDb:
    """Only the methods the tested paths touch."""

    def __init__(self, cached=None):
        self.cached = cached
        self.writes = []
        self.logs = []
        self.pro = {'price': 10, 'currency': 'USDT', 'wallet': 'TXxxxxxxxxxxxxxxx',
                    'network': 'TRC20', 'duration_days': 30, 'note': ''}

    def membership(self, user_id, channel, ttl_seconds=600):
        return self.cached

    def set_membership(self, user_id, channel, is_member, status=''):
        self.writes.append((user_id, channel, bool(is_member), status))
        self.cached = {'is_member': bool(is_member), 'status': status, 'fresh': True}
        return self.cached

    def bot_log(self, action, **kw):
        self.logs.append((action, kw))

    def pro_config(self):
        return dict(self.pro)

    def open_pro_request(self, user_id):
        return None

    def create_pro_request(self, user_id):
        return {'id': 1, 'status': 'PENDING'}


class FakeChecker:
    """Counts calls so 'fresh check' is provable, not assumed."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = 0

    async def check(self, telegram_user_id, channel):
        self.calls += 1
        return self.results[min(self.calls-1, len(self.results)-1)]


def ctx(uid=42, admin=False, plan='NORMAL'):
    return service.UserContext(id=7, telegram_user_id=uid, chat_id=uid, plan=plan,
                               username='payer', first_name='Ali', is_admin=admin)


def svc(db, checker=None):
    return service.BotService(Settings(), db, membership=checker,
                              states=ui_state.UiStateStore())


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


MEMBER = membership.MembershipResult(True, 'member')
LEFT = membership.MembershipResult(False, 'left')
KICKED = membership.MembershipResult(False, 'kicked')
ERROR = membership.MembershipResult(False, 'unknown', 'TimedOut')


# ----------------------------------------------------- 1 & 2: channel membership
class MembershipGate(unittest.TestCase):
    def test_member_is_allowed(self):
        db = FakeDb()
        self.assertIsNone(run(svc(db, FakeChecker(MEMBER)).membership_gate(ctx())))

    def test_left_user_is_denied(self):
        db = FakeDb()
        gate = run(svc(db, FakeChecker(LEFT)).membership_gate(ctx()))
        self.assertEqual(gate.kind, service.GATE_MEMBERSHIP)

    def test_kicked_user_is_denied(self):
        gate = run(svc(FakeDb(), FakeChecker(KICKED)).membership_gate(ctx()))
        self.assertIsNotNone(gate)

    def test_admin_is_exempt_without_any_api_call(self):
        checker = FakeChecker(LEFT)
        self.assertIsNone(run(svc(FakeDb(), checker).membership_gate(ctx(admin=True))))
        self.assertEqual(checker.calls, 0)

    def test_ordinary_request_may_use_the_cache(self):
        db = FakeDb({'is_member': True, 'status': 'member', 'fresh': True})
        checker = FakeChecker(LEFT)
        self.assertIsNone(run(svc(db, checker).membership_gate(ctx())))
        self.assertEqual(checker.calls, 0)

    def test_check_button_forces_a_fresh_api_call_and_grants_access(self):
        """The regression: cached NO + user just joined + button -> allowed."""
        db = FakeDb({'is_member': False, 'status': 'left', 'fresh': True})
        checker = FakeChecker(MEMBER)
        gate = run(svc(db, checker).membership_gate(ctx(), force=True))
        self.assertEqual(checker.calls, 1)
        self.assertIsNone(gate)
        self.assertEqual(db.writes[-1][2], True)

    def test_check_button_still_denies_a_non_member(self):
        db = FakeDb({'is_member': True, 'status': 'member', 'fresh': True})
        checker = FakeChecker(LEFT)
        gate = run(svc(db, checker).membership_gate(ctx(), force=True))
        self.assertEqual(checker.calls, 1)
        self.assertIsNotNone(gate)

    def test_api_error_fails_closed_and_does_not_poison_the_cache(self):
        db = FakeDb()
        gate = run(svc(db, FakeChecker(ERROR)).membership_gate(ctx(), force=True))
        self.assertIsNotNone(gate)
        self.assertEqual(db.writes, [])
        self.assertIn('membership_check_failed', [a for a, _ in db.logs])

    def test_error_screen_leaks_no_exception_detail(self):
        text = views.membership_unavailable()
        for leak in ('TimedOut', 'Traceback', 'Exception', 'getChatMember'):
            self.assertNotIn(leak, text)

    def test_gate_keyboard_has_join_and_check_buttons(self):
        rows = keyboards.membership_gate(Settings.bot_channel_url)
        labels = [b[0] for row in rows for b in row]
        self.assertIn('✅ Check Membership', labels)
        self.assertIn('📢 Join Channel', labels)

    def test_channel_membership_is_checked_by_the_bot_not_the_client(self):
        calls = {}

        class Bot:
            async def get_chat_member(self, chat_id, user_id):
                calls['args'] = (chat_id, user_id)
                return type('M', (), {'status': 'member'})()

        result = run(membership.MembershipChecker(Bot()).check(42, '@chan'))
        self.assertTrue(result.is_member)
        self.assertEqual(calls['args'], ('@chan', 42))

    def test_restricted_member_still_counts_only_when_in_channel(self):
        class Bot:
            async def get_chat_member(self, chat_id, user_id):
                return type('M', (), {'status': 'restricted', 'is_member': False})()

        self.assertFalse(run(membership.MembershipChecker(Bot()).check(1, '@c')).is_member)

    def test_transport_failure_is_never_a_verdict(self):
        class Bot:
            async def get_chat_member(self, chat_id, user_id):
                raise TimeoutError('upstream timeout')

        result = run(membership.MembershipChecker(Bot()).check(1, '@c'))
        self.assertFalse(result.is_member)
        self.assertFalse(result.verified)


# --------------------------------------------- 3: only very important news pushed
class FanoutDb:
    def __init__(self, rows):
        self.rows = rows
        self.queued = []
        self.fanout_done = []

    def pending_access_fanout(self, limit=25):
        return self.rows

    def event_detail(self, event_id):
        return {'event_id': event_id, 'title': 't', 'event_type': 'REGULATION',
                'assets_list': ['BTC'], 'sources': []}

    def recipients_for_dispatch(self, plans):
        return [{'id': 1, 'plan': 'PRO', 'chat_id': 1, 'min_priority': 'LOW',
                 'realtime_enabled': True, 'assets': [], 'event_types': [], 'watch': []}]

    def last_delivery(self, user_id, event_id):
        return None

    def enqueue_delivery(self, user_id, event_id, fingerprint, **kw):
        self.queued.append((user_id, event_id, kw.get('priority')))
        return True

    def mark_fanout(self, event_id, status):
        self.fanout_done.append((event_id, status))


def row(event_id, priority, importance=6.0, critical=False):
    return {'event_id': event_id, 'importance': importance, 'alert_priority': priority,
            'is_critical': critical, 'price_impact': 'MEDIUM', 'novelty': 'NEW',
            'fingerprint': f'fp{event_id}', 'analysis_id': None}


class ProactivePush(unittest.TestCase):
    def dispatcher_for(self, rows):
        db = FanoutDb(rows)
        return dispatcher.AlertDispatcher(Settings(), db, sender=None), db

    def test_default_floor_is_high(self):
        d, _ = self.dispatcher_for([])
        self.assertEqual(d.proactive_min_priority, 'HIGH')

    def test_ordinary_news_is_not_pushed(self):
        d, db = self.dispatcher_for([row(1, 'NORMAL'), row(2, 'LOW')])
        self.assertEqual(d.fanout(), 0)
        self.assertEqual(db.queued, [])
        self.assertEqual(len(db.fanout_done), 2)      # still processed, just not sent

    def test_high_priority_is_pushed(self):
        d, db = self.dispatcher_for([row(3, 'HIGH')])
        self.assertEqual(d.fanout(), 1)
        self.assertEqual(db.queued, [(1, 3, 'HIGH')])

    def test_critical_is_pushed(self):
        d, db = self.dispatcher_for([row(4, 'CRITICAL', 9.0, True)])
        self.assertEqual(d.fanout(), 1)

    def test_critical_flag_wins_even_below_the_floor(self):
        d, _ = self.dispatcher_for([])
        access = access_policy.classify(importance=8.0, alert_priority='NORMAL',
                                        is_critical=True)
        self.assertTrue(d.is_proactive_worthy(access))

    def test_floor_is_configurable_on_the_existing_ladder(self):
        class Loose(Settings):
            bot_proactive_min_priority = 'NORMAL'

        d = dispatcher.AlertDispatcher(Loose(), FanoutDb([row(5, 'NORMAL')]), sender=None)
        self.assertEqual(d.proactive_min_priority, 'NORMAL')
        self.assertEqual(d.fanout(), 1)

    def test_a_stale_queued_row_is_suppressed_at_delivery_time(self):
        class DeliverDb(FanoutDb):
            def __init__(self):
                super().__init__([])
                self.suppressed = []

            def due_deliveries(self, limit=25):
                return [{'id': 9, 'event_id': 1, 'priority': 'NORMAL', 'plan': 'PRO',
                         'chat_id': 5, 'kind': 'NEW', 'stickers_enabled': False}]

            def event_detail(self, event_id):
                detail = super().event_detail(event_id)
                detail.update({'importance': 6.0, 'is_critical': False,
                               'price_impact': 'MEDIUM', 'novelty': 'NEW'})
                return detail

            def suppress_delivery(self, delivery_id, reason):
                self.suppressed.append((delivery_id, reason))

        db = DeliverDb()
        d = dispatcher.AlertDispatcher(Settings(), db, sender=None)
        self.assertEqual(run(d.deliver()), 0)
        self.assertEqual(len(db.suppressed), 1)


# ------------------------------------------------------------ 4: contact admin
class ContactAdmin(unittest.TestCase):
    def test_button_is_on_both_dashboards(self):
        for plan in ('NORMAL', 'PRO'):
            labels = [b[0] for r in keyboards.dashboard(plan) for b in r]
            self.assertIn('📩 Contact Admin', labels, plan)

    def test_callback_namespace_is_whitelisted(self):
        codec = callbacks.CallbackCodec('token')
        self.assertEqual(codec.decode(codec.encode('sup')).action, 'sup')

    def test_open_then_send_forwards_a_payload(self):
        s = svc(FakeDb(), FakeChecker(MEMBER))
        user = ctx()
        self.assertEqual(s.contact_open(user).kind, service.SCREEN_HINT)
        self.assertTrue(s.awaiting_contact(user))
        screen, payload = s.contact_message(user, text='I paid but PRO is not active')
        self.assertEqual(screen.kind, service.SCREEN_SENT)
        self.assertEqual(payload['telegram_user_id'], 42)
        self.assertEqual(payload['username'], 'payer')
        self.assertEqual(payload['text'], 'I paid but PRO is not active')
        self.assertFalse(s.awaiting_contact(user))

    def test_attachment_is_carried(self):
        s = svc(FakeDb(), None)
        user = ctx()
        s.contact_open(user)
        _screen, payload = s.contact_message(user, text='receipt', file_reference='AgAC',
                                             file_kind='photo')
        self.assertEqual((payload['file_reference'], payload['file_kind']), ('AgAC', 'photo'))

    def test_plain_text_outside_the_flow_is_ignored(self):
        s = svc(FakeDb(), None)
        screen, payload = s.contact_message(ctx(), text='hello')
        self.assertEqual(screen.kind, service.SCREEN_IGNORED)
        self.assertIsNone(payload)

    def test_empty_message_keeps_the_flow_open(self):
        s = svc(FakeDb(), None)
        user = ctx()
        s.contact_open(user)
        screen, payload = s.contact_message(user, text='   ')
        self.assertIsNone(payload)
        self.assertTrue(s.awaiting_contact(user))

    def test_cancel_leaves_the_flow(self):
        s = svc(FakeDb(), None)
        user = ctx()
        s.contact_open(user)
        self.assertEqual(s.contact_cancel(user).kind, service.SCREEN_CANCELLED)
        self.assertFalse(s.awaiting_contact(user))

    def test_admin_recipient_comes_from_configuration(self):
        s = svc(FakeDb(), None)
        self.assertEqual(s.admin_contact_id(), 555000)

    def test_without_a_configured_admin_nothing_is_promised(self):
        class NoAdmin(Settings):
            telegram_admin_ids = ()

        s = service.BotService(NoAdmin(), FakeDb(), states=ui_state.UiStateStore())
        user = ctx()
        self.assertIn('not available', s.contact_open(user).text)
        self.assertFalse(s.awaiting_contact(user))

    def test_card_shows_id_username_and_message_and_escapes_html(self):
        card = views.contact_admin_card({'telegram_user_id': 42, 'username': 'payer',
                                         'plan': 'NORMAL', 'text': '<b>hi</b>',
                                         'file_kind': 'document'})
        self.assertIn('42', card)
        self.assertIn('@payer', card)
        self.assertIn('&lt;b&gt;hi&lt;/b&gt;', card)
        self.assertIn('File attached', card)


# --------------------------------------------- 5 & 6: payment flow is English only
PAYMENT_TEXTS = [
    views.pro_payment({'price': 10, 'currency': 'USDT', 'wallet': 'TXyyy',
                       'network': 'TRC20', 'duration_days': 30}, admin_id=555000),
    views.pro_proof_prompt({}, admin_id=555000),
    views.pro_not_configured(),
    views.pro_proof_saved({'id': 3, 'tx_hash': '0xabc', 'status': 'SUBMITTED'}),
    views.pro_submitted({'id': 3, 'status': 'SUBMITTED'}),
    views.pro_pending({'id': 3, 'status': 'SUBMITTED'}),
    views.pro_cancelled(),
    views.pro_missing(),
    views.pro_activated(30, '2026-10-10T00:00:00'),
    views.pro_rejected('wrong wallet'),
    views.upgrade(),
]


class PaymentFlowEnglish(unittest.TestCase):
    def test_no_persian_anywhere_in_the_payment_flow(self):
        for text in PAYMENT_TEXTS:
            self.assertIsNone(PERSIAN.search(text), text[:60])

    def test_payment_buttons_are_english(self):
        rows = list(keyboards.pro_payment())+list(keyboards.pro_proof())+ \
            list(keyboards.pro_pending())+list(keyboards.admin_pro_request_actions(1))
        for label in [b[0] for r in rows for b in r]:
            self.assertIsNone(PERSIAN.search(label), label)

    def test_payment_screen_shows_the_configured_admin_id(self):
        text = PAYMENT_TEXTS[0]
        self.assertIn('Admin ID', text)
        self.assertIn('555000', text)

    def test_admin_id_is_not_hardcoded(self):
        without = views.pro_payment({'price': 10, 'wallet': 'TXyyy'})
        self.assertNotIn('Admin ID', without)
        other = views.pro_payment({'price': 10, 'wallet': 'TXyyy'}, admin_id=999)
        self.assertIn('999', other)

    def test_service_reads_the_admin_id_from_settings(self):
        s = svc(FakeDb(), None)
        screen = s.pro_overview(ctx())
        self.assertIn(str(min(Settings.telegram_admin_ids)), screen.text)

    def test_payment_screen_still_carries_price_wallet_network_duration(self):
        text = PAYMENT_TEXTS[0]
        for part in ('Price', '10 USDT', 'TXyyy', 'TRC20', '30 days'):
            self.assertIn(part, text)


# ------------------------------------------------- no Persian in the whole bot UI
class NoPersianInBotUi(unittest.TestCase):
    def test_every_rendered_string_literal_is_persian_free(self):
        import ast
        import pathlib
        offenders = []
        for path in sorted(pathlib.Path('app/telegram').rglob('*.py')):
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                        and PERSIAN.search(node.value):
                    offenders.append(f'{path}:{node.lineno}')
        self.assertEqual(offenders, [])

    def test_keyboards_and_menus_are_persian_free(self):
        rows = list(keyboards.NORMAL_MENU)+list(keyboards.PRO_MENU)+ \
            list(keyboards.ADMIN_MENU)+list(keyboards.contact_admin())+ \
            list(keyboards.membership_gate('https://t.me/x'))
        for label in [b[0] for r in rows for b in r]:
            self.assertIsNone(PERSIAN.search(label), label)


if __name__ == '__main__':
    unittest.main(verbosity=2)
