"""Real persistence for the PRO request flow (skipped when SQLAlchemy is absent).

Uses a temporary SQLite file so the additive schema path (ensure_bot_schema) runs
exactly as it does on a real boot.
"""
import os
import tempfile
import unittest

try:
    import sqlalchemy                                    # noqa: F401
    HAVE_SQLALCHEMY = True
except ImportError:                                      # pragma: no cover
    HAVE_SQLALCHEMY = False

from tests.support import FakeSettings
from app.telegram import pro_flow
from app.telegram.plans import PLAN_NORMAL, PLAN_PRO


@unittest.skipUnless(HAVE_SQLALCHEMY, 'SQLAlchemy is not installed in this environment')
class ProRequestPersistenceTest(unittest.TestCase):
    def setUp(self):
        from app.db.bot_repository import BotDatabase
        self.tmp = tempfile.mkdtemp()
        self.db = BotDatabase('sqlite:///'+os.path.join(self.tmp, 'test.db'),
                              settings=FakeSettings())
        self.user = self.db.upsert_bot_user(12345, chat_id=12345, username='tester')
        self.db.set_pro_config(actor=999, price='49', currency='USDT',
                               wallet='TWallet', duration_days='30')

    def test_settings_round_trip(self):
        config = self.db.pro_config()
        self.assertEqual(config['price'], 49.0)
        self.assertEqual(config['wallet'], 'TWallet')
        self.assertEqual(config['duration_days'], 30)

    def test_request_lifecycle(self):
        request = self.db.create_pro_request(self.user['id'])
        self.assertEqual(request['status'], pro_flow.STATUS_PENDING)
        # A second call must not create a second open request.
        self.assertEqual(self.db.create_pro_request(self.user['id'])['id'], request['id'])
        # Submitting without proof is refused.
        pending = self.db.submit_pro_request(self.user['id'])
        self.assertTrue(pending.get('missing'))
        self.db.attach_pro_payment(self.user['id'], screenshot='file-1')
        self.db.attach_pro_payment(self.user['id'], tx_hash='0xabcdef1234567890')
        submitted = self.db.submit_pro_request(self.user['id'])
        self.assertEqual(submitted['status'], pro_flow.STATUS_SUBMITTED)
        self.assertEqual(self.db.count_pro_requests(pro_flow.STATUS_SUBMITTED), 1)

    def test_approval_activates_pro_once(self):
        request = self.db.create_pro_request(self.user['id'])
        self.db.attach_pro_payment(self.user['id'], screenshot='f',
                                   tx_hash='0xabcdef1234567890')
        self.db.submit_pro_request(self.user['id'])
        first = self.db.decide_pro_request(request['id'], True, 999)
        self.assertFalse(first['already_decided'])
        self.assertEqual(first['status'], pro_flow.STATUS_APPROVED)
        self.assertEqual(self.db.bot_user_by_id(self.user['id'])['plan'], PLAN_PRO)
        second = self.db.decide_pro_request(request['id'], True, 999)
        self.assertTrue(second['already_decided'])
        self.assertEqual(first['decided_by'], 999)

    def test_rejection_leaves_the_plan_alone(self):
        request = self.db.create_pro_request(self.user['id'])
        self.db.attach_pro_payment(self.user['id'], screenshot='f',
                                   tx_hash='0xabcdef1234567890')
        self.db.submit_pro_request(self.user['id'])
        result = self.db.decide_pro_request(request['id'], False, 999, note='blurred image')
        self.assertEqual(result['status'], pro_flow.STATUS_REJECTED)
        self.assertEqual(self.db.bot_user_by_id(self.user['id'])['plan'], PLAN_NORMAL)


if __name__ == '__main__':
    unittest.main()
