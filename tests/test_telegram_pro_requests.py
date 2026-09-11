"""The 💎 Request PRO flow: price/wallet from settings, proof required, admin decides."""
import unittest

from tests.support import FakeSettings, build_admin, build_service, context_for
from app.telegram import pro_flow, views
from app.telegram import service as svc
from app.telegram.plans import PLAN_NORMAL, PLAN_PRO


class FlowRulesTest(unittest.TestCase):
    def test_transaction_hash_validation(self):
        self.assertEqual(pro_flow.clean_tx_hash('  0xABC1234567890def  '), '0xABC1234567890def')
        for bad in ['', '   ', 'short', 'has spaces inside the hash value', 'bad$$$hash!!!!!!!!']:
            with self.assertRaises(ValueError):
                pro_flow.clean_tx_hash(bad)

    def test_missing_proof_lists_both_requirements(self):
        self.assertEqual(len(pro_flow.missing_proof(None, None)), 2)
        self.assertEqual(pro_flow.missing_proof('file-id', None), (pro_flow.MISSING_TX,))
        self.assertEqual(pro_flow.missing_proof(None, 'hash'), (pro_flow.MISSING_SCREENSHOT,))
        self.assertEqual(pro_flow.missing_proof('file-id', 'hash'), ())

    def test_decided_requests_can_never_be_decided_again(self):
        self.assertTrue(pro_flow.can_decide({'status': pro_flow.STATUS_SUBMITTED}))
        for status in (pro_flow.STATUS_APPROVED, pro_flow.STATUS_REJECTED,
                       pro_flow.STATUS_CANCELLED):
            self.assertFalse(pro_flow.can_decide({'status': status}), status)

    def test_price_and_wallet_are_never_hardcoded(self):
        self.assertEqual(pro_flow.price_text({}), 'not configured yet')
        self.assertFalse(pro_flow.is_configured({'price': 10, 'wallet': ''}))
        self.assertTrue(pro_flow.is_configured({'price': 10, 'wallet': 'T-addr'}))


class RequestFlowTest(unittest.TestCase):
    def setUp(self):
        self.service, self.db = build_service()
        self.admin, _ = build_admin(db=self.db)
        self.ctx = context_for(self.service, self.db, plan=PLAN_NORMAL)
        self.admin_id = list(FakeSettings.telegram_admin_ids)[0]
        self.db.set_pro_config(actor=self.admin_id, price='49', currency='USDT',
                               wallet='TWalletAddress123', network='TRC20',
                               duration_days='30')

    # ------------------------------------------------------------- user side
    def test_upgrade_screen_shows_configured_price_and_wallet(self):
        screen = self.service.pro_overview(self.ctx)
        self.assertIn('49', screen.text)
        self.assertIn('USDT', screen.text)
        self.assertIn('TWalletAddress123', screen.text)
        self.assertIn('TRC20', screen.text)

    def test_unconfigured_product_does_not_ask_for_money(self):
        service, db = build_service()
        ctx = context_for(service, db, plan=PLAN_NORMAL)
        screen = service.pro_overview(ctx)
        self.assertIn('not published yet', screen.text)

    def test_request_is_created(self):
        self.service.pro_start(self.ctx)
        request = self.db.open_pro_request(self.ctx.id)
        self.assertIsNotNone(request)
        self.assertEqual(request['status'], pro_flow.STATUS_PENDING)
        self.assertEqual(request['plan_requested'], PLAN_PRO)
        self.assertEqual(request['price_expected'], 49.0)
        self.assertEqual(request['duration_days'], 30)

    def test_request_creation_is_idempotent(self):
        self.service.pro_start(self.ctx)
        self.service.pro_start(self.ctx)
        self.assertEqual(self.db.count_pro_requests(), 1)

    def test_screenshot_and_hash_are_both_required(self):
        self.service.pro_start(self.ctx)
        screen, request = self.service.pro_submit(self.ctx)
        self.assertEqual(screen.kind, svc.SCREEN_HINT)
        self.assertIsNone(request)
        self.assertIn('screenshot', screen.text.lower())
        self.assertIn('transaction hash', screen.text.lower())

        self.service.pro_attach_screenshot(self.ctx, 'file-id-1')
        screen, request = self.service.pro_submit(self.ctx)
        self.assertEqual(screen.kind, svc.SCREEN_HINT)
        self.assertIsNone(request)
        self.assertIn('transaction hash', screen.text.lower())
        self.assertNotIn('screenshot', screen.text.lower())
        self.assertEqual(self.db.open_pro_request(self.ctx.id)['status'],
                         pro_flow.STATUS_PENDING)

    def test_full_proof_allows_submission(self):
        self.service.pro_start(self.ctx)
        self.service.pro_attach_screenshot(self.ctx, 'file-id-1')
        self.service.pro_attach_tx(self.ctx, '0xabcdef1234567890')
        screen, request = self.service.pro_submit(self.ctx)
        self.assertEqual(screen.kind, svc.SCREEN_LOCKED)
        self.assertIsNotNone(request)
        self.assertEqual(request['status'], pro_flow.STATUS_SUBMITTED)
        self.assertIn('submitted', screen.text.lower())

    def test_invalid_transaction_hash_is_refused_politely(self):
        self.service.pro_start(self.ctx)
        screen = self.service.pro_attach_tx(self.ctx, 'nope')
        self.assertEqual(screen.kind, svc.SCREEN_HINT)
        self.assertEqual(self.db.open_pro_request(self.ctx.id)['tx_hash'], '')

    def test_text_while_awaiting_proof_is_a_hash_not_a_search(self):
        self.service.pro_start(self.ctx)
        self.assertTrue(self.service.awaiting_payment_proof(self.ctx))
        self.service.pro_attach_tx(self.ctx, '0xfeedfacefeedface99')
        self.assertEqual(self.db.open_pro_request(self.ctx.id)['tx_hash'],
                         '0xfeedfacefeedface99')
        self.assertEqual(self.db.searches, [])

    def test_cancel_closes_the_request(self):
        self.service.pro_start(self.ctx)
        self.service.pro_cancel(self.ctx)
        self.assertIsNone(self.db.open_pro_request(self.ctx.id))

    def test_pro_user_is_not_asked_to_pay_again(self):
        pro_ctx = context_for(self.service, self.db, plan=PLAN_PRO, telegram_user_id=2222)
        screen = self.service.pro_overview(pro_ctx)
        self.assertNotIn('TWalletAddress123', screen.text)

    # ------------------------------------------------------------ admin side
    def _submitted_request(self):
        self.service.pro_start(self.ctx)
        self.service.pro_attach_screenshot(self.ctx, 'file-id-1')
        self.service.pro_attach_tx(self.ctx, '0xabcdef1234567890')
        _screen, request = self.service.pro_submit(self.ctx)
        return request

    def test_admin_card_contains_every_required_field(self):
        request = self._submitted_request()
        text, keyboard, data = self.admin.pro_request_card(request['id'])
        self.assertIn(str(self.ctx.telegram_user_id), text)
        self.assertIn('NORMAL', text)
        self.assertIn('PRO', text)
        self.assertIn('49', text)
        self.assertIn('0xabcdef1234567890', text)
        self.assertIn('attached', text)
        self.assertIn('Requested:', text)
        self.assertIn('Status:', text)
        payload = [str(value) for row in keyboard for _l, _a, args in row for value in args]
        self.assertIn(str(request['id']), payload)
        self.assertEqual(data['screenshot'], 'file-id-1')

    def test_pending_queue_lists_the_request(self):
        request = self._submitted_request()
        text, _keyboard = self.admin.pro_requests(0)
        self.assertIn(f'#{request["id"]}', text)

    def test_approval_activates_pro(self):
        request = self._submitted_request()
        text, _keyboard, result = self.admin.decide_pro_request(
            self.admin_id, request['id'], True)
        self.assertFalse(result['already_decided'])
        self.assertEqual(result['status'], pro_flow.STATUS_APPROVED)
        self.assertEqual(result['granted_days'], 30)
        self.assertEqual(result['decided_by'], self.admin_id)
        self.assertEqual(self.db.bot_user_by_id(self.ctx.id)['plan'], PLAN_PRO)
        self.assertIn('PRO activated', text)
        self.assertTrue(self.db.actions('pro_request_approve'))
        self.assertIn('PRO activated', views.pro_activated(result['granted_days']))

    def test_double_approval_changes_nothing(self):
        request = self._submitted_request()
        self.admin.decide_pro_request(self.admin_id, request['id'], True)
        text, _keyboard, result = self.admin.decide_pro_request(
            self.admin_id, request['id'], True)
        self.assertTrue(result['already_decided'])
        self.assertIn('already', text.lower())
        self.assertEqual(len(self.db.plan_writes), 1)

    def test_rejection_does_not_activate_pro(self):
        request = self._submitted_request()
        text, _keyboard, result = self.admin.decide_pro_request(
            self.admin_id, request['id'], False)
        self.assertEqual(result['status'], pro_flow.STATUS_REJECTED)
        self.assertEqual(self.db.bot_user_by_id(self.ctx.id)['plan'], PLAN_NORMAL)
        self.assertEqual(self.db.plan_writes, [])
        self.assertIn('rejected', text.lower())
        self.assertTrue(self.db.actions('pro_request_reject'))

    def test_unauthorized_user_cannot_approve(self):
        request = self._submitted_request()
        with self.assertRaises(PermissionError):
            self.admin.decide_pro_request(4242, request['id'], True)
        self.assertEqual(self.db.pro_request(request['id'])['status'],
                         pro_flow.STATUS_SUBMITTED)
        self.assertEqual(self.db.bot_user_by_id(self.ctx.id)['plan'], PLAN_NORMAL)
        self.assertTrue(self.db.actions('admin_action_denied'))

    def test_unauthorized_user_cannot_change_a_plan_directly(self):
        with self.assertRaises(PermissionError):
            self.admin.act(4242, 'pro_on', self.ctx.id)
        self.assertEqual(self.db.bot_user_by_id(self.ctx.id)['plan'], PLAN_NORMAL)

    def test_unauthorized_user_cannot_change_pro_pricing(self):
        with self.assertRaises(PermissionError):
            self.admin.set_pro_settings(4242, 'price=1 wallet=attacker')
        self.assertEqual(self.db.pro_config()['wallet'], 'TWalletAddress123')

    def test_make_pro_requires_confirmation_first(self):
        text, keyboard = self.admin.confirm_user_action('cpro', self.ctx.id)
        self.assertIn('Confirm PRO activation?', text)
        self.assertEqual(self.db.bot_user_by_id(self.ctx.id)['plan'], PLAN_NORMAL)
        labels = [label for row in keyboard for label, _a, _args in row]
        self.assertIn('✅ Confirm', labels)
        self.assertIn('↩️ Cancel', labels)

    def test_admin_can_configure_price_and_wallet(self):
        text, _keyboard = self.admin.set_pro_settings(self.admin_id,
                                                     'price=75 wallet=NEWWALLET days=60')
        config = self.db.pro_config()
        self.assertEqual(config['price'], 75.0)
        self.assertEqual(config['wallet'], 'NEWWALLET')
        self.assertEqual(config['duration_days'], 60)
        self.assertIn('updated', text.lower())


if __name__ == '__main__':
    unittest.main()
