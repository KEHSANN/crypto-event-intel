"""Test doubles for the Telegram UI layer.

The service layer takes a repository object, so the flows can be tested without
SQLAlchemy, without a database and without python-telegram-bot. FakeRepo mirrors
the real BotDatabase semantics for the handful of methods these flows touch,
including the conditional "decide once" transition.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.telegram import pro_flow                                    # noqa: E402
from app.telegram.service import UserContext                         # noqa: E402


class Settings:
    """Only the knobs the bot UI reads. Pipeline values are left untouched."""
    bot_page_size = 5
    bot_search_max_age_days = 30
    bot_news_max_age_days = 7
    bot_intel_window_days = 7
    bot_rate_limit_per_minute = 1000
    bot_require_channel = False
    bot_pro_default_days = 30
    telegram_admin_ids = (99,)
    bot_normal_max_importance = 5.0
    bot_normal_max_priority = 'LOW'
    bot_normal_locked_teaser = True
    bot_critical_alerts_for_normal = False
    bot_critical_alert_min_priority = 'CRITICAL'
    heavy_min_importance = 7.0
    critical_min_importance = 5.0
    alert_min_priority = 'NORMAL'


class FakeRepo:
    def __init__(self, config=None, search_result=None):
        self.config = config or {'price': 10.0, 'currency': 'USDT', 'wallet': 'TXtestwallet',
                                 'network': 'TRC20', 'duration_days': 30, 'note': ''}
        self.search_calls = []
        self.search_result = search_result if search_result is not None else {
            'events': [{'event_id': 24, 'title': 'BTC spot ETF inflows', 'event_type': 'ETF_FLOWS',
                        'importance': 6.0, 'alert_priority': 'HIGH', 'created_at': '2026-09-10'}],
            'assets': [], 'news': [], 'sources': []}
        self.logs = []
        self.requests = {}
        self.plans = {}
        self._next_id = 1

    # ------------------------------------------------------------- search
    def search(self, tiers, term, limit=8, days=None):
        """The existing backend contract: unchanged signature, unchanged filters."""
        self.search_calls.append({'tiers': tuple(tiers), 'term': term, 'limit': limit,
                                  'days': days})
        return self.search_result

    def bot_log(self, action, user_id=None, telegram_user_id=None, outcome='ok', detail=''):
        self.logs.append({'action': action, 'user_id': user_id, 'outcome': outcome,
                          'detail': detail})

    # -------------------------------------------------------- PRO requests
    def pro_config(self):
        return dict(self.config)

    def _open(self, user_id):
        for request in sorted(self.requests.values(), key=lambda r: -r['id']):
            if request['user_id'] == user_id and pro_flow.is_open(request):
                return request
        return None

    def open_pro_request(self, user_id):
        request = self._open(user_id)
        return dict(request) if request else None

    def create_pro_request(self, user_id):
        request = self._open(user_id)
        if request is None:
            config = self.pro_config()
            request = {'id': self._next_id, 'user_id': user_id, 'status': pro_flow.STATUS_PENDING,
                       'price_expected': config['price'], 'price_currency': config['currency'],
                       'wallet': config['wallet'], 'network': config['network'],
                       'duration_days': config['duration_days'], 'tx_hash': '', 'proof_text': '',
                       'screenshot': '', 'created_at': '2026-09-10T12:00:00',
                       'submitted_at': None, 'decided_at': None, 'decided_by': None,
                       'decision_note': '', 'telegram_user_id': 1000+user_id,
                       'chat_id': 1000+user_id, 'username': 'tester',
                       'current_plan': self.plans.get(user_id, 'NORMAL')}
            self.requests[self._next_id] = request
            self._next_id += 1
        return dict(request)

    def attach_pro_payment(self, user_id, screenshot=None, tx_hash=None, note=None):
        request = self._open(user_id)
        if request is None:
            return None
        if screenshot:
            request['screenshot'] = str(screenshot)[:256]
        if tx_hash:
            request['tx_hash'] = pro_flow.normalize_reference(tx_hash)
        if note:
            request['proof_text'] = pro_flow.merge_note(request.get('proof_text'), note)
        return dict(request)

    def submit_pro_request(self, user_id):
        request = self._open(user_id)
        if request is None:
            return None
        missing = pro_flow.missing_proof(request.get('screenshot'), request.get('tx_hash'),
                                        request.get('proof_text'))
        if missing:
            return {'missing': list(missing), **request}
        if request['status'] == pro_flow.STATUS_SUBMITTED:
            return {**request, 'resubmitted': True}
        request['status'] = pro_flow.STATUS_SUBMITTED
        request['submitted_at'] = '2026-09-10T12:05:00'
        return dict(request)

    def cancel_pro_request(self, user_id):
        request = self._open(user_id)
        if request is None:
            return None
        request['status'] = pro_flow.STATUS_CANCELLED
        return dict(request)

    def pro_request(self, request_id):
        request = self.requests.get(int(request_id))
        return dict(request) if request else None

    def count_pro_requests(self, status=None):
        return sum(1 for r in self.requests.values()
                   if status is None or r['status'] == status)

    def list_pro_requests(self, status=None, limit=8, offset=0):
        rows = [dict(r) for r in sorted(self.requests.values(), key=lambda r: -r['id'])
                if status is None or r['status'] == status]
        return rows[offset:offset+limit]

    def decide_pro_request(self, request_id, approve, admin_telegram_id, days=None, note=''):
        """Same contract as persistence: the transition happens at most once."""
        request = self.requests.get(int(request_id))
        if request is None:
            return None
        if not pro_flow.can_decide(request):
            return {**request, 'already_decided': True, 'granted_days': 0}
        granted = int(days or request['duration_days'] or 30)
        request['status'] = pro_flow.STATUS_APPROVED if approve else pro_flow.STATUS_REJECTED
        request['decided_at'] = '2026-09-10T12:10:00'
        request['decided_by'] = admin_telegram_id
        request['decision_note'] = note
        if approve:
            self.set_plan(request['user_id'], 'PRO', days=granted, actor=admin_telegram_id)
        return {**request, 'already_decided': False, 'granted_days': granted if approve else 0}

    def set_plan(self, user_id, plan, days=None, reference='', actor=None, notes=''):
        record = self.plans.get(user_id)
        self.plans[user_id] = plan
        self.plan_calls = getattr(self, 'plan_calls', [])
        self.plan_calls.append({'user_id': user_id, 'plan': plan, 'days': days, 'actor': actor,
                                'previous': record})
        return {'plan': plan, 'days': days}

    def bot_user_by_id(self, user_id):
        return {'id': user_id, 'plan': self.plans.get(user_id, 'NORMAL'), 'expires_at': None}

    def bot_system_health(self):
        return {}


def ctx(plan='PRO', user_id=1, admin=False):
    return UserContext(id=user_id, telegram_user_id=1000+user_id, chat_id=1000+user_id,
                       plan=plan, is_admin=admin)
