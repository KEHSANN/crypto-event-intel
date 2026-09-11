"""Behavioural tests for the NeuroPulse Telegram subsystem.

No database and no python-telegram-bot required: the policy, anti-spam,
authorization, rendering and dispatch layers are pure. The fake repository below
implements exactly the methods the service and dispatcher call, so it also
documents that interface.

Run with pytest, or directly:  python tests/test_bot_policy.py
"""
import asyncio
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.telegram import access_policy, antispam, keyboards, stickers, views
from app.telegram.access_policy import (TIER_PRO_ONLY, TIER_PUBLIC, AccessThresholds, classify,
                                        can_see_event, classify_pipeline_output,
                                        critical_recipient_plans, should_push)
from app.telegram.callbacks import CallbackCodec, CallbackError
from app.telegram.dispatcher import AlertDispatcher
from app.telegram.plans import PLAN_NORMAL, PLAN_PRO, PLANS, normalize_plan
from app.telegram.ratelimit import RateLimiter
from app.telegram.service import BotService

NOW = datetime(2026, 3, 1, 12, 0, 0)


class Settings:
    """Only the attributes the bot subsystem reads."""
    bot_enabled = True
    telegram_admin_ids = (900001,)
    bot_normal_max_importance = 5.0
    bot_normal_max_priority = 'LOW'
    bot_normal_locked_teaser = True
    bot_critical_alerts_for_normal = False
    bot_critical_alert_min_priority = 'CRITICAL'
    bot_require_channel = False
    bot_channel_id = '@neuropulse'
    bot_channel_url = 'https://t.me/neuropulse'
    bot_membership_ttl_seconds = 600
    bot_stickers_enabled = False
    bot_sticker_ids = {}
    bot_rate_limit_per_minute = 20
    bot_page_size = 5
    bot_news_max_age_days = 7
    bot_search_max_age_days = 30
    bot_intel_window_days = 7
    bot_dispatch_interval_seconds = 20
    bot_dispatch_batch = 25
    bot_delivery_max_attempts = 8
    bot_pro_default_days = 30
    heavy_min_importance = 7.0
    critical_min_importance = 5.0
    alert_min_priority = 'NORMAL'


class FakeDB:
    def __init__(self):
        self.users = {}
        self.prefs = {}
        self.events = {}
        self.access = {}
        self.deliveries = []
        self.logs = []
        self.memberships = {}
        self.watch = {}
        self.next_user_id = 1
        self.next_delivery_id = 1

    # ---- users
    def add_user(self, telegram_user_id, plan=PLAN_NORMAL, banned=False):
        user = {'id': self.next_user_id, 'telegram_user_id': telegram_user_id,
                'chat_id': telegram_user_id, 'username': 'u%d' % telegram_user_id,
                'first_name': '', 'plan': plan, 'is_banned': banned,
                'created_at': NOW.isoformat(), 'last_seen_at': NOW.isoformat(), 'commands': 1,
                'subscription_status': 'ACTIVE' if plan == PLAN_PRO else '',
                'activated_at': NOW.isoformat() if plan == PLAN_PRO else None,
                'expires_at': (NOW+timedelta(days=30)).isoformat() if plan == PLAN_PRO else None,
                'reference': ''}
        self.users[telegram_user_id] = user
        self.prefs[user['id']] = dict(assets=[], event_types=[], min_priority='LOW',
                                      realtime_enabled=True, stickers_enabled=True)
        self.next_user_id += 1
        return user

    def upsert_bot_user(self, telegram_user_id, **kw):
        return self.users.get(telegram_user_id) or self.add_user(telegram_user_id)

    def bot_prefs(self, user_id):
        return dict(self.prefs.setdefault(user_id, dict(assets=[], event_types=[],
                                                       min_priority='LOW', realtime_enabled=True,
                                                       stickers_enabled=True)))

    def set_bot_prefs(self, user_id, **values):
        self.prefs.setdefault(user_id, {}).update(values)
        return self.bot_prefs(user_id)

    def bot_log(self, action, **kw):
        self.logs.append(dict(action=action, **kw))

    # ---- events / access
    def add_event(self, event_id, importance, priority, price_impact='UNKNOWN', critical=False,
                  event_type='SECURITY_INCIDENT', title='Exploit drains a bridge',
                  has_analysis=True, thresholds=None):
        verdict = classify(importance, priority, is_critical=critical, price_impact=price_impact,
                          thresholds=thresholds or AccessThresholds.from_settings(Settings))
        fingerprint = antispam.material_fingerprint(priority, importance, [], critical, 'REPORTED')
        self.access[event_id] = {'event_id': event_id, 'analysis_id': 10+event_id,
                                 'tier': verdict.tier, 'importance': float(importance),
                                 'alert_priority': verdict.alert_priority,
                                 'price_impact': price_impact, 'novelty': 'NEW',
                                 'is_critical': critical, 'has_analysis': has_analysis,
                                 'fingerprint': fingerprint, 'reasons': list(verdict.reasons),
                                 'fanout_status': 'pending'}
        self.events[event_id] = {
            'event_id': event_id, 'title': title, 'event_type': event_type,
            'entity': 'BridgeCo', 'status': 'REPORTED', 'assets_list': ['CRO'],
            'article_count': 4, 'source_count': 4, 'created_at': NOW.isoformat(),
            'updated_at': NOW.isoformat(), 'importance': float(importance),
            'alert_priority': verdict.alert_priority, 'alert_score': 8.4,
            'price_impact': price_impact, 'novelty': 'NEW', 'is_critical': critical,
            'tier': verdict.tier, 'has_analysis': has_analysis, 'asset_scope': 'KNOWN',
            'assets': {'CRO': {'direction': 'BEARISH', 'price_impact': price_impact,
                               'relation': 'DIRECT', 'mechanism': 'Bridge funds moved out',
                               'market_impact': 'Possible sell pressure', 'risks': 'Funds may return'}},
            'verdict_summary': 'A bridge lost custody of user funds.',
            'cross_check_notes': 'Single publisher so far.',
            'key_risks': ['Recovery could reverse the loss'],
            'reported_facts': [{'article_id': 1, 'quote': 'funds were drained'}],
            'sources': ['https://example.com/a'], 'hosts': {'https://example.com/a': 'example.com'},
            'analysis_id': 10+event_id, 'access_reasons': list(verdict.reasons)}
        return self.access[event_id]

    def event_access(self, event_id):
        return self.access.get(int(event_id))

    def event_detail(self, event_id):
        return self.events.get(int(event_id))

    def news_feed(self, tiers, limit=5, offset=0, days=None, critical_only=False, assets=None,
                  event_types=None, min_priority=None, term=None, locked_tier=None):
        rows = []
        for event_id, access in sorted(self.access.items(), reverse=True):
            if access['tier'] not in tiers:
                continue
            if critical_only and not access['is_critical'] and access['alert_priority'] != 'CRITICAL':
                continue
            event = self.events[event_id]
            rows.append({'event_id': event_id, 'title': event['title'],
                         'event_type': event['event_type'], 'importance': access['importance'],
                         'alert_priority': access['alert_priority'], 'tier': access['tier'],
                         'price_impact': access['price_impact'], 'novelty': access['novelty'],
                         'is_critical': access['is_critical'],
                         'has_analysis': access['has_analysis'], 'article_count': 4,
                         'source_count': 4, 'created_at': event['created_at'],
                         'updated_at': event['updated_at'], 'locked': False})
        locked = sum(1 for a in self.access.values() if locked_tier and a['tier'] == locked_tier)
        window = rows[offset:offset+limit]
        return {'rows': window, 'has_next': len(rows) > offset+limit, 'locked_count': locked}

    def search(self, tiers, term, limit=8, days=None):
        rows = self.news_feed(tiers, limit=limit)['rows']
        hit = [r for r in rows if term.lower() in str(r['title']).lower()]
        return {'events': hit, 'assets': [], 'sources': [], 'news': []}

    def related_events(self, event_type, assets, exclude_id, days=30, limit=3):
        return []

    def intelligence_summary(self, days=7):
        return {'events_7d': len(self.events), 'analyses_7d': len(self.events), 'critical_7d': 1,
                'by_priority': {'CRITICAL': 1}, 'by_type': {'SECURITY_INCIDENT': 1}}

    # ---- watchlist
    def watchlist(self, user_id):
        return [{'kind': k, 'value': v} for k, v in self.watch.get(user_id, [])]

    def watch_add(self, user_id, kind, value):
        items = self.watch.setdefault(user_id, [])
        pair = (str(kind).upper(), str(value))
        if pair in items:
            return False
        items.append(pair)
        return True

    def watch_remove(self, user_id, kind, value):
        items = self.watch.setdefault(user_id, [])
        pair = (str(kind).upper(), str(value))
        if pair in items:
            items.remove(pair)
            return True
        return False

    def is_watching(self, user_id, kind, value):
        return (str(kind).upper(), str(value)) in self.watch.get(user_id, [])

    # ---- membership
    def membership(self, user_id, channel, ttl_seconds=600):
        return self.memberships.get((user_id, channel))

    def set_membership(self, user_id, channel, is_member, status=''):
        row = {'is_member': bool(is_member), 'status': status, 'fresh': True,
               'checked_at': NOW.isoformat()}
        self.memberships[(user_id, channel)] = row
        return row

    # ---- delivery queue
    def pending_access_fanout(self, limit=25):
        return [dict(a) for a in self.access.values()
                if a['fanout_status'] == 'pending' and a['alert_priority'] != 'NONE'][:limit]

    def mark_fanout(self, event_id, status='done'):
        self.access[int(event_id)]['fanout_status'] = status
        return True

    def recipients_for_dispatch(self, plans, limit=5000):
        out = []
        for user in self.users.values():
            if normalize_plan(user['plan']) not in [normalize_plan(p) for p in plans]:
                continue
            if user['is_banned']:
                continue
            prefs = self.bot_prefs(user['id'])
            out.append({'id': user['id'], 'chat_id': user['chat_id'],
                        'telegram_user_id': user['telegram_user_id'],
                        'plan': normalize_plan(user['plan']), 'assets': prefs['assets'],
                        'event_types': prefs['event_types'],
                        'min_priority': prefs['min_priority'],
                        'realtime_enabled': prefs['realtime_enabled'],
                        'stickers_enabled': prefs['stickers_enabled'],
                        'watch': self.watch.get(user['id'], [])})
        return out

    def last_delivery(self, user_id, event_id):
        rows = [d for d in self.deliveries if d['user_id'] == user_id and d['event_id'] == event_id]
        return dict(rows[-1]) if rows else None

    def enqueue_delivery(self, user_id, event_id, fingerprint, priority='NONE', kind='NEW',
                         analysis_id=None):
        for row in self.deliveries:
            if (row['user_id'], row['event_id'], row['fingerprint']) == (user_id, event_id, fingerprint):
                return None
        user = next(u for u in self.users.values() if u['id'] == user_id)
        row = {'id': self.next_delivery_id, 'user_id': user_id, 'event_id': event_id,
               'analysis_id': analysis_id, 'fingerprint': fingerprint, 'priority': priority,
               'kind': kind, 'status': 'pending', 'attempts': 0,
               'chat_id': user['chat_id'], 'plan': normalize_plan(user['plan']),
               'stickers_enabled': True}
        self.deliveries.append(row)
        self.next_delivery_id += 1
        return row['id']

    def due_deliveries(self, limit=20):
        return [dict(d) for d in self.deliveries if d['status'] == 'pending'][:limit]

    def finish_delivery(self, delivery_id, sent, error='', max_attempts=8):
        for row in self.deliveries:
            if row['id'] == delivery_id:
                row['status'] = 'sent' if sent else 'pending'
                row['attempts'] += 1
                return row['status']
        return None

    def suppress_delivery(self, delivery_id, reason=''):
        for row in self.deliveries:
            if row['id'] == delivery_id:
                row['status'] = 'suppressed'
                return 'suppressed'
        return None

    def deliveries_for_user(self, user_id, limit=10, offset=0):
        return [{'event_id': d['event_id'], 'title': self.events[d['event_id']]['title'],
                 'priority': d['priority'], 'kind': d['kind'], 'status': d['status'],
                 'created_at': NOW.isoformat(), 'sent_at': None}
                for d in self.deliveries if d['user_id'] == user_id][:limit]


class Sender:
    def __init__(self, ok=True):
        self.ok = ok
        self.sent = []

    async def __call__(self, chat_id, text, keyboard=None, sticker=None):
        self.sent.append({'chat_id': chat_id, 'text': text, 'keyboard': keyboard,
                          'sticker': sticker})
        return self.ok


class FakeMembership:
    def __init__(self, member=True):
        self.member = member
        self.calls = 0

    async def check(self, telegram_user_id, channel):
        self.calls += 1
        from app.telegram.membership import MembershipResult
        return MembershipResult(self.member, 'member' if self.member else 'left')


def service(db, settings=None, membership=None):
    return BotService(settings or Settings, db, membership=membership)


THRESHOLDS = AccessThresholds.from_settings(Settings)


# ---------------------------------------------------------------- 1. two plans
def test_only_two_plans_exist():
    assert PLANS == (PLAN_NORMAL, PLAN_PRO)
    for bogus in ('FREE', 'ELITE', 'PREMIUM', 'premium', '', None, 'pro '):
        assert normalize_plan(bogus) in PLANS
    assert normalize_plan('PREMIUM') == PLAN_NORMAL
    assert normalize_plan('pro ') == PLAN_PRO


# ------------------------------------------------ 2. NORMAL sees only low news
def test_normal_sees_low_importance_only():
    low = classify(3.0, 'LOW', thresholds=THRESHOLDS)
    assert low.tier == TIER_PUBLIC and can_see_event(PLAN_NORMAL, low)
    for importance, priority in ((6.0, 'NORMAL'), (8.0, 'HIGH'), (9.5, 'CRITICAL')):
        verdict = classify(importance, priority, thresholds=THRESHOLDS)
        assert verdict.tier == TIER_PRO_ONLY
        assert not can_see_event(PLAN_NORMAL, verdict)


def test_pro_sees_every_tier():
    for importance, priority in ((1.0, 'NONE'), (3.0, 'LOW'), (6.0, 'NORMAL'),
                                 (8.0, 'HIGH'), (9.5, 'CRITICAL')):
        verdict = classify(importance, priority, thresholds=THRESHOLDS)
        assert can_see_event(PLAN_PRO, verdict)
    assert access_policy.can_see_full_analysis(PLAN_PRO)
    assert not access_policy.can_see_full_analysis(PLAN_NORMAL)


# -------------------------------- 3 & 13. importance is not price impact
def test_importance_eight_with_low_price_impact_stays_pro_only():
    verdict = classify(8.0, 'HIGH', price_impact='LOW', thresholds=THRESHOLDS)
    assert verdict.tier == TIER_PRO_ONLY
    assert not can_see_event(PLAN_NORMAL, verdict)
    assert can_see_event(PLAN_PRO, verdict)
    assert verdict.price_impact == 'LOW'


def test_price_impact_never_changes_access():
    tiers = {classify(8.0, 'HIGH', price_impact=impact, thresholds=THRESHOLDS).tier
             for impact in ('LOW', 'MEDIUM', 'HIGH', 'EXTREME', 'UNKNOWN')}
    assert tiers == {TIER_PRO_ONLY}
    tiers = {classify(2.0, 'LOW', price_impact=impact, thresholds=THRESHOLDS).tier
             for impact in ('LOW', 'MEDIUM', 'HIGH', 'EXTREME', 'UNKNOWN')}
    assert tiers == {TIER_PUBLIC}


def test_high_priority_alone_hides_a_low_importance_event():
    verdict = classify(3.0, 'HIGH', thresholds=THRESHOLDS)
    assert verdict.tier == TIER_PRO_ONLY


def test_analyst_critical_flag_forces_pro_only():
    verdict = classify(2.0, 'LOW', is_critical=True, thresholds=THRESHOLDS)
    assert verdict.tier == TIER_PRO_ONLY


def test_thresholds_are_configurable():
    loose = AccessThresholds(normal_max_importance=9.0, normal_max_priority='HIGH')
    assert classify(8.0, 'HIGH', thresholds=loose).tier == TIER_PUBLIC
    assert classify(9.5, 'CRITICAL', thresholds=loose).tier == TIER_PRO_ONLY


def test_classify_reads_real_pipeline_output():
    heavy = {'event_importance': 8, 'is_critical': False,
             'assets': {'CRO': {'price_impact': 'LOW', 'relation': 'DIRECT'}},
             'alert': {'priority': 'HIGH', 'score': 7.1,
                       'breakdown': {'importance': 8, 'price_impact': 'LOW', 'novelty': 'NEW'}}}
    verdict = classify_pipeline_output(heavy=heavy, thresholds=THRESHOLDS)
    assert (verdict.tier, verdict.alert_priority, verdict.price_impact) == (TIER_PRO_ONLY, 'HIGH', 'LOW')


def test_event_without_analysis_is_public_news():
    """No Heavy Analysis means the Alert Policy never flagged it: low-importance news."""
    verdict = classify_pipeline_output(heavy={}, alert={}, event_importance=3.4,
                                      thresholds=THRESHOLDS)
    assert verdict.alert_priority == 'NONE' and verdict.tier == TIER_PUBLIC


# ------------------------------------------------- 7. who receives a critical
def test_critical_recipients_are_configurable():
    assert critical_recipient_plans(THRESHOLDS) == (PLAN_PRO,)
    public = AccessThresholds(critical_alerts_for_normal=True)
    assert set(critical_recipient_plans(public)) == {PLAN_PRO, PLAN_NORMAL}


def test_push_eligibility():
    critical = classify(9.0, 'CRITICAL', thresholds=THRESHOLDS)
    high = classify(8.0, 'HIGH', thresholds=THRESHOLDS)
    assert should_push(PLAN_PRO, critical, THRESHOLDS)
    assert should_push(PLAN_PRO, high, THRESHOLDS)
    assert not should_push(PLAN_NORMAL, critical, THRESHOLDS)
    public = AccessThresholds(critical_alerts_for_normal=True)
    assert should_push(PLAN_NORMAL, critical, public)
    assert not should_push(PLAN_NORMAL, high, public)
    assert not should_push(PLAN_PRO, high, THRESHOLDS, user_min_priority='CRITICAL')
    assert should_push(PLAN_PRO, critical, THRESHOLDS, realtime_enabled=False)
    assert not should_push(PLAN_PRO, high, THRESHOLDS, realtime_enabled=False)


# --------------------------------------------------------------- 14. anti-spam
def test_same_event_is_not_delivered_twice():
    fingerprint = antispam.material_fingerprint('HIGH', 8.0, [], False, 'REPORTED')
    first = antispam.decide(None, 'HIGH', fingerprint)
    assert first.send and first.kind == antispam.KIND_NEW
    repeat = antispam.decide({'priority': 'HIGH', 'fingerprint': fingerprint}, 'HIGH', fingerprint)
    assert not repeat.send and repeat.kind == antispam.KIND_SUPPRESSED


def test_material_update_and_escalation_notify():
    before = antispam.material_fingerprint('HIGH', 8.0, [], False, 'REPORTED')
    after = antispam.material_fingerprint('HIGH', 8.0, ['loss_amount'], False, 'REPORTED')
    update = antispam.decide({'priority': 'HIGH', 'fingerprint': before}, 'HIGH', after)
    assert update.send and update.kind == antispam.KIND_UPDATE
    escalated = antispam.decide({'priority': 'HIGH', 'fingerprint': before}, 'CRITICAL', before)
    assert escalated.send and escalated.kind == antispam.KIND_CRITICAL
    critical_update = antispam.decide({'priority': 'CRITICAL', 'fingerprint': before},
                                      'CRITICAL', after, is_critical=True)
    assert critical_update.send and critical_update.kind == antispam.KIND_CRITICAL_UPDATE


def test_fingerprint_ignores_volatile_noise():
    a = antispam.material_fingerprint('HIGH', 8.0, ['x'], False, 'REPORTED')
    b = antispam.material_fingerprint('HIGH', 8.2, ['x'], False, 'REPORTED')
    assert a == b                                  # model jitter is not new information
    c = antispam.material_fingerprint('HIGH', 9.0, ['x'], False, 'REPORTED')
    assert a != c


# ---------------------------------------- 4/6. critical becomes a real message
def test_critical_event_is_pushed_as_a_telegram_message():
    db = FakeDB()
    db.add_user(1001, PLAN_PRO)
    db.add_event(7, 9.0, 'CRITICAL', price_impact='HIGH', critical=True)
    sender = Sender()
    dispatcher = AlertDispatcher(Settings, db, sender)
    queued = dispatcher.fanout()
    sent = asyncio.run(dispatcher.deliver())
    assert queued == 1 and sent == 1
    message = sender.sent[0]['text']
    assert '🚨 <b>CRITICAL EVENT</b>' in message
    assert 'NeuroPulse' in message and 'Importance: 9.0/10' in message
    assert 'Priority: CRITICAL' in message and 'Why it matters' in message
    assert 'Key Risks' in message and 'Sources: 4' in message
    labels = [b[0] for row in sender.sent[0]['keyboard'] for b in row]
    assert '🔎 Full Analysis' in labels and '👁 Watch Event' in labels


def test_dispatch_is_idempotent_across_replays():
    db = FakeDB()
    db.add_user(1001, PLAN_PRO)
    db.add_event(7, 9.0, 'CRITICAL', critical=True)
    sender = Sender()
    dispatcher = AlertDispatcher(Settings, db, sender)
    asyncio.run(dispatcher.pump())
    db.access[7]['fanout_status'] = 'pending'          # simulate a crash + replay
    asyncio.run(dispatcher.pump())
    assert len(sender.sent) == 1


def test_normal_user_never_receives_a_high_priority_push():
    db = FakeDB()
    db.add_user(2002, PLAN_NORMAL)
    db.add_event(8, 8.0, 'HIGH', price_impact='LOW')
    sender = Sender()
    assert AlertDispatcher(Settings, db, sender).fanout() == 0
    assert asyncio.run(AlertDispatcher(Settings, db, sender).deliver()) == 0


def test_normal_critical_push_hides_pro_detail_when_enabled():
    class Public(Settings):
        bot_critical_alerts_for_normal = True
    db = FakeDB()
    db.add_user(2002, PLAN_NORMAL)
    db.add_event(9, 9.0, 'CRITICAL', critical=True)
    sender = Sender()
    dispatcher = AlertDispatcher(Public, db, sender)
    dispatcher.fanout()
    asyncio.run(dispatcher.deliver())
    assert len(sender.sent) == 1
    text = sender.sent[0]['text']
    assert 'CRITICAL EVENT' in text
    assert 'Key Risks' not in text                     # full analysis stays PRO
    assert 'Full analysis' in text
    labels = [b[0] for row in sender.sent[0]['keyboard'] for b in row]
    assert '🔎 Full Analysis' not in labels and '💳 Upgrade to PRO' in labels


def test_custom_filters_restrict_but_watchlist_lets_through():
    db = FakeDB()
    user = db.add_user(3003, PLAN_PRO)
    db.set_bot_prefs(user['id'], assets=['BTC'])
    db.add_event(11, 9.0, 'CRITICAL', critical=True)    # event is about CRO
    dispatcher = AlertDispatcher(Settings, db, Sender())
    assert dispatcher.fanout() == 0
    db.watch_add(user['id'], 'ASSET', 'CRO')
    db.access[11]['fanout_status'] = 'pending'
    assert dispatcher.fanout() == 1


# ------------------------------------------------- 2. news browser projections
def test_normal_feed_shows_a_teaser_without_any_content():
    db = FakeDB()
    db.add_user(4004, PLAN_NORMAL)
    db.add_event(20, 2.0, 'LOW', title='Minor listing update')
    db.add_event(21, 9.0, 'CRITICAL', critical=True, title='Secret bridge exploit details')
    svc = service(db)
    ctx = svc.context(4004)
    feed = svc.news(ctx)
    ids = {row['event_id'] for row in feed['rows']}
    assert ids == {20} and feed['locked_count'] == 1
    text = views.news_page(feed['rows'], ctx.plan, locked_count=feed['locked_count'])
    assert 'Secret bridge exploit details' not in text
    assert '1 important event(s) available for PRO users' in text


def test_normal_cannot_open_a_pro_only_event():
    db = FakeDB()
    db.add_user(4004, PLAN_NORMAL)
    db.add_event(21, 8.0, 'HIGH', price_impact='LOW', title='Regulator opens a probe')
    svc = service(db)
    ctx = svc.context(4004)
    text, allowed, detail = svc.event_view(ctx, 21)
    assert not allowed and detail is None
    assert 'Regulator opens a probe' not in text
    assert access_policy.LOCKED_TEASER in text
    assert 'PRO feature' in svc.full_analysis(ctx, 21) or 'PRO' in svc.full_analysis(ctx, 21)


def test_pro_gets_full_analysis_with_every_required_field():
    db = FakeDB()
    db.add_user(5005, PLAN_PRO)
    db.add_event(22, 8.0, 'HIGH', price_impact='LOW')
    svc = service(db)
    ctx = svc.context(5005)
    text = svc.full_analysis(ctx, 22)
    for needle in ('Importance', 'Alert Priority', 'Novelty', 'Asset Exposure', 'Price Impact',
                   'Mechanism', 'Counter-risk', 'Key Risks', 'Evidence', 'Sources'):
        assert needle in text, needle


def test_public_projection_strips_analysis_fields():
    db = FakeDB()
    db.add_event(23, 2.0, 'LOW')
    projection = BotService.public_projection(db.event_detail(23))
    for leaked in ('verdict_summary', 'assets', 'key_risks', 'reported_facts', 'sources',
                   'cross_check_notes'):
        assert leaked not in projection


# --------------------------------------------------------- 8. channel gate
def test_channel_requirement_off_grants_access():
    db = FakeDB()
    db.add_user(6006)
    svc = service(db, Settings, FakeMembership(member=False))
    ctx = svc.context(6006)
    assert asyncio.run(svc.guard(ctx)) is None


def test_channel_requirement_on_with_member_grants_access():
    class Gated(Settings):
        bot_require_channel = True
    db = FakeDB()
    db.add_user(6006)
    svc = service(db, Gated, FakeMembership(member=True))
    ctx = svc.context(6006)
    assert asyncio.run(svc.guard(ctx)) is None


def test_channel_requirement_on_with_non_member_blocks():
    class Gated(Settings):
        bot_require_channel = True
    db = FakeDB()
    db.add_user(6006)
    svc = service(db, Gated, FakeMembership(member=False))
    ctx = svc.context(6006)
    gate = asyncio.run(svc.guard(ctx))
    assert gate is not None and gate.kind == 'membership'
    assert 'Channel Membership Required' in gate.message
    labels = [b[0] for row in gate.keyboard for b in row]
    assert '📢 Join Channel' in labels and '✅ Check Membership' in labels


def test_admin_is_exempt_from_the_channel_gate():
    class Gated(Settings):
        bot_require_channel = True
    db = FakeDB()
    db.add_user(900001)
    svc = service(db, Gated, FakeMembership(member=False))
    ctx = svc.context(900001)
    assert ctx.is_admin
    assert asyncio.run(svc.membership_gate(ctx)) is None


def test_membership_failure_does_not_grant_access():
    class Gated(Settings):
        bot_require_channel = True

    class Broken:
        async def check(self, *_a):
            from app.telegram.membership import MembershipResult
            return MembershipResult(False, 'unknown', 'TimeoutError')
    db = FakeDB()
    db.add_user(6007)
    svc = service(db, Gated, Broken())
    gate = asyncio.run(svc.guard(svc.context(6007)))
    assert gate is not None and gate.kind == 'membership'


# --------------------------------------------------------- 10. admin panel
def test_admin_panel_denied_for_a_normal_user():
    db = FakeDB()
    db.add_user(7007, PLAN_NORMAL)
    svc = service(db)
    ctx = svc.context(7007)
    gate = asyncio.run(svc.guard(ctx, admin=True))
    assert gate is not None and gate.kind == 'admin'
    assert 'Unknown command' in gate.message           # panel existence is not leaked
    assert any(entry['action'] == 'admin_denied' for entry in db.logs)


def test_admin_panel_denied_for_a_pro_user():
    db = FakeDB()
    db.add_user(7008, PLAN_PRO)
    svc = service(db)
    assert asyncio.run(svc.guard(svc.context(7008), admin=True)) is not None


def test_admin_panel_allowed_for_configured_admin_id():
    db = FakeDB()
    db.add_user(900001, PLAN_NORMAL)
    svc = service(db)
    ctx = svc.context(900001)
    assert ctx.is_admin
    assert asyncio.run(svc.guard(ctx, admin=True)) is None


def test_banned_user_is_stopped_before_anything_else():
    db = FakeDB()
    db.add_user(7009, PLAN_PRO, banned=True)
    svc = service(db)
    gate = asyncio.run(svc.guard(svc.context(7009)))
    assert gate is not None and gate.kind == 'banned'


# ------------------------------------------------------------ 15. security
def test_callback_signature_rejects_forgery():
    codec = CallbackCodec('token-A')
    payload = codec.encode('adm', 'pro_on', '5')
    assert codec.decode(payload).args == ('pro_on', '5')
    other = CallbackCodec('token-B')
    try:
        other.decode(payload)
        assert False, 'a foreign signature must be rejected'
    except CallbackError:
        pass
    try:
        codec.decode('adm:pro_on:5:deadbeef00')
        assert False, 'a forged signature must be rejected'
    except CallbackError:
        pass


def test_callback_payload_fits_telegram_limit():
    codec = CallbackCodec('token')
    for action, args in (('ev', ('123456',)), ('adm', ('activity', '999999')),
                         ('watch', ('event', '123456'))):
        assert len(codec.encode(action, *args).encode()) <= 64


def test_rate_limiter_blocks_a_flood():
    clock = [0.0]
    limiter = RateLimiter(per_minute=6, burst=3, clock=lambda: clock[0])
    assert [limiter.allow(1) for _ in range(3)] == [True, True, True]
    assert limiter.allow(1) is False
    assert limiter.allow(2) is True                    # per-user, not global
    clock[0] += 60
    assert limiter.allow(1) is True


def test_redaction_keeps_secrets_out_of_logs():
    from app.telegram.redaction import redact
    text = redact('failed with TELEGRAM_BOT_TOKEN=123456:AAH-verySecretValueHere')
    assert 'verySecret' not in text and 'redacted' in text


def test_stickers_are_optional_and_single():
    assert stickers.sticker_for('CRITICAL', 'SECURITY_INCIDENT', Settings) == ''

    class WithStickers(Settings):
        bot_stickers_enabled = True
        bot_sticker_ids = {'CRITICAL': 'sticker-critical', 'SECURITY_INCIDENT': 'sticker-security'}
    chosen = stickers.sticker_for('CRITICAL', 'SECURITY_INCIDENT', WithStickers)
    assert chosen == 'sticker-critical'                # exactly one, priority wins
    assert stickers.sticker_for('CRITICAL', 'X', WithStickers, user_enabled=False) == ''
    assert stickers.priority_emoji('CRITICAL') == '🚨'
    assert stickers.priority_emoji('HIGH') == '🔥'
    assert stickers.priority_emoji('NORMAL') == '🟡'
    assert stickers.type_emoji('SECURITY_INCIDENT') == '🔐'
    assert stickers.type_emoji('REGULATION') == '⚖️'
    assert stickers.type_emoji('INSTITUTIONAL_ADOPTION') == '🏦'
    assert stickers.direction_emoji('BULLISH') == '🚀'
    assert stickers.direction_emoji('BEARISH') == '🔻'


# -------------------------------------------------------- 5/9/11. features
def test_dashboards_match_the_specification():
    normal = [b[0] for row in keyboards.dashboard(PLAN_NORMAL) for b in row]
    assert normal == ['📰 News', '🔔 My Alerts', '💳 Upgrade to PRO', '⚙️ Settings', '❓ Help']
    pro = [b[0] for row in keyboards.dashboard(PLAN_PRO) for b in row]
    assert pro == ['📰 All News', '🚨 Critical Events', '🔥 Alerts', '🔎 Search', '👁 Watchlist',
                   '🧠 Intelligence', '⚙️ Settings', '👤 Account']
    assert '🛡 Admin Panel' in [b[0] for row in keyboards.dashboard(PLAN_PRO, True) for b in row]
    assert '🛡 Admin Panel' not in pro


def test_pro_only_features_are_gated_for_normal():
    db = FakeDB()
    db.add_user(8008, PLAN_NORMAL)
    svc = service(db)
    ctx = svc.context(8008)
    from app.telegram import plans
    for feature in (plans.FEATURE_NEWS_ALL, plans.FEATURE_FULL_ANALYSIS, plans.FEATURE_SEARCH,
                    plans.FEATURE_WATCHLIST, plans.FEATURE_CUSTOM_FILTERS,
                    plans.FEATURE_RELATED_EVENTS, plans.FEATURE_ADVANCED_INTELLIGENCE):
        gate = svc.feature_gate(ctx, feature)
        assert gate is not None and gate.kind == 'plan'
    db.add_user(8009, PLAN_PRO)
    pro_ctx = svc.context(8009)
    for feature in (plans.FEATURE_NEWS_ALL, plans.FEATURE_FULL_ANALYSIS, plans.FEATURE_SEARCH,
                    plans.FEATURE_WATCHLIST, plans.FEATURE_CUSTOM_FILTERS,
                    plans.FEATURE_RELATED_EVENTS, plans.FEATURE_ADVANCED_INTELLIGENCE):
        assert svc.feature_gate(pro_ctx, feature) is None


def test_custom_filter_parsing():
    db = FakeDB()
    svc = service(db)
    parsed = svc.parse_filters('assets=btc,eth types=security,regulation,etf min=high')
    assert parsed['assets'] == ['BTC', 'ETH']
    assert 'SECURITY_INCIDENT' in parsed['event_types'] and 'EXCHANGE_HACK' in parsed['event_types']
    assert 'REGULATION' in parsed['event_types'] and 'ETF_APPROVAL' in parsed['event_types']
    assert parsed['min_priority'] == 'HIGH'


def test_watchlist_round_trip():
    db = FakeDB()
    user = db.add_user(8010, PLAN_PRO)
    svc = service(db)
    ctx = svc.context(8010)
    assert 'watching' in svc.watch(ctx, 'ASSET', 'BTC')
    assert 'Already' in svc.watch(ctx, 'ASSET', 'BTC')
    assert 'BTC' in svc.watchlist_view(ctx)
    assert 'Removed' in svc.unwatch(ctx, 'ASSET', 'BTC')


def test_expired_pro_subscription_is_treated_as_normal():
    """The repository enforces expiry on read; the fake mirrors that contract."""
    db = FakeDB()
    user = db.add_user(8011, PLAN_PRO)
    user['plan'] = PLAN_NORMAL                          # what _snapshot() does on expiry
    user['subscription_status'] = 'EXPIRED'
    svc = service(db)
    ctx = svc.context(8011)
    assert ctx.plan == PLAN_NORMAL and not ctx.is_pro


def test_alignment_notes_flag_an_incoherent_ceiling():
    class Loose(Settings):
        bot_normal_max_importance = 9.0
        bot_normal_max_priority = 'HIGH'
    notes = access_policy.alignment_notes(Loose)
    assert notes and any('HEAVY_MIN_IMPORTANCE' in n for n in notes)
    assert not access_policy.alignment_notes(Settings)


def _run_all():
    failures = []
    for name, function in sorted(globals().items()):
        if not name.startswith('test_') or not callable(function):
            continue
        try:
            result = function()
            if asyncio.iscoroutine(result):
                asyncio.run(result)
            print('PASS', name)
        except Exception as exc:
            failures.append((name, exc))
            print('FAIL', name, type(exc).__name__, exc)
    print('-'*60)
    print(f'{len(failures)} failure(s)')
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(_run_all())
