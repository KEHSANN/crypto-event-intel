"""Database-level tests for the bot subsystem. Requires SQLAlchemy.

These exercise the parts test_bot_policy.py fakes out: the additive migration,
the derived access index written from real pipeline payloads, tier filtering in
SQL, subscription expiry enforced on read, and idempotent delivery rows.

    pip install sqlalchemy pytest
    pytest tests/test_bot_repository.py
"""
import os
import sys
from datetime import timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pytest.importorskip('sqlalchemy')

from app.db.bot_repository import BotDatabase                      # noqa: E402
from app.db.models import Event, utcnow                            # noqa: E402
from app.telegram.access_policy import TIER_PRO_ONLY, TIER_PUBLIC   # noqa: E402
from app.telegram.plans import PLAN_NORMAL, PLAN_PRO                # noqa: E402


class Settings:
    bot_enabled = True
    telegram_admin_ids = (900001,)
    bot_normal_max_importance = 5.0
    bot_normal_max_priority = 'LOW'
    bot_normal_locked_teaser = True
    bot_critical_alerts_for_normal = False
    bot_critical_alert_min_priority = 'CRITICAL'
    bot_news_max_age_days = 7
    bot_pro_default_days = 30
    heavy_min_importance = 7.0
    critical_min_importance = 5.0
    alert_min_priority = 'NORMAL'


@pytest.fixture()
def db(tmp_path):
    database = BotDatabase(f'sqlite:///{tmp_path}/bot.db', settings=Settings)
    # Running the migration twice must be a no-op: it is called on every boot.
    database.ensure_bot_schema()
    return database


def make_event(db, importance=8.0, event_type='SECURITY_INCIDENT', title='Bridge exploit'):
    with db.session() as s:
        event = Event(title=title, event_type=event_type, entity='BridgeCo', assets=['CRO'],
                      action='exploit', target='bridge', status='REPORTED', state={},
                      key_claims=[], sources=['rss:example'], article_count=3,
                      importance=importance)
        s.add(event)
        s.flush()
        return event.id


HEAVY_IMPORTANT = {
    'event_importance': 8, 'is_critical': False, 'asset_scope': 'KNOWN',
    'novelty': 'NEW', 'verdict_summary': 'A bridge lost custody of user funds.',
    'key_risks': ['Recovery could reverse the loss'],
    'assets': {'CRO': {'price_impact': 'LOW', 'relation': 'DIRECT', 'direction': 'BEARISH',
                       'mechanism': 'funds moved out', 'market_impact': 'possible pressure',
                       'risks': 'may be returned', 'confidence': 0.6, 'horizon_minutes': 360}},
    'source_coverage': {'context_publishers': 4, 'context_urls': ['https://example.com/a']},
    'alert': {'priority': 'HIGH', 'score': 7.2,
              'breakdown': {'importance': 8, 'price_impact': 'LOW', 'novelty': 'NEW'}},
}


def test_importance_eight_low_price_impact_is_pro_only_in_sql(db):
    event_id = make_event(db, 8.0)
    projection = db.project_event_access(event_id, analysis_id=None, heavy=HEAVY_IMPORTANT,
                                        alert=HEAVY_IMPORTANT['alert'], settings=Settings)
    assert projection['tier'] == TIER_PRO_ONLY
    assert projection['price_impact'] == 'LOW'
    normal_feed = db.news_feed([TIER_PUBLIC], locked_tier=TIER_PRO_ONLY)
    assert normal_feed['rows'] == [] and normal_feed['locked_count'] == 1
    pro_feed = db.news_feed([TIER_PUBLIC, TIER_PRO_ONLY])
    assert [row['event_id'] for row in pro_feed['rows']] == [event_id]


def test_evidence_only_event_is_public(db):
    event_id = make_event(db, 3.2, title='Small listing update')
    projection = db.project_event_access(event_id, settings=Settings)
    assert projection['tier'] == TIER_PUBLIC and projection['alert_priority'] == 'NONE'
    assert [r['event_id'] for r in db.news_feed([TIER_PUBLIC])['rows']] == [event_id]


def test_projection_is_idempotent_and_tracks_material_change(db):
    event_id = make_event(db, 8.0)
    first = db.project_event_access(event_id, heavy=HEAVY_IMPORTANT, settings=Settings)
    again = db.project_event_access(event_id, heavy=HEAVY_IMPORTANT, settings=Settings)
    assert first['fingerprint'] == again['fingerprint'] and again['changed'] is False
    changed = db.project_event_access(event_id, heavy=HEAVY_IMPORTANT, settings=Settings,
                                     material_changes=['loss_amount'])
    assert changed['changed'] is True


def test_backfill_uses_stored_analysis(db):
    event_id = make_event(db, 8.0)
    analysis = db.create_analysis(event_id=event_id, news_id=None, final=HEAVY_IMPORTANT,
                                  final_layer='heavy', is_critical=False)
    assert db.backfill_event_access(settings=Settings) >= 1
    access = db.event_access(event_id)
    assert access['tier'] == TIER_PRO_ONLY and access['alert_priority'] == 'HIGH'
    assert access['analysis_id'] in (None, analysis.id)


def test_user_lifecycle_and_expiry(db):
    user = db.upsert_bot_user(123456789, chat_id=123456789, username='trader')
    assert user['plan'] == PLAN_NORMAL
    promoted = db.set_plan(user['id'], PLAN_PRO, days=30, actor=900001, reference='manual')
    assert promoted['plan'] == PLAN_PRO and promoted['expires_at']
    extended = db.extend_pro(user['id'], 10, actor=900001)
    assert extended['expires_at'] > promoted['expires_at']
    expired = db.expire_pro(user['id'], actor=900001)
    assert expired['plan'] == PLAN_NORMAL
    # Expiry is enforced on every read, not by a background job.
    assert db.bot_user(123456789)['plan'] == PLAN_NORMAL


def test_expiry_in_the_past_downgrades_on_read(db):
    user = db.upsert_bot_user(555, chat_id=555)
    db.set_plan(user['id'], PLAN_PRO, days=1, actor=900001)
    from app.db.bot_models import BotSubscription
    with db.session() as s:
        from sqlalchemy import select
        subscription = s.scalars(select(BotSubscription)
                                 .where(BotSubscription.user_id == user['id'])).first()
        subscription.expires_at = utcnow()-timedelta(minutes=1)
    assert db.bot_user(555)['plan'] == PLAN_NORMAL
    assert db.bot_user(555)['subscription_status'] == 'EXPIRED'


def test_delivery_rows_are_idempotent(db):
    event_id = make_event(db, 9.0)
    user = db.upsert_bot_user(777, chat_id=777)
    db.set_plan(user['id'], PLAN_PRO, days=30, actor=900001)
    assert db.enqueue_delivery(user['id'], event_id, 'fp-1', 'CRITICAL', 'NEW') is not None
    assert db.enqueue_delivery(user['id'], event_id, 'fp-1', 'CRITICAL', 'NEW') is None
    assert db.enqueue_delivery(user['id'], event_id, 'fp-2', 'CRITICAL', 'UPDATE') is not None
    due = db.due_deliveries()
    assert len(due) == 2
    db.finish_delivery(due[0]['id'], True)
    assert db.last_delivery(user['id'], event_id)['fingerprint'] == 'fp-2'


def test_watchlist_and_preferences(db):
    user = db.upsert_bot_user(888, chat_id=888)
    assert db.watch_add(user['id'], 'ASSET', 'BTC') is True
    assert db.watch_add(user['id'], 'ASSET', 'BTC') is False
    assert db.is_watching(user['id'], 'ASSET', 'BTC')
    prefs = db.set_bot_prefs(user['id'], assets=['btc'], min_priority='high')
    assert prefs['assets'] == ['BTC'] and prefs['min_priority'] == 'HIGH'
    with pytest.raises(ValueError):
        db.set_bot_prefs(user['id'], is_premium=True)          # no manual paywall flag exists


def test_membership_cache(db):
    user = db.upsert_bot_user(999, chat_id=999)
    assert db.membership(user['id'], '@channel') is None
    db.set_membership(user['id'], '@channel', True, 'member')
    cached = db.membership(user['id'], '@channel')
    assert cached['is_member'] and cached['fresh']
    assert db.membership(user['id'], '@channel', ttl_seconds=0)['fresh'] is False


def test_logs_are_redacted(db):
    user = db.upsert_bot_user(1010, chat_id=1010)
    db.bot_log('debug', user_id=user['id'], detail='TELEGRAM_BOT_TOKEN=123456:AAHsecretsecretsecret')
    entry = db.recent_bot_logs(limit=1)[0]
    assert 'secretsecret' not in entry['detail']


def test_search_respects_tiers(db):
    public_id = make_event(db, 2.0, title='Quiet listing news')
    private_id = make_event(db, 8.5, title='Quiet regulator probe')
    db.project_event_access(public_id, settings=Settings)
    db.project_event_access(private_id, heavy=HEAVY_IMPORTANT, settings=Settings)
    normal = db.search([TIER_PUBLIC], 'Quiet')
    assert {row['event_id'] for row in normal['events']} == {public_id}
    pro = db.search([TIER_PUBLIC, TIER_PRO_ONLY], 'Quiet')
    assert {row['event_id'] for row in pro['events']} == {public_id, private_id}
