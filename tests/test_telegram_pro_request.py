"""PRO request flow: one payment screen, tolerant proof, full references."""
import unittest

from bot_fakes import FakeRepo, Settings, ctx

from app.telegram import pro_flow, views
from app.telegram.admin import AdminService
from app.telegram.service import SCREEN_HINT, SCREEN_IGNORED, SCREEN_LOCKED, BotService

HASH = '0x'+'ab3f'*16                     # 66 characters, a realistic hash
URL = 'https://tronscan.org/#/transaction/'+'9c'*32
ADMIN = 99
STRANGER = 12345


def setup():
    repo = FakeRepo()
    return repo, BotService(Settings(), repo), AdminService(Settings(), repo), ctx('NORMAL')


class PaymentScreenTests(unittest.TestCase):
    def test_one_message_shows_price_wallet_network_duration(self):
        repo, svc, _admin, user = setup()
        screen = svc.pro_overview(user)
        for expected in ('10', 'USDT', 'TXtestwallet', 'TRC20', '30 days'):
            self.assertIn(expected, screen.text)
        labels = [label for row in screen.keyboard for (label, _a, _g) in row]
        self.assertTrue(any('I Have Paid' in label for label in labels))
        self.assertTrue(any('Cancel' in label for label in labels))

    def test_values_come_from_configuration_only(self):
        repo, svc, _admin, user = setup()
        repo.config.update({'price': 25.0, 'currency': 'USDT', 'wallet': 'TNEWWALLET',
                            'network': 'TRC20', 'duration_days': 90})
        text = svc.pro_overview(user).text
        self.assertIn('25 USDT', text)
        self.assertIn('TNEWWALLET', text)
        self.assertIn('90 days', text)

    def test_unconfigured_product_asks_nobody_for_money(self):
        repo, svc, _admin, user = setup()
        repo.config.update({'price': 0.0, 'wallet': ''})
        self.assertIn('not published yet', svc.pro_overview(user).text)

    def test_i_have_paid_enters_the_proof_state(self):
        repo, svc, _admin, user = setup()
        screen = svc.pro_paid(user)
        self.assertIn('payment proof', screen.text.lower())
        self.assertTrue(svc.awaiting_payment_proof(user))
        self.assertEqual(repo.open_pro_request(user.id)['status'], pro_flow.STATUS_PENDING)


class ToleranceTests(unittest.TestCase):
    def submit(self, **kwargs):
        repo, svc, admin, user = setup()
        svc.pro_paid(user)
        screen, request = svc.submit_proof(user, **kwargs)
        return repo, svc, admin, user, screen, request

    def test_screenshot_only(self):
        *_ , screen, request = self.submit(file_reference='AgACphoto', file_kind='photo')
        self.assertIsNotNone(request)
        self.assertEqual(request['status'], pro_flow.STATUS_SUBMITTED)
        self.assertEqual(request['screenshot'], 'AgACphoto')

    def test_hash_only(self):
        *_, screen, request = self.submit(text=HASH)
        self.assertEqual(request['tx_hash'], HASH)
        self.assertEqual(request['status'], pro_flow.STATUS_SUBMITTED)

    def test_url_only(self):
        *_, screen, request = self.submit(text=URL)
        self.assertEqual(request['tx_hash'], URL)
        self.assertEqual(request['status'], pro_flow.STATUS_SUBMITTED)

    def test_plain_text_only_still_creates_the_request(self):
        *_, screen, request = self.submit(text='I paid this morning from Binance, please check')
        self.assertEqual(request['status'], pro_flow.STATUS_SUBMITTED)
        self.assertIn('Binance', request['proof_text'])

    def test_document_only(self):
        *_, screen, request = self.submit(file_reference='BQACdoc', file_kind='document')
        self.assertEqual(request['status'], pro_flow.STATUS_SUBMITTED)
        self.assertEqual(request['screenshot'], 'BQACdoc')

    def test_screenshot_plus_hash_in_a_caption(self):
        *_, screen, request = self.submit(text=HASH, file_reference='AgACphoto',
                                          file_kind='photo')
        self.assertEqual(request['tx_hash'], HASH)
        self.assertEqual(request['screenshot'], 'AgACphoto')

    def test_multiple_messages_are_tolerated_and_never_lost(self):
        repo, svc, admin, user = setup()
        svc.pro_paid(user)
        _s1, first = svc.submit_proof(user, text='paid 10 USDT')
        _s2, second = svc.submit_proof(user, text=URL)
        _s3, third = svc.submit_proof(user, file_reference='AgACphoto', file_kind='photo')
        self.assertEqual({first['id'], second['id'], third['id']}, {first['id']})
        self.assertEqual(third['tx_hash'], URL)
        self.assertEqual(third['screenshot'], 'AgACphoto')
        self.assertIn('paid 10 USDT', third['proof_text'])
        self.assertEqual(third['status'], pro_flow.STATUS_SUBMITTED)

    def test_nothing_at_all_is_the_only_refusal(self):
        repo, svc, admin, user = setup()
        svc.pro_paid(user)
        screen, request = svc.submit_proof(user, text='   ')
        self.assertEqual(screen.kind, SCREEN_HINT)
        self.assertIsNone(request)
        self.assertEqual(repo.open_pro_request(user.id)['status'], pro_flow.STATUS_PENDING)

    def test_proof_without_the_flow_is_ignored_not_crashed(self):
        repo, svc, admin, user = setup()
        screen, request = svc.submit_proof(user, text='random chatter')
        self.assertEqual(screen.kind, SCREEN_IGNORED)
        self.assertIsNone(request)

    def test_cancel_closes_the_request(self):
        repo, svc, admin, user = setup()
        svc.pro_paid(user)
        svc.pro_cancel(user)
        self.assertIsNone(repo.open_pro_request(user.id))
        self.assertFalse(svc.awaiting_payment_proof(user))


class ReferenceFidelityTests(unittest.TestCase):
    def test_full_hash_is_preserved(self):
        self.assertEqual(pro_flow.normalize_reference(HASH), HASH)
        self.assertEqual(len(pro_flow.normalize_reference(HASH)), len(HASH))

    def test_full_url_is_preserved(self):
        self.assertEqual(pro_flow.normalize_reference(URL), URL)

    def test_no_twelve_character_truncation_anywhere(self):
        repo, svc, admin, user = setup()
        svc.pro_paid(user)
        _screen, request = svc.submit_proof(user, text=HASH)
        self.assertEqual(request['tx_hash'], HASH)
        card, _kb, _r = admin.pro_request_card(request['id'])
        self.assertIn(HASH, card)
        self.assertNotIn(HASH[:12]+'…', card)
        self.assertNotIn(HASH[:12]+'...', card)

    def test_url_is_rendered_as_a_clickable_link(self):
        self.assertIn('<a href="'+URL+'">', views.proof_line(URL))
        self.assertIn('<code>', views.proof_line(HASH))

    def test_hash_is_not_assumed_to_be_a_fixed_width(self):
        for value in ('abc123def456', HASH, URL, '0x'+'f'*40, 'tx:'+HASH):
            self.assertTrue(pro_flow.normalize_reference(value))
        self.assertEqual(pro_flow.normalize_reference('tx:'+HASH), HASH)


class AdminReviewTests(unittest.TestCase):
    def build(self):
        repo, svc, admin, user = setup()
        svc.pro_paid(user)
        _screen, request = svc.submit_proof(user, text=URL, file_reference='AgACphoto',
                                           file_kind='photo')
        return repo, svc, admin, user, request

    def test_admin_receives_the_request_card(self):
        _repo, _svc, admin, _user, request = self.build()
        text, keyboard, loaded = admin.pro_request_card(request['id'])
        self.assertIn('PRO REQUEST', text)
        self.assertIn(str(request['telegram_user_id']), text)
        self.assertIn('tester', text)
        self.assertIn('USDT', text)
        self.assertIn('TXtestwallet', text)
        self.assertIn('TRC20', text)
        self.assertIn('30 days', text)
        self.assertIn(URL, text)
        self.assertIn('attached below', text)
        labels = [label for row in keyboard for (label, _a, _g) in row]
        self.assertTrue(any('Approve PRO' in label for label in labels))
        self.assertTrue(any('Reject' in label for label in labels))
        self.assertEqual(loaded['id'], request['id'])

    def test_unauthorized_user_cannot_approve(self):
        repo, _svc, admin, _user, request = self.build()
        with self.assertRaises(PermissionError):
            admin.decide_pro_request(STRANGER, request['id'], True)
        self.assertEqual(repo.plans.get(1), None)
        self.assertEqual(repo.pro_request(request['id'])['status'], pro_flow.STATUS_SUBMITTED)

    def test_approval_activates_pro_once_and_is_idempotent(self):
        repo, _svc, admin, _user, request = self.build()
        text, _kb, first = admin.decide_pro_request(ADMIN, request['id'], True)
        self.assertFalse(first['already_decided'])
        self.assertEqual(first['granted_days'], 30)
        self.assertEqual(first['decided_by'], ADMIN)
        self.assertEqual(repo.plans[1], 'PRO')
        self.assertIn('PRO activated', text)
        again_text, _kb2, second = admin.decide_pro_request(ADMIN, request['id'], True)
        self.assertTrue(second['already_decided'])
        self.assertEqual(second['granted_days'], 0)
        self.assertIn('already', again_text.lower())
        self.assertEqual(len(repo.plan_calls), 1)

    def test_rejection_records_and_notifies(self):
        repo, _svc, admin, _user, request = self.build()
        text, _kb, result = admin.decide_pro_request(ADMIN, request['id'], False, note='blurry')
        self.assertEqual(result['status'], pro_flow.STATUS_REJECTED)
        self.assertEqual(result['decided_by'], ADMIN)
        self.assertNotIn(1, repo.plans)
        self.assertIn('rejected', text.lower())
        self.assertIn('rejected', views.pro_rejected('blurry').lower())

    def test_a_decided_request_cannot_be_decided_again(self):
        repo, _svc, admin, _user, request = self.build()
        admin.decide_pro_request(ADMIN, request['id'], False)
        _text, _kb, second = admin.decide_pro_request(ADMIN, request['id'], True)
        self.assertTrue(second['already_decided'])
        self.assertEqual(repo.plans.get(1), None)


if __name__ == '__main__':
    unittest.main()
