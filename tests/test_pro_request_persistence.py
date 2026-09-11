"""Real persistence for the PRO request flow (needs SQLAlchemy + sqlite).

Skipped automatically where SQLAlchemy is not installed; the service-level flow is
covered without a database in test_telegram_pro_request.py.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import sqlalchemy                                                # noqa: F401
    HAS_SQLALCHEMY = True
except ImportError:
    HAS_SQLALCHEMY = False

from app.telegram import pro_flow                                    # noqa: E402

HASH = '0x'+'ab3f'*16
URL = 'https://tronscan.org/#/transaction/'+'9c'*32
ADMIN = 99


class Settings:
    bot_pro_default_days = 30
    bot_normal_max_importance = 5.0
    bot_normal_max_priority = 'LOW'
    telegram_admin_ids = (ADMIN,)


@unittest.skipUnless(HAS_SQLALCHEMY, 'SQLAlchemy is not installed')
class ProRequestPersistenceTests(unittest.TestCase):
    def setUp(self):
        from app.db.bot_repository import BotDatabase
        self.dir = tempfile.TemporaryDirectory()
        self.db = BotDatabase('sqlite:///'+os.path.join(self.dir.name, 'test.db'),
                              settings=Settings())
        self.db.set_pro_config(actor=ADMIN, price=10, currency='USDT', wallet='TXtestwallet',
                               network='TRC20', duration_days=30)
        self.user = self.db.upsert_bot_user(555000111, chat_id=555000111, username='tester')

    def tearDown(self):
        self.dir.cleanup()

    def test_config_snapshot_is_taken_at_creation(self):
        request = self.db.create_pro_request(self.user['id'])
        self.assertEqual(request['price_expected'], 10.0)
        self.assertEqual(request['price_currency'], 'USDT')
        self.assertEqual(request['wallet'], 'TXtestwallet')
        self.assertEqual(request['network'], 'TRC20')
        self.assertEqual(request['duration_days'], 30)

    def test_full_hash_survives_a_round_trip(self):
        self.db.create_pro_request(self.user['id'])
        stored = self.db.attach_pro_payment(self.user['id'], tx_hash=HASH)
        self.assertEqual(stored['tx_hash'], HASH)
        self.assertEqual(self.db.pro_request(stored['id'])['tx_hash'], HASH)

    def test_full_url_survives_a_round_trip(self):
        self.db.create_pro_request(self.user['id'])
        stored = self.db.attach_pro_payment(self.user['id'], tx_hash=URL)
        self.assertEqual(self.db.pro_request(stored['id'])['tx_hash'], URL)

    def test_any_single_kind_of_proof_can_be_submitted(self):
        for index, payload in enumerate(({'screenshot': 'AgACphoto'}, {'tx_hash': HASH},
                                         {'tx_hash': URL}, {'note': 'paid from Binance'})):
            user = self.db.upsert_bot_user(600000+index, chat_id=600000+index)
            self.db.create_pro_request(user['id'])
            self.db.attach_pro_payment(user['id'], **payload)
            result = self.db.submit_pro_request(user['id'])
            self.assertNotIn('missing', result, payload)
            self.assertEqual(result['status'], pro_flow.STATUS_SUBMITTED, payload)

    def test_submission_without_any_proof_is_the_only_refusal(self):
        self.db.create_pro_request(self.user['id'])
        result = self.db.submit_pro_request(self.user['id'])
        self.assertIn('missing', result)
        self.assertEqual(result['status'], pro_flow.STATUS_PENDING)

    def test_extra_messages_after_submission_are_kept(self):
        self.db.create_pro_request(self.user['id'])
        self.db.attach_pro_payment(self.user['id'], note='paid 10 USDT')
        first = self.db.submit_pro_request(self.user['id'])
        self.db.attach_pro_payment(self.user['id'], tx_hash=URL, screenshot='AgACphoto')
        again = self.db.submit_pro_request(self.user['id'])
        self.assertEqual(again['id'], first['id'])
        self.assertTrue(again.get('resubmitted'))
        self.assertEqual(again['tx_hash'], URL)
        self.assertEqual(again['screenshot'], 'AgACphoto')
        self.assertIn('paid 10 USDT', again['proof_text'])

    def test_approval_is_idempotent(self):
        self.db.create_pro_request(self.user['id'])
        self.db.attach_pro_payment(self.user['id'], tx_hash=HASH)
        request = self.db.submit_pro_request(self.user['id'])
        first = self.db.decide_pro_request(request['id'], True, ADMIN)
        second = self.db.decide_pro_request(request['id'], True, ADMIN)
        self.assertFalse(first['already_decided'])
        self.assertEqual(first['granted_days'], 30)
        self.assertTrue(second['already_decided'])
        self.assertEqual(second['granted_days'], 0)
        snapshot = self.db.bot_user(555000111)
        self.assertEqual(snapshot['plan'], 'PRO')
        expiry = snapshot['expires_at']
        self.db.decide_pro_request(request['id'], True, ADMIN)
        self.assertEqual(self.db.bot_user(555000111)['expires_at'], expiry)

    def test_rejection_leaves_the_plan_alone(self):
        self.db.create_pro_request(self.user['id'])
        self.db.attach_pro_payment(self.user['id'], note='screenshot coming later')
        request = self.db.submit_pro_request(self.user['id'])
        result = self.db.decide_pro_request(request['id'], False, ADMIN, note='no proof')
        self.assertEqual(result['status'], pro_flow.STATUS_REJECTED)
        self.assertEqual(result['decided_by'], ADMIN)
        self.assertEqual(self.db.bot_user(555000111)['plan'], 'NORMAL')

    def test_one_open_request_per_user(self):
        first = self.db.create_pro_request(self.user['id'])
        second = self.db.create_pro_request(self.user['id'])
        self.assertEqual(first['id'], second['id'])

    def test_schema_migration_is_additive(self):
        from sqlalchemy import inspect
        columns = {c['name'] for c in inspect(self.db.engine).get_columns('bot_pro_requests')}
        self.assertTrue({'tx_hash', 'proof_text', 'network', 'screenshot_file_id'} <= columns)


if __name__ == '__main__':
    unittest.main()
