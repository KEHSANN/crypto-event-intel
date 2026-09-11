"""In-memory doubles for the Telegram UI tests.

FakeBotDb mirrors the parts of app/db/bot_repository.BotDatabase that the
Telegram layer calls, using the same pure rules module (app.telegram.pro_flow)
as the real repository, so the behaviour under test is the product behaviour and
not a re-implementation. It also records every call into the search backend, so a
test can prove that a message did NOT trigger a search.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.telegram import access_policy, pro_flow                      # noqa: E402
from app.telegram.plans import PLAN_NORMAL, PLAN_PRO, normalize_plan  # noqa: E402


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class FakeSettings:
    """Only the attributes the Telegram layer reads."""
    telegram_bot_token = 'test-token'
    telegram_alert_chat_id = ''
    telegram_admin_ids = (999,)
    bot_enabled = True
    bot_page_size = 5
    bot_rate_limit_per_minute = 1000
    bot_news_max_age_days = 7
    bot_search_max_age_days = 30
    bot_intel_window_days = 7
    bot_pro_default_days = 30
    bot_require_channel = False
    bot_channel_id = ''
    bot_channel_url = ''
    bot_normal_max_importance = 5.0
    bot_normal_max_priority = 'LOW'
    bot_normal_locked_teaser = True
    bot_critical_alerts_for_normal = False
    bot_critical_alert_min_priority = 'CRITICAL'
    bot_membership_ttl_seconds = 600
    heavy_min_importance = 7.0
    critical_min_importance = 5.0
    alert_min_priority = 'NORMAL'
    poll_interval = 600
    triage_batch_size = 20
    triage_models = ()
    stage_models = ()
    stage5_models = ()
    final_models = ()
    stage0_fact_model = None


DEFAULT_PREFS = {'assets': [], 'event_types': [], 'min_priority': 'LOW',
                 'realtime_enabled': True, 'stickers_enabled': True}


class FakeBotDb:
    def __init__(self, settings=None):
        self.settings = settings or FakeSettings()
        self.users = {}
        self.prefs = {}
        self.logs = []
        self.events = {}
        self.requests = {}
        self.kv = {}
        self.searches = []          # every term that reached the search backend
        self.detail_loads = []      # every event whose full detail was loaded
        self.plan_writes = []       # every set_plan call
        self._next_user = 1
        self._next_request = 1

    # ---------------------------------------------------------------- users
    def add_user(self, telegram_user_id, plan=PLAN_NORMAL, banned=False, username='tester'):
        uid = self._next_user
        self._next_user += 1
        self.users[uid] = {'id': uid, 'telegram_user_id': telegram_user_id,
                           'chat_id': telegram_user_id, 'username': username,
                           'first_name': 'Test', 'plan': normalize_plan(plan),
                           'is_banned': banned, 'created_at': None, 'last_seen_at': None,
                           'commands': 0, 'subscription_status': '', 'activated_at': None,
                           'expires_at': None, 'reference': ''}
        self.prefs[uid] = dict(DEFAULT_PREFS)
        return dict(self.users[uid])

    def upsert_bot_user(self, telegram_user_id, chat_id=None, username='', first_name='',
                        language_code=''):
        for user in self.users.values():
            if user['telegram_user_id'] == telegram_user_id:
                user['commands'] += 1
                return dict(user)
        return self.add_user(telegram_user_id, username=username or 'tester')

    def bot_user_by_id(self, user_id):
        user = self.users.get(int(user_id))
        return dict(user) if user else None

    def find_bot_user(self, needle):
        text = str(needle or '').strip().lstrip('@').lstrip('#')
        for user in self.users.values():
            if text.isdigit() and int(text) in (user['telegram_user_id'], user['id']):
                return dict(user)
            if user['username'] and user['username'].lower() == text.lower():
                return dict(user)
        return None

    def list_bot_users(self, limit=10, offset=0, plan=None, banned=None):
        rows = [dict(u) for u in self.users.values()
                if plan is None or u['plan'] == normalize_plan(plan)]
        return rows[offset:offset+limit]

    def count_bot_users(self, plan=None):
        return len([u for u in self.users.values()
                    if plan is None or u['plan'] == normalize_plan(plan)])

    def set_plan(self, user_id, plan, days=None, reference='', actor=None, notes=''):
        user = self.users.get(int(user_id))
        if user is None:
            return None
        plan = normalize_plan(plan)
        user['plan'] = plan
        self.plan_writes.append({'user_id': int(user_id), 'plan': plan, 'days': days,
                                 'actor': actor, 'reference': reference})
        if plan == PLAN_PRO:
            user['subscription_status'] = 'ACTIVE'
            user['activated_at'] = utcnow().isoformat()
            user['expires_at'] = (utcnow()+timedelta(days=int(days or 30))).isoformat() \
                if days else None
            user['reference'] = reference
        else:
            user['subscription_status'] = 'CANCELLED'
            user['expires_at'] = None
        return dict(user)

    def extend_pro(self, user_id, days, actor=None):
        return self.set_plan(user_id, PLAN_PRO, days=days, actor=actor)

    def expire_pro(self, user_id, actor=None):
        return self.set_plan(user_id, PLAN_NORMAL, actor=actor)

    def set_banned(self, user_id, banned, actor=None):
        user = self.users.get(int(user_id))
        if user is None:
            return None
        user['is_banned'] = bool(banned)
        return dict(user)

    # ---------------------------------------------------------- preferences
    def bot_prefs(self, user_id):
        return dict(self.prefs.setdefault(int(user_id), dict(DEFAULT_PREFS)))

    def set_bot_prefs(self, user_id, **values):
        self.prefs.setdefault(int(user_id), dict(DEFAULT_PREFS)).update(values)
        return self.bot_prefs(user_id)

    # ----------------------------------------------------------------- logs
    def bot_log(self, action, user_id=None, telegram_user_id=None, outcome='ok', detail=''):
        self.logs.append({'action': action, 'user_id': user_id, 'outcome': outcome,
                          'telegram_user_id': telegram_user_id, 'detail': detail,
                          'created_at': utcnow().isoformat()})

    def recent_bot_logs(self, limit=15, offset=0, user_id=None):
        rows = [r for r in reversed(self.logs)
                if user_id is None or r['user_id'] == int(user_id)]
        return rows[offset:offset+limit]

    def actions(self, name):
        return [r for r in self.logs if r['action'] == name]

    # --------------------------------------------------------------- events
    def add_event(self, event_id, importance=2.0, priority='LOW', critical=False,
                  title='Some event'):
        verdict = access_policy.classify(
            importance=importance, alert_priority=priority, is_critical=critical,
            thresholds=access_policy.AccessThresholds.from_settings(self.settings))
        self.events[int(event_id)] = {
            'access': {'importance': importance, 'alert_priority': priority,
                       'is_critical': critical, 'price_impact': 'UNKNOWN',
                       'novelty': 'NEW', 'tier': verdict.tier},
            'detail': {'event_id': int(event_id), 'title': title, 'event_type': 'REGULATION',
                       'importance': importance, 'alert_priority': priority, 'novelty': 'NEW',
                       'verdict_summary': 'Secret PRO analysis body',
                       'sources': ['https://example.com/a'], 'hosts': {},
                       'assets': {}, 'key_risks': ['risk'], 'reported_facts': [],
                       'source_count': 1, 'article_count': 1, 'has_analysis': True,
                       'created_at': utcnow().isoformat(), 'tier': verdict.tier,
                       'status': 'analysed'}}
        return self.events[int(event_id)]

    def event_access(self, event_id):
        row = self.events.get(int(event_id))
        return dict(row['access']) if row else None

    def event_detail(self, event_id):
        row = self.events.get(int(event_id))
        self.detail_loads.append(int(event_id))
        return dict(row['detail']) if row else None

    def news_feed(self, tiers, limit=5, offset=0, days=None, critical_only=False,
                  assets=None, event_types=None, locked_tier=None):
        self.last_feed_tiers = tuple(tiers)
        rows = [dict(r['detail']) for r in self.events.values()
                if r['access']['tier'] in tiers]
        return {'rows': rows[offset:offset+limit], 'has_next': False,
                'locked_count': 0 if locked_tier is None else
                len([r for r in self.events.values()
                     if r['access']['tier'] == locked_tier])}

    def related_events(self, event_type, assets, event_id, days=30, limit=5):
        return []

    def search(self, tiers, term, limit=8, days=None):
        self.searches.append(str(term))
        self.last_search_tiers = tuple(tiers)
        return {'events': [], 'assets': [], 'sources': [], 'news': []}

    def deliveries_for_user(self, user_id, limit=10, offset=0):
        return []

    def admin_recent_deliveries(self, limit=10, offset=0):
        return []

    def intelligence_summary(self, days=7):
        return {'events_7d': 0, 'analyses_7d': 0, 'critical_7d': 0,
                'by_priority': {}, 'by_type': {}}

    def is_watching(self, user_id, kind, value):
        return False

    def watchlist(self, user_id):
        return []

    def bot_system_health(self):
        return {'users_total': len(self.users), 'users_pro': self.count_bot_users(PLAN_PRO),
                'users_banned': 0, 'events_total': len(self.events), 'events_24h': 0,
                'analyses_total': 0, 'analyses_24h': 0, 'deliveries_pending': 0,
                'deliveries_sent_24h': 0, 'deliveries_dead': 0, 'access_rows': 0,
                'access_pending_fanout': 0, 'last_news_at': None, 'last_event_at': None,
                'last_analysis_at': None, 'queue': {}}

    def bot_analytics(self, days=7):
        return {'days': days, 'users_total': len(self.users),
                'users_pro': self.count_bot_users(PLAN_PRO), 'new_users': 0,
                'active_users': 0, 'by_tier': {}, 'by_priority': {}, 'by_type': {},
                'deliveries_by_kind': {}}

    def performance_report(self):
        return []

    # ------------------------------------------------- admin-configurable PRO
    def bot_setting(self, key, default=''):
        return self.kv.get(key, default)

    def set_bot_setting(self, key, value, actor=None):
        self.kv[key] = str(value)
        return self.kv[key]

    def pro_config(self):
        fallback = int(getattr(self.settings, 'bot_pro_default_days', 30) or 30)
        try:
            price = float(self.kv.get(pro_flow.KEY_PRICE) or 0)
        except (TypeError, ValueError):
            price = 0.0
        try:
            days = int(self.kv.get(pro_flow.KEY_DURATION) or 0)
        except (TypeError, ValueError):
            days = 0
        return {'price': price,
                'currency': (self.kv.get(pro_flow.KEY_CURRENCY) or 'USD').upper(),
                'wallet': self.kv.get(pro_flow.KEY_WALLET) or '',
                'network': self.kv.get(pro_flow.KEY_NETWORK) or '',
                'duration_days': days or fallback,
                'note': self.kv.get(pro_flow.KEY_NOTE) or ''}

    def set_pro_config(self, actor=None, **values):
        mapping = {'price': pro_flow.KEY_PRICE, 'currency': pro_flow.KEY_CURRENCY,
                   'wallet': pro_flow.KEY_WALLET, 'network': pro_flow.KEY_NETWORK,
                   'duration_days': pro_flow.KEY_DURATION, 'note': pro_flow.KEY_NOTE}
        unknown = set(values)-set(mapping)
        if unknown:
            raise ValueError('unsupported setting: '+', '.join(sorted(unknown)))
        for name, raw in values.items():
            if name == 'price':
                raw = f'{float(raw):.2f}'
            elif name == 'duration_days':
                days = int(raw)
                if days <= 0:
                    raise ValueError('duration must be at least one day')
                raw = str(days)
            self.kv[mapping[name]] = str(raw)
        return self.pro_config()

    # ---------------------------------------------------------- PRO requests
    def _request_dict(self, request):
        if request is None:
            return None
        data = dict(request)
        user = self.users.get(request['user_id'])
        if user:
            data.update({'telegram_user_id': user['telegram_user_id'],
                         'chat_id': user['chat_id'], 'username': user['username'],
                         'first_name': user['first_name'], 'current_plan': user['plan']})
        return data

    def pro_request(self, request_id):
        return self._request_dict(self.requests.get(int(request_id)))

    def open_pro_request(self, user_id):
        for request in sorted(self.requests.values(), key=lambda r: -r['id']):
            if request['user_id'] == int(user_id) and \
                    request['status'] in pro_flow.OPEN_STATUSES:
                return self._request_dict(request)
        return None

    def create_pro_request(self, user_id):
        existing = self.open_pro_request(user_id)
        if existing:
            return existing
        if int(user_id) not in self.users:
            return None
        config = self.pro_config()
        rid = self._next_request
        self._next_request += 1
        self.requests[rid] = {
            'id': rid, 'user_id': int(user_id), 'plan_requested': PLAN_PRO,
            'status': pro_flow.STATUS_PENDING, 'price_expected': config['price'],
            'price_currency': config['currency'], 'wallet': config['wallet'],
            'duration_days': config['duration_days'], 'tx_hash': '', 'screenshot': '',
            'created_at': utcnow().isoformat(), 'submitted_at': None, 'decided_at': None,
            'decided_by': None, 'decision_note': ''}
        self.bot_log('pro_request_open', user_id=int(user_id))
        return self._request_dict(self.requests[rid])

    def _open_pending(self, user_id):
        for request in sorted(self.requests.values(), key=lambda r: -r['id']):
            if request['user_id'] == int(user_id) and \
                    request['status'] == pro_flow.STATUS_PENDING:
                return request
        return None

    def attach_pro_payment(self, user_id, screenshot=None, tx_hash=None):
        request = self._open_pending(user_id)
        if request is None:
            return None
        if screenshot:
            request['screenshot'] = str(screenshot)
        if tx_hash:
            request['tx_hash'] = pro_flow.clean_tx_hash(tx_hash)
        return self._request_dict(request)

    def submit_pro_request(self, user_id):
        request = self._open_pending(user_id)
        if request is None:
            return None
        missing = pro_flow.missing_proof(request['screenshot'], request['tx_hash'])
        if missing:
            data = self._request_dict(request)
            data['missing'] = list(missing)
            return data
        request['status'] = pro_flow.STATUS_SUBMITTED
        request['submitted_at'] = utcnow().isoformat()
        return self._request_dict(request)

    def cancel_pro_request(self, user_id):
        for request in sorted(self.requests.values(), key=lambda r: -r['id']):
            if request['user_id'] == int(user_id) and \
                    request['status'] in pro_flow.OPEN_STATUSES:
                request['status'] = pro_flow.STATUS_CANCELLED
                request['decided_at'] = utcnow().isoformat()
                return self._request_dict(request)
        return None

    def list_pro_requests(self, status=None, limit=8, offset=0):
        rows = [self._request_dict(r) for r in sorted(self.requests.values(),
                                                      key=lambda r: -r['id'])
                if status is None or r['status'] == pro_flow.normalize_status(status)]
        return rows[offset:offset+limit]

    def count_pro_requests(self, status=None):
        return len([r for r in self.requests.values()
                    if status is None or r['status'] == pro_flow.normalize_status(status)])

    def decide_pro_request(self, request_id, approve, admin_telegram_id, days=None, note=''):
        request = self.requests.get(int(request_id))
        if request is None:
            return None
        if not pro_flow.can_decide(request):
            data = self._request_dict(request)
            data['already_decided'] = True
            data['granted_days'] = 0
            return data
        granted = int(days or request['duration_days'] or
                      getattr(self.settings, 'bot_pro_default_days', 30))
        request['status'] = pro_flow.STATUS_APPROVED if approve else pro_flow.STATUS_REJECTED
        request['decided_at'] = utcnow().isoformat()
        request['decided_by'] = int(admin_telegram_id)
        request['decision_note'] = str(note or '')
        self.bot_log('pro_request_approve' if approve else 'pro_request_reject',
                     user_id=request['user_id'], telegram_user_id=admin_telegram_id)
        if approve:
            self.set_plan(request['user_id'], PLAN_PRO, days=granted,
                          actor=admin_telegram_id, reference=f'pro-request#{request_id}')
        data = self._request_dict(request)
        data['already_decided'] = False
        data['granted_days'] = granted if approve else 0
        return data


def build_service(db=None, settings=None):
    from app.telegram.service import BotService
    settings = settings or FakeSettings()
    db = db or FakeBotDb(settings)
    return BotService(settings, db), db


def build_admin(db=None, settings=None):
    from app.telegram.admin import AdminService
    settings = settings or FakeSettings()
    db = db or FakeBotDb(settings)
    return AdminService(settings, db), db


def context_for(service, db, plan=PLAN_NORMAL, telegram_user_id=1000, admin=False):
    if admin:
        telegram_user_id = list(FakeSettings.telegram_admin_ids)[0]
    db.add_user(telegram_user_id, plan=plan)
    return service.context(telegram_user_id, chat_id=telegram_user_id, username='tester')
