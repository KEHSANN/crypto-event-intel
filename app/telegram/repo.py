"""Data access for the Telegram product.

Two strict boundaries:
  * write access is limited to the new `bot_*` tables,
  * pipeline tables (news_items, events, analyses, model_votes, alert_outbox,
    batch_jobs) are READ-ONLY here. The bot never rewrites intelligence data.

Every method returns plain dicts, so handlers and formatters never touch a
detached ORM instance.
"""
import logging
from datetime import timedelta

from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ..db.models import Analysis, AlertOutbox, BatchJob, Event, ModelVote, NewsItem, utcnow
from .models import (BotAdminAction, BotAlertDelivery, BotLog, BotPlan, BotSubscription,
                     BotUser, BotWatchlist, STATUS_ACTIVE, STATUS_BANNED)

log = logging.getLogger(__name__)

USER_FIELDS = ('id', 'telegram_user_id', 'chat_id', 'username', 'first_name', 'last_name',
               'language_code', 'status', 'plan', 'is_trial', 'subscription_started_at',
               'subscription_expires_at', 'created_at', 'last_seen_at', 'alerts_enabled',
               'preferred_assets', 'preferred_event_types', 'min_priority', 'regions',
               'language', 'alerts_received', 'note')


def _like(term):
    """Escape LIKE wildcards so a user query cannot turn into a table scan pattern."""
    return str(term or '').replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def _midnight(now=None):
    now = now or utcnow()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def as_user(row):
    if row is None:
        return None
    return {name: getattr(row, name, None) for name in USER_FIELDS}


def alert_of(analysis):
    """Alert envelope stored by the pipeline inside Analysis.final."""
    payload = (analysis.final or analysis.stage5 or analysis.stage4 or {}) if analysis else {}
    alert = payload.get('alert') or {}
    breakdown = alert.get('breakdown') or {}
    return {
        'priority': str(alert.get('priority') or 'NORMAL').upper(),
        'score': float(alert.get('score') or 0),
        'novelty': str(breakdown.get('novelty') or 'NEW').upper(),
        'price_impact': str(breakdown.get('price_impact') or 'UNKNOWN').upper(),
        'importance': float(breakdown.get('importance') or 0),
        'verdict': payload.get('verdict_summary') or '',
        'assets': list((payload.get('assets') or {}).keys()),
        'is_critical': bool(payload.get('is_critical')),
        'payload': payload,
    }


class BotRepository:
    def __init__(self, db, *, ensure_schema=True):
        self.db = db
        if ensure_schema:
            self.ensure_schema()

    def ensure_schema(self):
        """Create only the missing bot_* tables (idempotent, never destructive).

        `Database.__init__` already runs `create_all`, but it may run before this
        module is imported. This keeps the bot working regardless of import order
        and never issues DDL for an existing table.
        """
        try:
            from ..db.models import Base
            tables = [table for name, table in Base.metadata.tables.items()
                      if name.startswith('bot_')]
            Base.metadata.create_all(self.db.engine, tables=tables, checkfirst=True)
            return True
        except Exception as exc:                     # pragma: no cover - env specific
            log.warning('Bot schema check skipped: %s', type(exc).__name__)
            return False

    # ------------------------------------------------------------------ users
    def upsert_user(self, telegram_user_id, *, chat_id=None, username='', first_name='',
                    last_name='', language_code='', default_plan='FREE', trial_days=0):
        """Register or refresh a user. Never downgrades an existing plan."""
        now = utcnow()
        with self.db.session() as s:
            row = s.scalar(select(BotUser).where(BotUser.telegram_user_id == int(telegram_user_id)))
            created = False
            if row is None:
                created = True
                expires = now + timedelta(days=trial_days) if trial_days else None
                row = BotUser(telegram_user_id=int(telegram_user_id), chat_id=chat_id,
                              plan=default_plan, is_trial=bool(trial_days),
                              subscription_started_at=now if trial_days else None,
                              subscription_expires_at=expires, created_at=now)
                s.add(row)
            row.username = (username or row.username or '')[:64]
            row.first_name = (first_name or row.first_name or '')[:128]
            row.last_name = (last_name or row.last_name or '')[:128]
            row.language_code = (language_code or row.language_code or '')[:16]
            if chat_id:
                row.chat_id = chat_id
            if row.status not in (STATUS_BANNED,):
                row.status = row.status or STATUS_ACTIVE
            row.last_seen_at = now
            s.flush()
            data = as_user(row)
            data['created'] = created
            return data

    def get_user(self, user_id):
        with self.db.session() as s:
            return as_user(s.get(BotUser, int(user_id)))

    def get_user_by_tid(self, telegram_user_id):
        with self.db.session() as s:
            return as_user(s.scalar(select(BotUser)
                                    .where(BotUser.telegram_user_id == int(telegram_user_id))))

    def touch(self, user_id):
        with self.db.session() as s:
            row = s.get(BotUser, int(user_id))
            if row is not None:
                row.last_seen_at = utcnow()

    def set_fields(self, user_id, **values):
        allowed = {'alerts_enabled', 'preferred_assets', 'preferred_event_types', 'min_priority',
                   'regions', 'language', 'status', 'note', 'chat_id'}
        if not set(values) <= allowed:
            raise ValueError('unsupported user field')
        with self.db.session() as s:
            row = s.get(BotUser, int(user_id))
            if row is None:
                return None
            for key, value in values.items():
                setattr(row, key, value)
            s.flush()
            return as_user(row)

    def toggle_in_list(self, user_id, field, value):
        """Toggle one code inside a JSON list preference. 'ALL' clears the filter."""
        if field not in {'preferred_assets', 'preferred_event_types', 'regions'}:
            raise ValueError('unsupported list field')
        with self.db.session() as s:
            row = s.get(BotUser, int(user_id))
            if row is None:
                return []
            current = [str(v).upper() for v in (getattr(row, field) or [])]
            code = str(value).upper()
            if code == 'ALL':
                current = []
            elif code in current:
                current.remove(code)
            else:
                current.append(code)
            setattr(row, field, current)
            s.flush()
            return list(current)

    def increment_alerts(self, user_id, count=1):
        with self.db.session() as s:
            row = s.get(BotUser, int(user_id))
            if row is not None:
                row.alerts_received = (row.alerts_received or 0) + count

    def user_counts(self):
        now = utcnow()
        with self.db.session() as s:
            total = int(s.scalar(select(func.count()).select_from(BotUser)) or 0)
            banned = int(s.scalar(select(func.count()).select_from(BotUser)
                                  .where(BotUser.status == STATUS_BANNED)) or 0)
            expired = int(s.scalar(select(func.count()).select_from(BotUser)
                                   .where(BotUser.plan != 'FREE',
                                          BotUser.subscription_expires_at.is_not(None),
                                          BotUser.subscription_expires_at <= now)) or 0)
            paid = int(s.scalar(select(func.count()).select_from(BotUser)
                                .where(BotUser.plan != 'FREE',
                                       or_(BotUser.subscription_expires_at.is_(None),
                                           BotUser.subscription_expires_at > now),
                                       BotUser.status != STATUS_BANNED)) or 0)
            by_plan = {code: int(count) for code, count in
                       s.execute(select(BotUser.plan, func.count()).group_by(BotUser.plan))}
            active = total - banned - expired
            return {'total': total, 'active': max(0, active), 'expired': expired,
                    'banned': banned, 'paid': paid, 'free': by_plan.get('FREE', 0),
                    'by_plan': by_plan}

    def _user_filter(self, name, now):
        if name == 'active':
            return [BotUser.status == STATUS_ACTIVE,
                    or_(BotUser.subscription_expires_at.is_(None),
                        BotUser.subscription_expires_at > now)]
        if name == 'paid':
            return [BotUser.plan != 'FREE',
                    or_(BotUser.subscription_expires_at.is_(None),
                        BotUser.subscription_expires_at > now)]
        if name == 'expiring':
            return [BotUser.plan != 'FREE', BotUser.subscription_expires_at.is_not(None),
                    BotUser.subscription_expires_at > now,
                    BotUser.subscription_expires_at <= now + timedelta(days=7)]
        if name == 'banned':
            return [BotUser.status == STATUS_BANNED]
        if name == 'expired':
            return [BotUser.plan != 'FREE', BotUser.subscription_expires_at.is_not(None),
                    BotUser.subscription_expires_at <= now]
        return []

    def list_users(self, name='all', offset=0, limit=8):
        now = utcnow()
        conditions = self._user_filter(name, now)
        with self.db.session() as s:
            count_query = select(func.count()).select_from(BotUser)
            query = select(BotUser)
            for condition in conditions:
                count_query = count_query.where(condition)
                query = query.where(condition)
            total = int(s.scalar(count_query) or 0)
            rows = list(s.scalars(query.order_by(BotUser.last_seen_at.desc(), BotUser.id.desc())
                                  .offset(max(0, offset)).limit(max(1, limit))))
            return [as_user(r) for r in rows], total

    def search_users(self, term, limit=8):
        pattern = f'%{_like(term)}%'
        with self.db.session() as s:
            query = select(BotUser).where(or_(BotUser.username.ilike(pattern, escape='\\'),
                                              BotUser.first_name.ilike(pattern, escape='\\'),
                                              BotUser.last_name.ilike(pattern, escape='\\')))
            if str(term).strip().isdigit():
                query = select(BotUser).where(or_(BotUser.telegram_user_id == int(str(term).strip()),
                                                  BotUser.username.ilike(pattern, escape='\\')))
            rows = list(s.scalars(query.order_by(BotUser.id.desc()).limit(max(1, limit))))
            return [as_user(r) for r in rows]

    # ---------------------------------------------------------- subscriptions
    def set_plan(self, user_id, plan_code, *, days=None, amount=0.0, admin_id=None,
                 source='admin', note=''):
        now = utcnow()
        with self.db.session() as s:
            row = s.get(BotUser, int(user_id))
            if row is None:
                return None
            plan_code = str(plan_code).upper()
            row.plan = plan_code
            row.is_trial = source == 'trial'
            if plan_code == 'FREE':
                row.subscription_started_at = None
                row.subscription_expires_at = None
            else:
                row.subscription_started_at = row.subscription_started_at or now
                if days:
                    base = row.subscription_expires_at if (row.subscription_expires_at
                                                           and row.subscription_expires_at > now) else now
                    row.subscription_expires_at = base + timedelta(days=int(days))
            s.add(BotSubscription(user_id=row.id, plan=plan_code, status='ACTIVE',
                                  amount=float(amount or 0), source=source,
                                  started_at=now, expires_at=row.subscription_expires_at,
                                  created_by=admin_id, note=note[:500]))
            s.flush()
            return as_user(row)

    def extend(self, user_id, days, *, admin_id=None, amount=0.0):
        now = utcnow()
        with self.db.session() as s:
            row = s.get(BotUser, int(user_id))
            if row is None:
                return None
            base = row.subscription_expires_at if (row.subscription_expires_at
                                                   and row.subscription_expires_at > now) else now
            row.subscription_expires_at = base + timedelta(days=int(days))
            row.subscription_started_at = row.subscription_started_at or now
            if row.plan == 'FREE':
                row.plan = 'PRO'
            s.add(BotSubscription(user_id=row.id, plan=row.plan, status='ACTIVE',
                                  amount=float(amount or 0), source='admin', started_at=now,
                                  expires_at=row.subscription_expires_at, created_by=admin_id,
                                  note=f'extended {int(days)}d'))
            s.flush()
            return as_user(row)

    def set_status(self, user_id, status, *, admin_id=None):
        with self.db.session() as s:
            row = s.get(BotUser, int(user_id))
            if row is None:
                return None
            row.status = status
            s.flush()
            return as_user(row)

    def paying_summary(self, plan_prices=None):
        now = utcnow()
        plan_prices = plan_prices or {}
        with self.db.session() as s:
            paid_users = int(s.scalar(select(func.count()).select_from(BotUser)
                                      .where(BotUser.plan != 'FREE',
                                             or_(BotUser.subscription_expires_at.is_(None),
                                                 BotUser.subscription_expires_at > now))) or 0)
            expiring = int(s.scalar(select(func.count()).select_from(BotUser)
                                    .where(BotUser.plan != 'FREE',
                                           BotUser.subscription_expires_at.is_not(None),
                                           BotUser.subscription_expires_at > now,
                                           BotUser.subscription_expires_at <= now + timedelta(days=7))) or 0)
            expired = int(s.scalar(select(func.count()).select_from(BotUser)
                                   .where(BotUser.plan != 'FREE',
                                          BotUser.subscription_expires_at.is_not(None),
                                          BotUser.subscription_expires_at <= now)) or 0)
            active_subs = int(s.scalar(select(func.count()).select_from(BotSubscription)
                                       .where(BotSubscription.status == 'ACTIVE',
                                              or_(BotSubscription.expires_at.is_(None),
                                                  BotSubscription.expires_at > now))) or 0)
            plan_counts = {code: int(count) for code, count in
                           s.execute(select(BotUser.plan, func.count())
                                     .where(BotUser.plan != 'FREE',
                                            or_(BotUser.subscription_expires_at.is_(None),
                                                BotUser.subscription_expires_at > now))
                                     .group_by(BotUser.plan))}
            recorded = float(s.scalar(select(func.coalesce(func.sum(BotSubscription.amount), 0.0))
                                      .where(BotSubscription.started_at >= now - timedelta(days=30))) or 0.0)
        mrr = recorded or sum(plan_counts.get(code, 0) * float(price)
                              for code, price in plan_prices.items())
        return {'paid_users': paid_users, 'mrr': round(mrr, 2), 'active': active_subs,
                'expiring': expiring, 'expired': expired, 'by_plan': plan_counts,
                'mrr_source': 'recorded payments' if recorded else 'plan list price'}

    def paid_rows(self, offset=0, limit=8):
        now = utcnow()
        with self.db.session() as s:
            condition = (BotUser.plan != 'FREE')
            total = int(s.scalar(select(func.count()).select_from(BotUser).where(condition)) or 0)
            rows = s.execute(select(BotUser, BotSubscription)
                             .join(BotSubscription, BotSubscription.user_id == BotUser.id, isouter=True)
                             .where(condition)
                             .order_by(BotUser.id.desc())
                             .offset(max(0, offset)).limit(max(1, limit))).all()
            out, seen = [], set()
            for user, sub in rows:
                if user.id in seen:
                    continue
                seen.add(user.id)
                active = (user.subscription_expires_at is None
                          or user.subscription_expires_at > now)
                out.append({'user_id': user.id, 'name': user.first_name or user.username or 'user',
                            'username': user.username, 'plan': user.plan,
                            'amount': float(getattr(sub, 'amount', 0) or 0),
                            'started_at': user.subscription_started_at,
                            'expires_at': user.subscription_expires_at,
                            'status': 'ACTIVE' if active else 'EXPIRED'})
            return out, total

    def user_subscriptions(self, user_id, limit=5):
        with self.db.session() as s:
            rows = list(s.scalars(select(BotSubscription)
                                  .where(BotSubscription.user_id == int(user_id))
                                  .order_by(BotSubscription.id.desc()).limit(limit)))
            return [{'plan': r.plan, 'status': r.status, 'amount': r.amount,
                     'started_at': r.started_at, 'expires_at': r.expires_at,
                     'source': r.source, 'note': r.note} for r in rows]

    # --------------------------------------------------------------- watchlist
    def watchlist(self, user_id):
        with self.db.session() as s:
            rows = list(s.scalars(select(BotWatchlist)
                                  .where(BotWatchlist.user_id == int(user_id))
                                  .order_by(BotWatchlist.id.desc())))
            return [{'id': r.id, 'user_id': r.user_id, 'kind': r.kind, 'value': r.value,
                     'label': r.label, 'hits': r.hits, 'last_hit_at': r.last_hit_at}
                    for r in rows]

    def add_watch(self, user_id, kind, value, *, label='', maximum=25):
        value = str(value or '').strip()[:128]
        if not value:
            return None
        kind = str(kind or 'KEYWORD').upper()
        with self.db.session() as s:
            count = int(s.scalar(select(func.count()).select_from(BotWatchlist)
                                 .where(BotWatchlist.user_id == int(user_id))) or 0)
            if count >= maximum:
                return {'error': 'limit'}
            existing = s.scalar(select(BotWatchlist).where(BotWatchlist.user_id == int(user_id),
                                                           BotWatchlist.kind == kind,
                                                           BotWatchlist.value == value))
            if existing is not None:
                return {'id': existing.id, 'existing': True}
            row = BotWatchlist(user_id=int(user_id), kind=kind, value=value, label=label[:128])
            s.add(row)
            try:
                s.flush()
            except IntegrityError:
                return {'existing': True}
            return {'id': row.id, 'existing': False}

    def remove_watch(self, user_id, watch_id):
        """Ownership is enforced in the query: no cross-user deletion is possible."""
        with self.db.session() as s:
            row = s.scalar(select(BotWatchlist).where(BotWatchlist.id == int(watch_id),
                                                       BotWatchlist.user_id == int(user_id)))
            if row is None:
                return False
            s.delete(row)
            return True

    def remove_watch_value(self, user_id, kind, value):
        with self.db.session() as s:
            row = s.scalar(select(BotWatchlist).where(BotWatchlist.user_id == int(user_id),
                                                       BotWatchlist.kind == str(kind).upper(),
                                                       BotWatchlist.value == str(value)))
            if row is None:
                return False
            s.delete(row)
            return True

    def is_watching(self, user_id, kind, value):
        with self.db.session() as s:
            return s.scalar(select(BotWatchlist.id)
                            .where(BotWatchlist.user_id == int(user_id),
                                   BotWatchlist.kind == str(kind).upper(),
                                   BotWatchlist.value == str(value))) is not None

    def watch_matches(self, *, assets=(), event_id=None, text=''):
        """Users whose watchlist matches this alert. Returns {user_id: [watch_id]}."""
        haystack = str(text or '').lower()
        tickers = {str(a).upper() for a in (assets or [])}
        out = {}
        with self.db.session() as s:
            rows = list(s.scalars(select(BotWatchlist)))
            for row in rows:
                value = str(row.value or '')
                kind = str(row.kind or 'KEYWORD').upper()
                hit = False
                if kind == 'ASSET':
                    hit = value.upper() in tickers
                elif kind == 'EVENT':
                    hit = str(event_id or '') == value
                else:
                    hit = len(value) >= 2 and value.lower() in haystack
                if hit:
                    out.setdefault(row.user_id, []).append(row.id)
        return out

    def bump_watch(self, watch_ids):
        if not watch_ids:
            return
        now = utcnow()
        with self.db.session() as s:
            for row in s.scalars(select(BotWatchlist).where(BotWatchlist.id.in_(list(watch_ids)))):
                row.hits = (row.hits or 0) + 1
                row.last_hit_at = now

    # -------------------------------------------------------------- deliveries
    def enqueue_delivery(self, *, user_id, text, priority='NORMAL', kind='ALERT',
                         analysis_id=None, event_id=None, outbox_id=None, due_at=None,
                         sticker_slot=''):
        try:
            with self.db.session() as s:
                row = BotAlertDelivery(user_id=int(user_id), text=text, priority=priority,
                                       kind=kind, analysis_id=analysis_id, event_id=event_id,
                                       outbox_id=outbox_id, due_at=due_at or utcnow(),
                                       sticker_slot=(sticker_slot or '')[:24])
                s.add(row)
                s.flush()
                return row.id
        except IntegrityError:
            return None                       # already queued for this user/analysis
        except SQLAlchemyError:
            log.warning('Delivery enqueue failed for user %s', user_id)
            return None

    def due_deliveries(self, limit=25):
        with self.db.session() as s:
            rows = s.execute(select(BotAlertDelivery, BotUser)
                             .join(BotUser, BotUser.id == BotAlertDelivery.user_id)
                             .where(BotAlertDelivery.status == 'pending',
                                    BotAlertDelivery.due_at <= utcnow())
                             .order_by(BotAlertDelivery.due_at, BotAlertDelivery.id)
                             .limit(max(1, limit))).all()
            return [({'id': d.id, 'user_id': d.user_id, 'text': d.text, 'kind': d.kind,
                      'priority': d.priority, 'event_id': d.event_id,
                      'analysis_id': d.analysis_id, 'attempts': d.attempts,
                      'sticker_slot': d.sticker_slot},
                     as_user(u)) for d, u in rows]

    def finish_delivery(self, delivery_id, sent, *, error='', max_attempts=5, retry_seconds=120):
        with self.db.session() as s:
            row = s.get(BotAlertDelivery, int(delivery_id))
            if row is None:
                return
            row.attempts = (row.attempts or 0) + 1
            if sent:
                row.status, row.sent_at, row.last_error = 'sent', utcnow(), ''
                user = s.get(BotUser, row.user_id)
                if user is not None:
                    user.alerts_received = (user.alerts_received or 0) + 1
            elif row.attempts >= max_attempts:
                row.status, row.last_error = 'failed', str(error)[:250]
            else:
                row.status = 'pending'
                row.due_at = utcnow() + timedelta(seconds=retry_seconds * row.attempts)
                row.last_error = str(error)[:250]

    def drop_deliveries(self, user_id):
        """Called when Telegram says the user blocked the bot."""
        with self.db.session() as s:
            for row in s.scalars(select(BotAlertDelivery)
                                 .where(BotAlertDelivery.user_id == int(user_id),
                                        BotAlertDelivery.status == 'pending')):
                row.status, row.last_error = 'skipped', 'user unreachable'

    def sent_today(self, user_id, now=None):
        since = _midnight(now)
        with self.db.session() as s:
            return int(s.scalar(select(func.count()).select_from(BotAlertDelivery)
                                .where(BotAlertDelivery.user_id == int(user_id),
                                       BotAlertDelivery.status.in_(['sent', 'pending']),
                                       BotAlertDelivery.created_at >= since)) or 0)

    def delivery_counts(self, since=None):
        since = since or _midnight()
        with self.db.session() as s:
            return {status: int(count) for status, count in
                    s.execute(select(BotAlertDelivery.status, func.count())
                              .where(BotAlertDelivery.created_at >= since)
                              .group_by(BotAlertDelivery.status))}

    def user_delivery_counts(self, user_id):
        with self.db.session() as s:
            return {status: int(count) for status, count in
                    s.execute(select(BotAlertDelivery.status, func.count())
                              .where(BotAlertDelivery.user_id == int(user_id))
                              .group_by(BotAlertDelivery.status))}

    # -------------------------------------------------------------------- logs
    def add_logs(self, rows):
        if not rows:
            return 0
        try:
            with self.db.session() as s:
                s.add_all([BotLog(**row) for row in rows])
            return len(rows)
        except SQLAlchemyError:
            return 0

    def logs(self, *, levels=None, category=None, offset=0, limit=12):
        with self.db.session() as s:
            count_query = select(func.count()).select_from(BotLog)
            query = select(BotLog)
            if levels:
                count_query = count_query.where(BotLog.level.in_(list(levels)))
                query = query.where(BotLog.level.in_(list(levels)))
            if category:
                count_query = count_query.where(BotLog.category == category)
                query = query.where(BotLog.category == category)
            total = int(s.scalar(count_query) or 0)
            rows = list(s.scalars(query.order_by(BotLog.id.desc())
                                  .offset(max(0, offset)).limit(max(1, limit))))
            return [{'created_at': r.created_at, 'level': r.level, 'category': r.category,
                     'logger': r.logger, 'message': r.message} for r in rows], total

    def prune_logs(self, max_rows=5000):
        with self.db.session() as s:
            total = int(s.scalar(select(func.count()).select_from(BotLog)) or 0)
            if total <= max_rows:
                return 0
            cutoff = s.scalar(select(BotLog.id).order_by(BotLog.id.desc())
                              .offset(max_rows).limit(1))
            if cutoff is None:
                return 0
            rows = list(s.scalars(select(BotLog).where(BotLog.id <= cutoff)))
            for row in rows:
                s.delete(row)
            return len(rows)

    # ------------------------------------------------------------ admin audit
    def log_admin_action(self, admin_telegram_id, action, *, target_type='', target_id='',
                         payload=None):
        try:
            with self.db.session() as s:
                s.add(BotAdminAction(admin_telegram_id=int(admin_telegram_id), action=action[:48],
                                     target_type=str(target_type)[:24], target_id=str(target_id)[:48],
                                     payload=payload or {}))
            return True
        except SQLAlchemyError:
            return False

    def admin_actions(self, *, target_id=None, limit=10):
        with self.db.session() as s:
            query = select(BotAdminAction)
            if target_id is not None:
                query = query.where(BotAdminAction.target_id == str(target_id))
            rows = list(s.scalars(query.order_by(BotAdminAction.id.desc()).limit(limit)))
            return [{'action': r.action, 'admin': r.admin_telegram_id, 'created_at': r.created_at,
                     'payload': r.payload, 'target_id': r.target_id} for r in rows]

    # -------------------------------------------------------------- bot plans
    def seed_plans(self, specs):
        """Insert missing plan rows; never overwrite an admin-tuned row."""
        try:
            with self.db.session() as s:
                for spec in specs:
                    if s.get(BotPlan, spec.code) is None:
                        s.add(BotPlan(code=spec.code, title=spec.title, emoji=spec.emoji,
                                      delay_minutes=spec.delay_minutes,
                                      daily_alert_limit=spec.daily_alert_limit,
                                      min_priority=spec.min_priority, price=spec.price,
                                      duration_days=spec.duration_days,
                                      features=sorted(spec.features)))
            return True
        except SQLAlchemyError:
            return False

    def plan_overrides(self):
        with self.db.session() as s:
            rows = list(s.scalars(select(BotPlan)))
            return {r.code: {'title': r.title, 'emoji': r.emoji, 'delay_minutes': r.delay_minutes,
                             'daily_alert_limit': r.daily_alert_limit, 'min_priority': r.min_priority,
                             'price': r.price, 'duration_days': r.duration_days,
                             'features': list(r.features or [])} for r in rows}

    # -------------------------------------- pipeline reads (never written to)
    def recent_alerts(self, *, limit=5, offset=0, only_priorities=None, scan=200):
        """Alerted analyses joined with their event, newest first."""
        with self.db.session() as s:
            rows = s.execute(select(Analysis, Event)
                             .join(Event, Event.id == Analysis.event_id, isouter=True)
                             .where(Analysis.alerted.is_(True))
                             .order_by(Analysis.id.desc()).limit(max(scan, limit + offset))).all()
        items = []
        for analysis, event in rows:
            envelope = alert_of(analysis)
            if only_priorities and envelope['priority'] not in only_priorities:
                continue
            items.append({
                'analysis_id': analysis.id, 'event_id': analysis.event_id,
                'title': (event.title if event is not None else '') or 'Untitled event',
                'event_type': (event.event_type if event is not None else 'OTHER'),
                'importance': max(envelope['importance'],
                                  float(getattr(event, 'importance', 0) or 0)),
                'priority': envelope['priority'], 'novelty': envelope['novelty'],
                'created_at': analysis.created_at,
            })
        total = len(items)
        return items[offset:offset + limit], total

    def event_detail(self, event_id):
        with self.db.session() as s:
            event = s.get(Event, int(event_id))
            if event is None:
                return None
            analysis = s.scalars(select(Analysis).where(Analysis.event_id == event.id)
                                 .order_by(Analysis.id.desc()).limit(1)).first()
            urls = [u for u in s.scalars(select(NewsItem.url)
                                         .where(NewsItem.event_id == event.id)
                                         .order_by(NewsItem.id.desc()).limit(10)) if u]
            alert_count = int(s.scalar(select(func.count()).select_from(Analysis)
                                       .where(Analysis.event_id == event.id,
                                              Analysis.alerted.is_(True))) or 0)
            envelope = alert_of(analysis) if analysis is not None else {}
            payload = envelope.get('payload') or {}
            lead = max((payload.get('assets') or {}).values(),
                       key=lambda a: a.get('confidence', 0) or 0, default={})
            return {'id': event.id, 'title': event.title, 'event_type': event.event_type,
                    'importance': max(float(event.importance or 0),
                                      float(envelope.get('importance') or 0)),
                    'status': event.status, 'article_count': event.article_count,
                    'sources': list(event.sources or []), 'assets': list(event.assets or []),
                    'created_at': event.created_at, 'updated_at': event.updated_at,
                    'novelty': envelope.get('novelty', 'NEW'),
                    'priority': envelope.get('priority', 'NONE'),
                    'verdict': envelope.get('verdict', ''),
                    'mechanism': lead.get('mechanism', ''),
                    'impact': lead.get('market_impact', ''),
                    'risks': list(payload.get('key_risks') or []),
                    'urls': urls, 'alerts': alert_count,
                    'analysis_id': getattr(analysis, 'id', None),
                    'alerted': bool(getattr(analysis, 'alerted', False))}

    def search_events(self, term, *, limit=8):
        pattern = f'%{_like(term)}%'
        with self.db.session() as s:
            events = list(s.scalars(select(Event)
                                    .where(or_(Event.title.ilike(pattern, escape='\\'),
                                               Event.entity.ilike(pattern, escape='\\'),
                                               Event.target.ilike(pattern, escape='\\'),
                                               Event.event_type.ilike(pattern, escape='\\')))
                                    .order_by(Event.importance.desc(), Event.id.desc())
                                    .limit(max(1, limit))))
            found = {e.id for e in events}
            if len(events) < limit:
                extra_ids = [row[0] for row in s.execute(
                    select(NewsItem.event_id).where(NewsItem.event_id.is_not(None),
                                                    or_(NewsItem.title.ilike(pattern, escape='\\'),
                                                        NewsItem.source.ilike(pattern, escape='\\')))
                    .order_by(NewsItem.id.desc()).limit(50)).all() if row[0] not in found]
            else:
                extra_ids = []
            for event_id in dict.fromkeys(extra_ids):
                if len(events) >= limit:
                    break
                event = s.get(Event, event_id)
                if event is not None:
                    events.append(event)
            out = []
            for event in events:
                analysis = s.scalars(select(Analysis).where(Analysis.event_id == event.id)
                                     .order_by(Analysis.id.desc()).limit(1)).first()
                envelope = alert_of(analysis) if analysis is not None else {}
                out.append({'event_id': event.id, 'title': event.title,
                            'event_type': event.event_type,
                            'importance': float(event.importance or 0),
                            'priority': envelope.get('priority', 'NONE'),
                            'created_at': event.created_at})
            return out

    def events_page(self, offset=0, limit=8):
        with self.db.session() as s:
            total = int(s.scalar(select(func.count()).select_from(Event)) or 0)
            events = list(s.scalars(select(Event).order_by(Event.id.desc())
                                    .offset(max(0, offset)).limit(max(1, limit))))
            ids = [e.id for e in events]
            alerts = {}
            if ids:
                alerts = {event_id: int(count) for event_id, count in
                          s.execute(select(Analysis.event_id, func.count())
                                    .where(Analysis.event_id.in_(ids), Analysis.alerted.is_(True))
                                    .group_by(Analysis.event_id))}
            return [{'id': e.id, 'title': e.title, 'event_type': e.event_type,
                     'importance': float(e.importance or 0), 'article_count': e.article_count,
                     'alerts': alerts.get(e.id, 0), 'created_at': e.created_at,
                     'status': e.status} for e in events], total

    def related_events(self, event_id, limit=5):
        with self.db.session() as s:
            event = s.get(Event, int(event_id))
            if event is None:
                return []
            assets = set(event.assets or [])
            rows = list(s.scalars(select(Event)
                                  .where(Event.id != event.id, Event.event_type == event.event_type)
                                  .order_by(Event.id.desc()).limit(40)))
            out = []
            for row in rows:
                if assets and not (assets & set(row.assets or [])):
                    continue
                out.append({'event_id': row.id, 'title': row.title, 'event_type': row.event_type,
                            'importance': float(row.importance or 0), 'priority': 'NONE',
                            'created_at': row.created_at})
                if len(out) >= limit:
                    break
            return out

    def market_overview(self, hours=24):
        since = utcnow() - timedelta(hours=hours)
        with self.db.session() as s:
            events = int(s.scalar(select(func.count()).select_from(Event)
                                  .where(Event.created_at >= since)) or 0)
            rows = s.execute(select(Analysis, Event)
                             .join(Event, Event.id == Analysis.event_id, isouter=True)
                             .where(Analysis.alerted.is_(True), Analysis.created_at >= since)
                             .order_by(Analysis.id.desc()).limit(300)).all()
            top_rows = list(s.scalars(select(Event).where(Event.created_at >= since)
                                      .order_by(Event.importance.desc()).limit(5)))
        by_priority, by_group = {}, {}
        from .subscription import event_group
        for analysis, event in rows:
            envelope = alert_of(analysis)
            by_priority[envelope['priority']] = by_priority.get(envelope['priority'], 0) + 1
            group = event_group(getattr(event, 'event_type', 'OTHER'))
            by_group[group] = by_group.get(group, 0) + 1
        return {'window_hours': hours, 'events': events, 'alerts': len(rows),
                'by_priority': by_priority, 'by_group': by_group,
                'top': [{'event_id': e.id, 'title': e.title,
                         'importance': float(e.importance or 0)} for e in top_rows]}

    def alert_monitor(self):
        since = _midnight()
        with self.db.session() as s:
            outbox = {status: int(count) for status, count in
                      s.execute(select(AlertOutbox.status, func.count())
                                .group_by(AlertOutbox.status))}
            sent = int(s.scalar(select(func.count()).select_from(AlertOutbox)
                                .where(AlertOutbox.status == 'sent',
                                       AlertOutbox.created_at >= since)) or 0)
            pending = int(s.scalar(select(func.count()).select_from(AlertOutbox)
                                   .where(AlertOutbox.status == 'pending')) or 0)
            failed = int(s.scalar(select(func.count()).select_from(AlertOutbox)
                                  .where(AlertOutbox.status == 'dead')) or 0)
            rows = s.execute(select(Analysis, Event)
                             .join(Event, Event.id == Analysis.event_id, isouter=True)
                             .where(Analysis.alerted.is_(True), Analysis.created_at >= since)
                             .order_by(Analysis.id.desc()).limit(50)).all()
        counts, latest = {}, []
        for analysis, event in rows:
            envelope = alert_of(analysis)
            counts[envelope['priority']] = counts.get(envelope['priority'], 0) + 1
            latest.append({'event_id': analysis.event_id, 'priority': envelope['priority'],
                           'created_at': analysis.created_at})
        return {'today': {'sent': sent, 'failed': failed, 'pending': pending,
                          'by_priority': counts},
                'outbox': outbox, 'deliveries': self.delivery_counts(since), 'latest': latest}

    def alerts_today(self):
        since = _midnight()
        with self.db.session() as s:
            return int(s.scalar(select(func.count()).select_from(Analysis)
                                .where(Analysis.alerted.is_(True),
                                       Analysis.created_at >= since)) or 0)

    def events_today(self):
        since = _midnight()
        with self.db.session() as s:
            return int(s.scalar(select(func.count()).select_from(Event)
                                .where(Event.created_at >= since)) or 0)

    def heartbeats(self):
        """Real timestamps behind the Live System panel."""
        with self.db.session() as s:
            last_news = s.scalar(select(func.max(func.coalesce(NewsItem.fetched_at,
                                                              NewsItem.published_at))))
            last_event = s.scalar(select(func.max(Event.created_at)))
            last_analysis = s.scalar(select(func.max(Analysis.created_at)))
            last_alert = s.scalar(select(func.max(AlertOutbox.created_at))
                                  .where(AlertOutbox.status == 'sent'))
            last_delivery = s.scalar(select(func.max(BotAlertDelivery.sent_at)))
            queue = {status: int(count) for status, count in
                     s.execute(select(BatchJob.status, func.count()).group_by(BatchJob.status))}
            outbox = {status: int(count) for status, count in
                      s.execute(select(AlertOutbox.status, func.count())
                                .group_by(AlertOutbox.status))}
        return {'last_news': last_news, 'last_event': last_event, 'last_analysis': last_analysis,
                'last_alert': last_alert, 'last_delivery': last_delivery,
                'queue': queue, 'outbox': outbox}

    def model_stats(self, hours=24):
        since = utcnow() - timedelta(hours=hours)
        with self.db.session() as s:
            ok_sum = func.sum(case((ModelVote.ok.is_(True), 1), else_=0))
            rows = s.execute(select(ModelVote.model_name, ModelVote.stage, func.count(), ok_sum,
                                    func.avg(ModelVote.latency_ms), func.max(ModelVote.created_at))
                             .where(ModelVote.created_at >= since)
                             .group_by(ModelVote.model_name, ModelVote.stage)).all()
        out = {}
        for name, stage, total, ok, latency, last in rows:
            entry = out.setdefault(name, {'requests': 0, 'success': 0, 'errors': 0,
                                          'avg_latency_ms': 0.0, 'last_used': None,
                                          'stages': set()})
            entry['requests'] += int(total or 0)
            entry['success'] += int(ok or 0)
            entry['errors'] += int(total or 0) - int(ok or 0)
            entry['avg_latency_ms'] = float(latency or 0)
            entry['stages'].add(stage)
            if last and (entry['last_used'] is None or last > entry['last_used']):
                entry['last_used'] = last
        for entry in out.values():
            entry['stages'] = sorted(entry['stages'])
        return out

    def database_ok(self):
        try:
            with self.db.session() as s:
                s.scalar(select(func.count()).select_from(Event).limit(1))
            return True
        except Exception:
            return False

    def iter_alertable_users(self, batch=500):
        """Stream users that could receive an alert (paged, ORM-free output)."""
        offset = 0
        while True:
            with self.db.session() as s:
                rows = list(s.scalars(select(BotUser)
                                      .where(BotUser.status == STATUS_ACTIVE,
                                             BotUser.alerts_enabled.is_(True))
                                      .order_by(BotUser.id)
                                      .offset(offset).limit(batch)))
                users = [as_user(r) for r in rows]
            if not users:
                return
            for user in users:
                yield user
            if len(users) < batch:
                return
            offset += batch

    def alert_meta_for_text(self, text):
        """Resolve the routing envelope for an outbox message.

        Lets the sender fan an alert out to subscribers WITHOUT changing the
        pipeline call signature (`bot.send_alert(row.text)` still works).
        """
        if not text:
            return None
        with self.db.session() as s:
            row = s.scalars(select(AlertOutbox).where(AlertOutbox.text == text)
                            .order_by(AlertOutbox.id.desc()).limit(1)).first()
            if row is None:
                return None
            analysis = s.get(Analysis, row.analysis_id)
            if analysis is None:
                return {'outbox_id': row.id}
            event = s.get(Event, analysis.event_id)
            envelope = alert_of(analysis)
            return {'outbox_id': row.id, 'analysis_id': analysis.id,
                    'event_id': analysis.event_id,
                    'event_type': getattr(event, 'event_type', 'OTHER'),
                    'assets': envelope['assets'] or list(getattr(event, 'assets', None) or []),
                    'priority': envelope['priority'], 'importance': envelope['importance'],
                    'novelty': envelope['novelty'], 'price_impact': envelope['price_impact'],
                    'is_critical': envelope['is_critical'],
                    'title': getattr(event, 'title', '') or '',
                    'verdict': envelope['verdict']}
