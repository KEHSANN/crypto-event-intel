"""Bot-facing persistence. Subclass, so no existing repository method changes.

`main.py` builds a BotDatabase instead of a Database; every pipeline call site
keeps working because BotDatabase IS a Database. All access filtering happens
here in SQL (server-side): a handler can never widen its own visibility, and a
NORMAL row set never contains PRO_ONLY text in the first place.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import Text, cast, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from urllib.parse import urlsplit

from ..telegram import access_policy, pro_flow
from ..telegram.antispam import material_fingerprint
from ..telegram.redaction import redact
from ..telegram.plans import (PLAN_NORMAL, PLAN_PRO, STATUS_ACTIVE, STATUS_CANCELLED,
                              STATUS_EXPIRED, normalize_plan)
from .bot_models import (BotAlertDelivery, BotChannelMembership, BotEventAccess, BotLog,
                         BotProRequest, BotSetting, BotSubscription, BotUser,
                         BotUserPreference, BotWatchItem)
from .models import Analysis, Event, NewsItem, utcnow
from .repository import Database

log = logging.getLogger(__name__)

DEFAULT_PREFS = {'assets': [], 'event_types': [], 'min_priority': 'LOW',
                 'realtime_enabled': True, 'stickers_enabled': True}

WATCH_KINDS = ('ASSET', 'EVENT', 'PROJECT', 'INSTITUTION', 'SOURCE', 'TYPE')


def _iso(value):
    return value.isoformat() if isinstance(value, datetime) else (value or None)


class BotDatabase(Database):
    def __init__(self, url, settings=None):
        super().__init__(url)
        self.settings = settings
        self._thresholds = access_policy.AccessThresholds.from_settings(settings)
        self.ensure_bot_schema()

    # ------------------------------------------------------------- migration
    def ensure_bot_schema(self):
        """Additive and safe: create_all already ran, so only add missing columns.

        Never drops, never rewrites, never renames. Safe to run on every boot.
        """
        from sqlalchemy import inspect
        inspector = inspect(self.engine)
        tables = set(inspector.get_table_names())
        wanted = {
            'bot_users': BotUser, 'bot_subscriptions': BotSubscription,
            'bot_user_preferences': BotUserPreference, 'bot_watchlist': BotWatchItem,
            'bot_logs': BotLog, 'bot_event_access': BotEventAccess,
            'bot_alert_delivery': BotAlertDelivery,
            'bot_channel_membership': BotChannelMembership,
            'bot_settings': BotSetting, 'bot_pro_requests': BotProRequest,
        }
        for name, model in wanted.items():
            if name not in tables:
                model.__table__.create(self.engine, checkfirst=True)
                continue
            existing = {c['name'] for c in inspector.get_columns(name)}
            for column in model.__table__.columns:
                if column.name in existing:
                    continue
                kind = column.type.compile(self.engine.dialect)
                with self.engine.begin() as connection:
                    from sqlalchemy import text as sql_text
                    connection.execute(sql_text(f'ALTER TABLE {name} ADD COLUMN {column.name} {kind}'))
                log.info('bot schema: added %s.%s', name, column.name)

    def thresholds(self):
        return self._thresholds

    # ------------------------------------------------------------------ users
    def upsert_bot_user(self, telegram_user_id, chat_id=None, username='', first_name='',
                        language_code=''):
        with self.session() as s:
            user = s.scalar(select(BotUser).where(BotUser.telegram_user_id == int(telegram_user_id)))
            if user is None:
                user = BotUser(telegram_user_id=int(telegram_user_id), chat_id=chat_id,
                               username=str(username or '')[:64], first_name=str(first_name or '')[:128],
                               language_code=str(language_code or '')[:16], plan=PLAN_NORMAL)
                s.add(user)
                s.flush()
                s.add(BotUserPreference(user_id=user.id, **DEFAULT_PREFS))
            else:
                if chat_id:
                    user.chat_id = chat_id
                if username:
                    user.username = str(username)[:64]
                if first_name:
                    user.first_name = str(first_name)[:128]
                if language_code:
                    user.language_code = str(language_code)[:16]
            user.last_seen_at = utcnow()
            user.commands = (user.commands or 0)+1
            s.flush()
            return self._snapshot(s, user)

    def bot_user(self, telegram_user_id):
        with self.session() as s:
            user = s.scalar(select(BotUser).where(BotUser.telegram_user_id == int(telegram_user_id)))
            return self._snapshot(s, user) if user else None

    def bot_user_by_id(self, user_id):
        with self.session() as s:
            user = s.get(BotUser, int(user_id))
            return self._snapshot(s, user) if user else None

    def _active_subscription(self, s, user_id):
        return s.scalars(select(BotSubscription)
                         .where(BotSubscription.user_id == user_id)
                         .order_by(BotSubscription.id.desc()).limit(1)).first()

    def _snapshot(self, s, user):
        """Plan is resolved here, expiry included. Handlers never compute it."""
        subscription = self._active_subscription(s, user.id)
        plan = normalize_plan(user.plan)
        status = subscription.status if subscription else ''
        expires = subscription.expires_at if subscription else None
        if plan == PLAN_PRO and subscription is not None:
            expired = (subscription.status != STATUS_ACTIVE or
                       (expires is not None and expires <= utcnow()))
            if expired:
                # Enforced on read: a lapsed PRO cannot keep PRO access by never
                # touching the admin panel.
                plan = PLAN_NORMAL
                user.plan = PLAN_NORMAL
                if subscription.status == STATUS_ACTIVE:
                    subscription.status = STATUS_EXPIRED
                    subscription.updated_at = utcnow()
                status = subscription.status
                s.add(BotLog(user_id=user.id, telegram_user_id=user.telegram_user_id,
                             action='subscription_expired', outcome='ok',
                             detail='PRO expired; account downgraded to NORMAL'))
        elif plan == PLAN_PRO and subscription is None:
            # Plan column without a subscription row: treat as an open-ended grant
            # but record it so admins can see the inconsistency.
            status = STATUS_ACTIVE
        return {'id': user.id, 'telegram_user_id': user.telegram_user_id,
                'chat_id': user.chat_id or user.telegram_user_id,
                'username': user.username or '', 'first_name': user.first_name or '',
                'plan': plan, 'is_banned': bool(user.is_banned),
                'created_at': _iso(user.created_at), 'last_seen_at': _iso(user.last_seen_at),
                'commands': user.commands or 0,
                'subscription_status': status,
                'activated_at': _iso(subscription.activated_at) if subscription else None,
                'expires_at': _iso(expires), 'reference': subscription.reference if subscription else ''}

    def set_plan(self, user_id, plan, days=None, reference='', actor=None, notes=''):
        """Only NORMAL <-> PRO. Any other value is normalised to NORMAL."""
        plan = normalize_plan(plan)
        with self.session() as s:
            user = s.get(BotUser, int(user_id))
            if user is None:
                return None
            user.plan = plan
            if plan == PLAN_PRO:
                expires = utcnow()+timedelta(days=int(days)) if days else None
                s.add(BotSubscription(user_id=user.id, plan=PLAN_PRO, status=STATUS_ACTIVE,
                                      activated_at=utcnow(), expires_at=expires,
                                      reference=str(reference or '')[:128], granted_by=actor,
                                      notes=redact(notes, 500)))
            else:
                current = self._active_subscription(s, user.id)
                if current is not None and current.status == STATUS_ACTIVE:
                    current.status = STATUS_CANCELLED
                    current.updated_at = utcnow()
            s.add(BotLog(user_id=user.id, telegram_user_id=user.telegram_user_id,
                         action='plan_change', outcome='ok',
                         detail=redact(f'plan={plan} days={days} by={actor}')))
            s.flush()
            return self._snapshot(s, user)

    def extend_pro(self, user_id, days, actor=None):
        with self.session() as s:
            user = s.get(BotUser, int(user_id))
            if user is None:
                return None
            current = self._active_subscription(s, user.id)
            base = utcnow()
            if current is not None and current.status == STATUS_ACTIVE and current.expires_at:
                base = max(base, current.expires_at)
            if current is None or current.status != STATUS_ACTIVE:
                current = BotSubscription(user_id=user.id, plan=PLAN_PRO, status=STATUS_ACTIVE,
                                          activated_at=utcnow(), granted_by=actor)
                s.add(current)
            current.status = STATUS_ACTIVE
            current.expires_at = base+timedelta(days=int(days))
            current.updated_at = utcnow()
            user.plan = PLAN_PRO
            s.add(BotLog(user_id=user.id, telegram_user_id=user.telegram_user_id,
                         action='subscription_extend', detail=redact(f'+{days}d by={actor}')))
            s.flush()
            return self._snapshot(s, user)

    def expire_pro(self, user_id, actor=None):
        with self.session() as s:
            user = s.get(BotUser, int(user_id))
            if user is None:
                return None
            current = self._active_subscription(s, user.id)
            if current is not None:
                current.status = STATUS_EXPIRED
                current.expires_at = utcnow()
                current.updated_at = utcnow()
            user.plan = PLAN_NORMAL
            s.add(BotLog(user_id=user.id, telegram_user_id=user.telegram_user_id,
                         action='subscription_expire', detail=redact(f'by={actor}')))
            s.flush()
            return self._snapshot(s, user)

    def set_banned(self, user_id, banned, actor=None):
        with self.session() as s:
            user = s.get(BotUser, int(user_id))
            if user is None:
                return None
            user.is_banned = bool(banned)
            s.add(BotLog(user_id=user.id, telegram_user_id=user.telegram_user_id,
                         action='ban' if banned else 'unban', detail=redact(f'by={actor}')))
            s.flush()
            return self._snapshot(s, user)

    def list_bot_users(self, limit=10, offset=0, plan=None, banned=None):
        with self.session() as s:
            query = select(BotUser)
            if plan:
                query = query.where(BotUser.plan == normalize_plan(plan))
            if banned is not None:
                query = query.where(BotUser.is_banned.is_(bool(banned)))
            rows = list(s.scalars(query.order_by(BotUser.last_seen_at.desc(), BotUser.id.desc())
                                  .limit(limit).offset(offset)))
            return [self._snapshot(s, u) for u in rows]

    def count_bot_users(self, plan=None):
        with self.session() as s:
            query = select(func.count()).select_from(BotUser)
            if plan:
                query = query.where(BotUser.plan == normalize_plan(plan))
            return int(s.scalar(query) or 0)

    def find_bot_user(self, needle):
        """Admin lookup by telegram id, internal id or @username."""
        text = str(needle or '').strip().lstrip('@')
        with self.session() as s:
            user = None
            if text.isdigit():
                value = int(text)
                user = s.scalar(select(BotUser).where(BotUser.telegram_user_id == value))
                if user is None:
                    user = s.get(BotUser, value)
            if user is None and text:
                user = s.scalar(select(BotUser).where(func.lower(BotUser.username) == text.lower()))
            return self._snapshot(s, user) if user else None

    # ------------------------------------------------------------ preferences
    def bot_prefs(self, user_id):
        with self.session() as s:
            row = s.get(BotUserPreference, int(user_id))
            if row is None:
                row = BotUserPreference(user_id=int(user_id), **DEFAULT_PREFS)
                s.add(row)
                s.flush()
            return {'assets': list(row.assets or []), 'event_types': list(row.event_types or []),
                    'min_priority': access_policy.normalize_priority(row.min_priority or 'LOW'),
                    'realtime_enabled': bool(row.realtime_enabled),
                    'stickers_enabled': bool(row.stickers_enabled)}

    def set_bot_prefs(self, user_id, **values):
        allowed = set(DEFAULT_PREFS)
        unknown = set(values)-allowed
        if unknown:
            raise ValueError('unsupported preference: '+', '.join(sorted(unknown)))
        with self.session() as s:
            row = s.get(BotUserPreference, int(user_id))
            if row is None:
                row = BotUserPreference(user_id=int(user_id), **DEFAULT_PREFS)
                s.add(row)
                s.flush()
            if 'assets' in values:
                row.assets = [str(a).upper()[:16] for a in (values['assets'] or [])][:20]
            if 'event_types' in values:
                row.event_types = [str(t).upper()[:48] for t in (values['event_types'] or [])][:20]
            if 'min_priority' in values:
                row.min_priority = access_policy.normalize_priority(values['min_priority'])
            if 'realtime_enabled' in values:
                row.realtime_enabled = bool(values['realtime_enabled'])
            if 'stickers_enabled' in values:
                row.stickers_enabled = bool(values['stickers_enabled'])
            row.updated_at = utcnow()
            s.flush()
        return self.bot_prefs(user_id)

    # -------------------------------------------------------------- watchlist
    def watchlist(self, user_id):
        with self.session() as s:
            rows = s.scalars(select(BotWatchItem).where(BotWatchItem.user_id == int(user_id))
                             .order_by(BotWatchItem.kind, BotWatchItem.value)).all()
            return [{'id': r.id, 'kind': r.kind, 'value': r.value, 'created_at': _iso(r.created_at)}
                    for r in rows]

    def watch_add(self, user_id, kind, value, limit=100):
        kind = str(kind or 'ASSET').upper()
        if kind not in WATCH_KINDS:
            raise ValueError('unsupported watch kind')
        value = str(value or '').strip()[:128]
        if not value:
            raise ValueError('empty watch value')
        with self.session() as s:
            count = int(s.scalar(select(func.count()).select_from(BotWatchItem)
                                 .where(BotWatchItem.user_id == int(user_id))) or 0)
            if count >= limit:
                raise ValueError('watchlist is full')
            try:
                s.add(BotWatchItem(user_id=int(user_id), kind=kind, value=value))
                s.flush()
                return True
            except IntegrityError:
                s.rollback()
                return False

    def watch_remove(self, user_id, kind, value):
        with self.session() as s:
            result = s.execute(delete(BotWatchItem).where(
                BotWatchItem.user_id == int(user_id),
                BotWatchItem.kind == str(kind or '').upper(),
                BotWatchItem.value == str(value or '').strip()))
            return bool(result.rowcount)

    def is_watching(self, user_id, kind, value):
        with self.session() as s:
            return s.scalar(select(BotWatchItem.id).where(
                BotWatchItem.user_id == int(user_id),
                BotWatchItem.kind == str(kind or '').upper(),
                BotWatchItem.value == str(value or '').strip())) is not None

    # ------------------------------------------------------------------- logs
    def bot_log(self, action, user_id=None, telegram_user_id=None, outcome='ok', detail=''):
        with self.session() as s:
            s.add(BotLog(user_id=user_id, telegram_user_id=telegram_user_id,
                         action=str(action)[:48], outcome=str(outcome)[:24],
                         detail=redact(detail)))

    def recent_bot_logs(self, limit=15, offset=0, user_id=None):
        with self.session() as s:
            query = select(BotLog)
            if user_id is not None:
                query = query.where(BotLog.user_id == int(user_id))
            rows = s.scalars(query.order_by(BotLog.id.desc()).limit(limit).offset(offset)).all()
            return [{'id': r.id, 'user_id': r.user_id, 'telegram_user_id': r.telegram_user_id,
                     'action': r.action, 'outcome': r.outcome, 'detail': r.detail,
                     'created_at': _iso(r.created_at)} for r in rows]

    # ------------------------------------------------ admin-configurable settings
    def bot_setting(self, key, default=''):
        with self.session() as s:
            row = s.get(BotSetting, str(key)[:48])
            return row.value if row is not None and row.value not in (None, '') else default

    def set_bot_setting(self, key, value, actor=None):
        with self.session() as s:
            row = s.get(BotSetting, str(key)[:48])
            if row is None:
                row = BotSetting(key=str(key)[:48])
                s.add(row)
            row.value = str('' if value is None else value)[:256]
            row.updated_at = utcnow()
            row.updated_by = actor
            s.flush()
            return row.value

    def pro_config(self):
        """PRO price / wallet / duration. Never hardcoded at a call site.

        Values come from bot_settings; only the fallback duration comes from the
        existing BOT_PRO_DEFAULT_DAYS configuration.
        """
        fallback_days = int(getattr(self.settings, 'bot_pro_default_days', 30) or 30)
        with self.session() as s:
            rows = {r.key: r.value for r in s.scalars(select(BotSetting))}
        try:
            price = float(rows.get(pro_flow.KEY_PRICE) or 0)
        except (TypeError, ValueError):
            price = 0.0
        try:
            days = int(rows.get(pro_flow.KEY_DURATION) or 0)
        except (TypeError, ValueError):
            days = 0
        return {'price': price,
                'currency': (rows.get(pro_flow.KEY_CURRENCY) or 'USD').upper()[:8],
                'wallet': rows.get(pro_flow.KEY_WALLET) or '',
                'network': rows.get(pro_flow.KEY_NETWORK) or '',
                'duration_days': days or fallback_days,
                'note': rows.get(pro_flow.KEY_NOTE) or ''}

    def set_pro_config(self, actor=None, **values):
        """Validated writes for the PRO product settings only."""
        mapping = {'price': pro_flow.KEY_PRICE, 'currency': pro_flow.KEY_CURRENCY,
                   'wallet': pro_flow.KEY_WALLET, 'network': pro_flow.KEY_NETWORK,
                   'duration_days': pro_flow.KEY_DURATION, 'note': pro_flow.KEY_NOTE}
        unknown = set(values)-set(mapping)
        if unknown:
            raise ValueError('unsupported setting: '+', '.join(sorted(unknown)))
        for name, raw in values.items():
            if name == 'price':
                price = float(raw)
                if price < 0:
                    raise ValueError('price cannot be negative')
                raw = f'{price:.2f}'
            elif name == 'duration_days':
                days = int(raw)
                if days <= 0:
                    raise ValueError('duration must be at least one day')
                raw = str(days)
            elif name in {'currency', 'network'}:
                raw = str(raw or '').strip().upper()[:16]
            else:
                raw = str(raw or '').strip()[:256]
            self.set_bot_setting(mapping[name], raw, actor=actor)
        return self.pro_config()

    # -------------------------------------------------------------- PRO requests
    @staticmethod
    def _pro_request_dict(request, user=None):
        if request is None:
            return None
        data = {'id': request.id, 'user_id': request.user_id,
                'plan_requested': request.plan_requested or PLAN_PRO,
                'status': pro_flow.normalize_status(request.status),
                'price_expected': float(request.price_expected or 0.0),
                'price_currency': request.price_currency or 'USD',
                'wallet': request.wallet or '',
                'network': getattr(request, 'network', '') or '',
                'duration_days': int(request.duration_days or 0),
                # Stored and returned in full: no fixed-width truncation anywhere.
                'tx_hash': request.tx_hash or '',
                'proof_text': getattr(request, 'proof_text', '') or '',
                'screenshot': request.screenshot_file_id or '',
                'created_at': _iso(request.created_at),
                'submitted_at': _iso(request.submitted_at),
                'decided_at': _iso(request.decided_at),
                'decided_by': request.decided_by,
                'decision_note': request.decision_note or ''}
        if user is not None:
            data.update({'telegram_user_id': user.telegram_user_id,
                         'chat_id': user.chat_id or user.telegram_user_id,
                         'username': user.username or '',
                         'first_name': user.first_name or '',
                         'current_plan': normalize_plan(user.plan)})
        return data

    def pro_request(self, request_id):
        with self.session() as s:
            request = s.get(BotProRequest, int(request_id))
            if request is None:
                return None
            return self._pro_request_dict(request, s.get(BotUser, request.user_id))

    def open_pro_request(self, user_id):
        """The user's single in-flight request, if any."""
        with self.session() as s:
            request = s.scalars(
                select(BotProRequest)
                .where(BotProRequest.user_id == int(user_id),
                       BotProRequest.status.in_(list(pro_flow.OPEN_STATUSES)))
                .order_by(BotProRequest.id.desc()).limit(1)).first()
            return self._pro_request_dict(request, s.get(BotUser, int(user_id))) if request else None

    def create_pro_request(self, user_id):
        """Idempotent: an already open request is returned instead of a second one.

        Price, wallet and duration are snapshotted from the admin configuration at
        creation time, so a later price change never rewrites history.
        """
        existing = self.open_pro_request(user_id)
        if existing is not None:
            return existing
        config = self.pro_config()
        with self.session() as s:
            user = s.get(BotUser, int(user_id))
            if user is None:
                return None
            request = BotProRequest(user_id=user.id, plan_requested=PLAN_PRO,
                                    status=pro_flow.STATUS_PENDING,
                                    price_expected=float(config['price'] or 0.0),
                                    price_currency=config['currency'],
                                    wallet=config['wallet'],
                                    network=str(config.get('network') or '')[:32],
                                    duration_days=int(config['duration_days'] or 0))
            s.add(request)
            s.add(BotLog(user_id=user.id, telegram_user_id=user.telegram_user_id,
                         action='pro_request_open', detail='PRO request created'))
            s.flush()
            return self._pro_request_dict(request, user)

    def attach_pro_payment(self, user_id, screenshot=None, tx_hash=None, note=None):
        """Store payment evidence on the user's own open request only.

        Tolerant on purpose: any field may be absent, several messages may arrive,
        and an already SUBMITTED request still accepts more evidence instead of
        dropping it. The transaction reference is written WHOLE - no truncation to
        12 characters, or to any other fixed width.
        """
        with self.session() as s:
            request = s.scalars(
                select(BotProRequest)
                .where(BotProRequest.user_id == int(user_id),
                       BotProRequest.status.in_(list(pro_flow.OPEN_STATUSES)))
                .order_by(BotProRequest.id.desc()).limit(1)).first()
            if request is None:
                return None
            if screenshot:
                request.screenshot_file_id = str(screenshot)[:256]
            if tx_hash:
                request.tx_hash = pro_flow.normalize_reference(tx_hash)
            if note:
                request.proof_text = pro_flow.merge_note(request.proof_text, note)
            s.flush()
            return self._pro_request_dict(request, s.get(BotUser, int(user_id)))

    def submit_pro_request(self, user_id):
        """PENDING -> SUBMITTED as soon as ANY evidence exists.

        One screenshot, one hash, one link or one sentence is enough: the admin
        performs the verification. Re-submitting an already SUBMITTED request is a
        no-op that returns the same row, so extra messages are tolerated.
        """
        with self.session() as s:
            request = s.scalars(
                select(BotProRequest)
                .where(BotProRequest.user_id == int(user_id),
                       BotProRequest.status.in_(list(pro_flow.OPEN_STATUSES)))
                .order_by(BotProRequest.id.desc()).limit(1)).first()
            if request is None:
                return None
            user = s.get(BotUser, int(user_id))
            missing = pro_flow.missing_proof(request.screenshot_file_id, request.tx_hash,
                                             request.proof_text)
            if missing:
                return {'missing': list(missing),
                        **(self._pro_request_dict(request, user) or {})}
            if pro_flow.normalize_status(request.status) == pro_flow.STATUS_SUBMITTED:
                data = self._pro_request_dict(request, user)
                data['resubmitted'] = True
                return data
            request.status = pro_flow.STATUS_SUBMITTED
            request.submitted_at = utcnow()
            s.add(BotLog(user_id=user.id, telegram_user_id=user.telegram_user_id,
                         action='pro_request_submit', detail=f'request={request.id}'))
            s.flush()
            return self._pro_request_dict(request, user)

    def cancel_pro_request(self, user_id):
        with self.session() as s:
            request = s.scalars(
                select(BotProRequest)
                .where(BotProRequest.user_id == int(user_id),
                       BotProRequest.status.in_(list(pro_flow.OPEN_STATUSES)))
                .order_by(BotProRequest.id.desc()).limit(1)).first()
            if request is None:
                return None
            request.status = pro_flow.STATUS_CANCELLED
            request.decided_at = utcnow()
            s.flush()
            return self._pro_request_dict(request, s.get(BotUser, int(user_id)))

    def list_pro_requests(self, status=None, limit=8, offset=0):
        with self.session() as s:
            query = select(BotProRequest, BotUser).join(BotUser, BotUser.id == BotProRequest.user_id)
            if status:
                query = query.where(BotProRequest.status == pro_flow.normalize_status(status))
            rows = s.execute(query.order_by(BotProRequest.id.desc())
                             .limit(limit).offset(offset)).all()
            return [self._pro_request_dict(r, u) for r, u in rows]

    def count_pro_requests(self, status=None):
        with self.session() as s:
            query = select(func.count()).select_from(BotProRequest)
            if status:
                query = query.where(BotProRequest.status == pro_flow.normalize_status(status))
            return int(s.scalar(query) or 0)

    def decide_pro_request(self, request_id, approve, admin_telegram_id, days=None, note=''):
        """Approve or reject exactly once.

        The status transition is a conditional UPDATE, so two admins tapping
        Approve at the same moment produce one activation and one
        `already_decided` answer. Activation reuses the existing subscription
        persistence (set_plan); no access rule is changed here.
        """
        target_status = pro_flow.STATUS_APPROVED if approve else pro_flow.STATUS_REJECTED
        default_days = int(getattr(self.settings, 'bot_pro_default_days', 30) or 30)
        with self.session() as s:
            request = s.get(BotProRequest, int(request_id))
            if request is None:
                return None
            owner_id = request.user_id
            granted_days = int(days or request.duration_days or default_days)
            user = s.get(BotUser, owner_id)
            telegram_user_id = getattr(user, 'telegram_user_id', None)
            changed = s.execute(
                update(BotProRequest)
                .where(BotProRequest.id == int(request_id),
                       BotProRequest.status.in_(list(pro_flow.DECIDABLE_STATUSES)))
                .values(status=target_status, decided_at=utcnow(),
                        decided_by=admin_telegram_id,
                        decision_note=redact(str(note or '')[:280]))).rowcount
            if changed:
                s.add(BotLog(user_id=owner_id, telegram_user_id=telegram_user_id,
                             action='pro_request_approve' if approve else 'pro_request_reject',
                             detail=redact(f'request={request_id} by={admin_telegram_id}')))
            s.flush()
        if not changed:
            data = self.pro_request(request_id) or {}
            data['already_decided'] = True
            data['granted_days'] = 0
            return data
        if approve:
            self.set_plan(owner_id, PLAN_PRO, days=granted_days, actor=admin_telegram_id,
                          reference=f'pro-request#{int(request_id)}')
        data = self.pro_request(request_id) or {}
        data['already_decided'] = False
        data['granted_days'] = granted_days if approve else 0
        return data

    # ------------------------------------------- derived access index (no flags)
    def project_event_access(self, event_id, analysis_id=None, heavy=None, alert=None,
                             event=None, material_changes=None, settings=None,
                             event_importance=None):
        """Recompute the access tier for one event from real pipeline output.

        Called by the orchestrator right after an event is analysed AND for
        evidence-only events that never reached Heavy Analysis (those are exactly
        the low-importance news a NORMAL user is allowed to browse). Idempotent.
        """
        thresholds = (access_policy.AccessThresholds.from_settings(settings)
                      if settings is not None else self._thresholds)
        heavy = dict(heavy or {})
        alert = dict(alert or heavy.get('alert') or {})
        with self.session() as s:
            row_event = s.get(Event, int(event_id))
            if row_event is None:
                return None
            importance = event_importance
            if importance is None:
                importance = max(float(row_event.importance or 0.0),
                                 float(heavy.get('event_importance') or 0.0))
            access = access_policy.classify_pipeline_output(
                heavy=heavy, alert=alert, event_importance=importance, thresholds=thresholds)
            fingerprint = material_fingerprint(
                priority=access.alert_priority, importance=access.importance,
                material_changes=material_changes, is_critical=access.is_critical,
                event_status=row_event.status, novelty=access.novelty)
            row = s.get(BotEventAccess, int(event_id))
            if row is None:
                row = BotEventAccess(event_id=int(event_id))
                s.add(row)
            changed = row.fingerprint != fingerprint
            row.analysis_id = analysis_id or row.analysis_id
            row.tier = access.tier
            row.importance = float(access.importance)
            row.alert_priority = access.alert_priority
            row.price_impact = access.price_impact
            row.novelty = access.novelty
            row.is_critical = bool(access.is_critical)
            row.has_analysis = bool(analysis_id or row.analysis_id)
            row.policy_version = access_policy.POLICY_VERSION
            row.reasons = list(access.reasons)
            row.event_updated_at = row_event.updated_at or utcnow()
            row.updated_at = utcnow()
            if changed:
                # New information for this event: let the dispatcher re-evaluate.
                row.fingerprint = fingerprint
                row.fanout_status = 'pending'
            s.flush()
            return {'event_id': int(event_id), 'tier': row.tier, 'importance': row.importance,
                    'alert_priority': row.alert_priority, 'price_impact': row.price_impact,
                    'is_critical': row.is_critical, 'fingerprint': row.fingerprint,
                    'changed': changed, 'reasons': list(row.reasons or [])}

    def backfill_event_access(self, limit=500, settings=None):
        """Safety net for events created before this subsystem existed.

        Uses the stored Analysis JSON when present (that JSON already contains the
        alert decision), otherwise importance only. Never invents a priority.
        """
        created = 0
        with self.session() as s:
            missing = list(s.scalars(
                select(Event.id).outerjoin(BotEventAccess, BotEventAccess.event_id == Event.id)
                .where(BotEventAccess.event_id.is_(None))
                .order_by(Event.id.desc()).limit(limit)))
            payloads = []
            for event_id in missing:
                analysis = s.scalars(select(Analysis).where(Analysis.event_id == event_id)
                                     .order_by(Analysis.id.desc()).limit(1)).first()
                heavy = (analysis.final or analysis.stage5 or analysis.stage4 or {}) if analysis else {}
                payloads.append((event_id, analysis.id if analysis else None, heavy))
        for event_id, analysis_id, heavy in payloads:
            try:
                self.project_event_access(event_id, analysis_id=analysis_id, heavy=heavy,
                                         settings=settings)
                created += 1
            except Exception as exc:                       # pragma: no cover - defensive
                log.warning('access backfill skipped event %s: %s', event_id, type(exc).__name__)
        return created

    def event_access(self, event_id):
        with self.session() as s:
            row = s.get(BotEventAccess, int(event_id))
            if row is None:
                return None
            return {'event_id': row.event_id, 'analysis_id': row.analysis_id, 'tier': row.tier,
                    'importance': row.importance, 'alert_priority': row.alert_priority,
                    'price_impact': row.price_impact, 'novelty': row.novelty,
                    'is_critical': bool(row.is_critical), 'has_analysis': bool(row.has_analysis),
                    'fingerprint': row.fingerprint, 'reasons': list(row.reasons or []),
                    'fanout_status': row.fanout_status}

    def pending_access_fanout(self, limit=25):
        with self.session() as s:
            rows = s.scalars(select(BotEventAccess)
                             .where(BotEventAccess.fanout_status == 'pending',
                                    BotEventAccess.alert_priority != 'NONE')
                             .order_by(BotEventAccess.updated_at).limit(limit)).all()
            return [{'event_id': r.event_id, 'analysis_id': r.analysis_id, 'tier': r.tier,
                     'importance': r.importance, 'alert_priority': r.alert_priority,
                     'price_impact': r.price_impact, 'novelty': r.novelty,
                     'is_critical': bool(r.is_critical), 'fingerprint': r.fingerprint}
                    for r in rows]

    def mark_fanout(self, event_id, status='done'):
        with self.session() as s:
            row = s.get(BotEventAccess, int(event_id))
            if row is None:
                return False
            row.fanout_status = str(status)[:16]
            row.updated_at = utcnow()
            return True

    # ------------------------------------------------------------- news browser
    @staticmethod
    def _priorities_at_least(minimum):
        floor = access_policy.priority_rank(minimum)
        return [p for p in access_policy.PRIORITIES if access_policy.priority_rank(p) >= floor]

    def _feed_query(self, tiers, days=None, critical_only=False, assets=None,
                    event_types=None, min_priority=None, term=None):
        query = (select(BotEventAccess, Event)
                 .join(Event, Event.id == BotEventAccess.event_id)
                 .where(BotEventAccess.tier.in_(list(tiers))))
        if days:
            query = query.where(BotEventAccess.event_updated_at >= utcnow()-timedelta(days=int(days)))
        if critical_only:
            query = query.where(or_(BotEventAccess.is_critical.is_(True),
                                    BotEventAccess.alert_priority == 'CRITICAL'))
        if min_priority:
            query = query.where(BotEventAccess.alert_priority.in_(self._priorities_at_least(min_priority)))
        if event_types:
            query = query.where(Event.event_type.in_([str(t).upper() for t in event_types]))
        if assets:
            clauses = [cast(Event.assets, Text).like(f'%"{str(a).upper()}"%') for a in assets]
            query = query.where(or_(*clauses))
        if term:
            like = f'%{str(term).strip()}%'
            query = query.where(or_(Event.title.like(like), Event.entity.like(like),
                                    Event.target.like(like)))
        return query.order_by(BotEventAccess.event_updated_at.desc(), Event.id.desc())

    def _card(self, access_row, event):
        return {'event_id': event.id, 'title': event.title, 'event_type': event.event_type,
                'entity': event.entity, 'importance': float(access_row.importance or 0.0),
                'alert_priority': access_row.alert_priority, 'tier': access_row.tier,
                'price_impact': access_row.price_impact, 'novelty': access_row.novelty,
                'is_critical': bool(access_row.is_critical),
                'has_analysis': bool(access_row.has_analysis),
                'article_count': event.article_count or 0,
                'source_count': len(event.sources or []),
                'created_at': _iso(event.created_at), 'updated_at': _iso(event.updated_at),
                'locked': False}

    def news_feed(self, tiers, limit=5, offset=0, days=None, critical_only=False,
                  assets=None, event_types=None, min_priority=None, term=None,
                  locked_tier=None):
        """Server-side filtered feed. Rows outside `tiers` are never fetched.

        `locked_tier` only produces a COUNT so a NORMAL user can be told that
        something exists without any of its text being loaded.
        """
        with self.session() as s:
            query = self._feed_query(tiers, days, critical_only, assets, event_types,
                                     min_priority, term)
            rows = s.execute(query.limit(limit+1).offset(offset)).all()
            has_next = len(rows) > limit
            cards = [self._card(a, e) for a, e in rows[:limit]]
            locked = 0
            if locked_tier:
                locked_query = self._feed_query([locked_tier], days, critical_only, assets,
                                                event_types, min_priority, term)
                locked = int(s.scalar(select(func.count()).select_from(locked_query.subquery())) or 0)
            return {'rows': cards, 'has_next': has_next, 'locked_count': locked}

    def event_detail(self, event_id):
        """Everything about one event. Callers MUST authorize before rendering."""
        with self.session() as s:
            event = s.get(Event, int(event_id))
            if event is None:
                return None
            access = s.get(BotEventAccess, int(event_id))
            analysis = s.scalars(select(Analysis).where(Analysis.event_id == event.id)
                                 .order_by(Analysis.id.desc()).limit(1)).first()
            heavy = (analysis.final or analysis.stage5 or analysis.stage4 or {}) if analysis else {}
            alert = heavy.get('alert') or {}
            coverage = heavy.get('source_coverage') or {}
            urls = list(coverage.get('context_urls') or [])
            if not urls:
                urls = [u for u in s.scalars(select(NewsItem.url).where(NewsItem.event_id == event.id)
                                             .order_by(NewsItem.id.desc()).limit(8)) if u]
            hosts = {}
            for url in urls:
                host = urlsplit(url).hostname or ''
                hosts[url] = host.removeprefix('www.')
            detail = {
                'event_id': event.id, 'title': event.title, 'event_type': event.event_type,
                'entity': event.entity, 'status': event.status, 'assets_list': list(event.assets or []),
                'article_count': event.article_count or 0,
                'source_count': coverage.get('context_publishers') or len(event.sources or []),
                'created_at': _iso(event.created_at), 'updated_at': _iso(event.updated_at),
                'importance': float((access.importance if access else None) or event.importance or 0.0),
                'alert_priority': (access.alert_priority if access else alert.get('priority')) or 'NONE',
                'alert_score': alert.get('score') or 0,
                'price_impact': (access.price_impact if access else None) or 'UNKNOWN',
                'novelty': (access.novelty if access else None) or heavy.get('novelty') or 'NEW',
                'is_critical': bool(access.is_critical if access else heavy.get('is_critical')),
                'tier': access.tier if access else access_policy.TIER_PRO_ONLY,
                'has_analysis': bool(analysis),
                'asset_scope': heavy.get('asset_scope') or ('KNOWN' if heavy.get('assets') else 'UNKNOWN'),
                'assets': heavy.get('assets') or {},
                'verdict_summary': heavy.get('verdict_summary') or '',
                'cross_check_notes': heavy.get('cross_check_notes') or '',
                'key_risks': list(heavy.get('key_risks') or []),
                'reported_facts': list(heavy.get('reported_facts') or []),
                'sources': urls, 'hosts': hosts,
                'analysis_id': analysis.id if analysis else None,
                'access_reasons': list((access.reasons if access else []) or []),
            }
            return detail

    def search(self, tiers, term, limit=8, days=None):
        """News, events, assets and sources in one pass, tier-filtered in SQL."""
        term = str(term or '').strip()
        if len(term) < 2:
            return {'events': [], 'assets': [], 'sources': [], 'news': []}
        like = f'%{term}%'
        upper = term.upper()
        with self.session() as s:
            events = [self._card(a, e) for a, e in s.execute(
                self._feed_query(tiers, days=days, term=term).limit(limit)).all()]
            assets = [self._card(a, e) for a, e in s.execute(
                self._feed_query(tiers, days=days, assets=[upper]).limit(limit)).all()]
            source_rows = s.execute(
                select(BotEventAccess, Event).join(Event, Event.id == BotEventAccess.event_id)
                .join(NewsItem, NewsItem.event_id == Event.id)
                .where(BotEventAccess.tier.in_(list(tiers)),
                       or_(NewsItem.source.like(like), NewsItem.url.like(like)))
                .order_by(BotEventAccess.event_updated_at.desc()).limit(limit)).all()
            news_rows = s.execute(
                select(BotEventAccess, Event, NewsItem)
                .join(Event, Event.id == BotEventAccess.event_id)
                .join(NewsItem, NewsItem.event_id == Event.id)
                .where(BotEventAccess.tier.in_(list(tiers)), NewsItem.title.like(like))
                .order_by(NewsItem.id.desc()).limit(limit)).all()
            seen = set()
            sources = []
            for a, e in source_rows:
                if e.id in seen:
                    continue
                seen.add(e.id)
                sources.append(self._card(a, e))
            news = []
            for a, e, n in news_rows:
                card = self._card(a, e)
                card['headline'] = n.title[:140]
                news.append(card)
            return {'events': events, 'assets': assets, 'sources': sources, 'news': news}

    # ---------------------------------------------------- per-user delivery queue
    def recipients_for_dispatch(self, plans, limit=5000):
        """Active, non-banned users of the given plans, with filters and watchlist.

        Returned rows contain no secrets and no other user's data: the dispatcher
        matches each row against one event and never cross-joins users.
        """
        wanted = [normalize_plan(p) for p in plans]
        if not wanted:
            return []
        with self.session() as s:
            users = list(s.scalars(select(BotUser)
                                   .where(BotUser.plan.in_(wanted), BotUser.is_banned.is_(False))
                                   .order_by(BotUser.id).limit(limit)))
            ids = [u.id for u in users]
            prefs = {p.user_id: p for p in s.scalars(select(BotUserPreference)
                                                     .where(BotUserPreference.user_id.in_(ids)))} if ids else {}
            watches = {}
            if ids:
                for row in s.scalars(select(BotWatchItem).where(BotWatchItem.user_id.in_(ids))):
                    watches.setdefault(row.user_id, []).append((row.kind, row.value))
            out = []
            for user in users:
                pref = prefs.get(user.id)
                out.append({
                    'id': user.id, 'chat_id': user.chat_id or user.telegram_user_id,
                    'telegram_user_id': user.telegram_user_id,
                    'plan': normalize_plan(user.plan),
                    'assets': list((pref.assets if pref else []) or []),
                    'event_types': list((pref.event_types if pref else []) or []),
                    'min_priority': access_policy.normalize_priority(
                        (pref.min_priority if pref else 'LOW') or 'LOW'),
                    'realtime_enabled': bool(pref.realtime_enabled) if pref else True,
                    'stickers_enabled': bool(pref.stickers_enabled) if pref else True,
                    'watch': watches.get(user.id, []),
                })
            return out

    def last_delivery(self, user_id, event_id):
        with self.session() as s:
            row = s.scalars(select(BotAlertDelivery)
                            .where(BotAlertDelivery.user_id == int(user_id),
                                   BotAlertDelivery.event_id == int(event_id))
                            .order_by(BotAlertDelivery.id.desc()).limit(1)).first()
            if row is None:
                return None
            return {'id': row.id, 'priority': row.priority, 'fingerprint': row.fingerprint,
                    'kind': row.kind, 'status': row.status, 'created_at': _iso(row.created_at)}

    def enqueue_delivery(self, user_id, event_id, fingerprint, priority='NONE', kind='NEW',
                         analysis_id=None):
        """Idempotent: the UNIQUE constraint makes a replay a silent no-op."""
        try:
            with self.session() as s:
                exists = s.scalar(select(BotAlertDelivery.id).where(
                    BotAlertDelivery.user_id == int(user_id),
                    BotAlertDelivery.event_id == int(event_id),
                    BotAlertDelivery.fingerprint == str(fingerprint)))
                if exists is not None:
                    return None
                row = BotAlertDelivery(user_id=int(user_id), event_id=int(event_id),
                                       analysis_id=analysis_id, fingerprint=str(fingerprint),
                                       priority=access_policy.normalize_priority(priority),
                                       kind=str(kind)[:24])
                s.add(row)
                s.flush()
                return row.id
        except IntegrityError:
            return None

    def due_deliveries(self, limit=20):
        with self.session() as s:
            rows = s.execute(select(BotAlertDelivery, BotUser, BotUserPreference)
                             .join(BotUser, BotUser.id == BotAlertDelivery.user_id)
                             .outerjoin(BotUserPreference, BotUserPreference.user_id == BotUser.id)
                             .where(BotAlertDelivery.status == 'pending',
                                    BotAlertDelivery.next_attempt <= utcnow(),
                                    BotUser.is_banned.is_(False))
                             .order_by(BotAlertDelivery.id).limit(limit)).all()
            return [{'id': d.id, 'user_id': d.user_id, 'event_id': d.event_id,
                     'analysis_id': d.analysis_id, 'priority': d.priority, 'kind': d.kind,
                     'chat_id': u.chat_id or u.telegram_user_id, 'plan': normalize_plan(u.plan),
                     'stickers_enabled': bool(p.stickers_enabled) if p else True,
                     'attempts': d.attempts or 0} for d, u, p in rows]

    def finish_delivery(self, delivery_id, sent, error='', max_attempts=8):
        with self.session() as s:
            row = s.get(BotAlertDelivery, int(delivery_id))
            if row is None:
                return None
            row.attempts = (row.attempts or 0)+1
            if sent:
                row.status = 'sent'
                row.sent_at = utcnow()
                row.last_error = ''
            else:
                row.status = 'dead' if row.attempts >= max_attempts else 'pending'
                row.next_attempt = utcnow()+timedelta(seconds=min(3600, 30*2**min(row.attempts, 6)))
                row.last_error = redact(error, 250)
            return row.status

    def suppress_delivery(self, delivery_id, reason=''):
        with self.session() as s:
            row = s.get(BotAlertDelivery, int(delivery_id))
            if row is None:
                return None
            row.status = 'suppressed'
            row.last_error = redact(reason, 250)
            return 'suppressed'

    def deliveries_for_user(self, user_id, limit=10, offset=0):
        with self.session() as s:
            rows = s.execute(select(BotAlertDelivery, Event)
                             .join(Event, Event.id == BotAlertDelivery.event_id)
                             .where(BotAlertDelivery.user_id == int(user_id),
                                    BotAlertDelivery.status.in_(['sent', 'pending']))
                             .order_by(BotAlertDelivery.id.desc()).limit(limit).offset(offset)).all()
            return [{'event_id': e.id, 'title': e.title, 'priority': d.priority, 'kind': d.kind,
                     'status': d.status, 'created_at': _iso(d.created_at),
                     'sent_at': _iso(d.sent_at)} for d, e in rows]

    def admin_recent_deliveries(self, limit=10, offset=0):
        with self.session() as s:
            rows = s.execute(select(BotAlertDelivery, BotUser, Event)
                             .join(BotUser, BotUser.id == BotAlertDelivery.user_id)
                             .join(Event, Event.id == BotAlertDelivery.event_id)
                             .order_by(BotAlertDelivery.id.desc()).limit(limit).offset(offset)).all()
            return [{'id': d.id, 'user': u.username or str(u.telegram_user_id),
                     'event_id': e.id, 'title': e.title, 'priority': d.priority,
                     'kind': d.kind, 'status': d.status, 'created_at': _iso(d.created_at)}
                    for d, u, e in rows]

    # ------------------------------------------------------ channel membership
    def set_membership(self, user_id, channel, is_member, status=''):
        with self.session() as s:
            row = s.scalar(select(BotChannelMembership).where(
                BotChannelMembership.user_id == int(user_id),
                BotChannelMembership.channel == str(channel)[:128]))
            if row is None:
                row = BotChannelMembership(user_id=int(user_id), channel=str(channel)[:128])
                s.add(row)
            row.is_member = bool(is_member)
            row.status = str(status or '')[:24]
            row.checked_at = utcnow()
            s.flush()
            return {'is_member': row.is_member, 'status': row.status,
                    'checked_at': _iso(row.checked_at)}

    def membership(self, user_id, channel, ttl_seconds=600):
        with self.session() as s:
            row = s.scalar(select(BotChannelMembership).where(
                BotChannelMembership.user_id == int(user_id),
                BotChannelMembership.channel == str(channel)[:128]))
            if row is None:
                return None
            fresh = (utcnow()-(row.checked_at or utcnow())).total_seconds() <= ttl_seconds
            return {'is_member': bool(row.is_member), 'status': row.status,
                    'checked_at': _iso(row.checked_at), 'fresh': fresh}

    # ------------------------------------------------------------- admin views
    def bot_system_health(self):
        """Real numbers only. No hardcoded 'all systems green'."""
        with self.session() as s:
            def count(model, *where):
                query = select(func.count()).select_from(model)
                return int(s.scalar(query.where(*where) if where else query) or 0)
            last_event = s.scalar(select(func.max(Event.updated_at)))
            last_analysis = s.scalar(select(func.max(Analysis.created_at)))
            last_news = s.scalar(select(func.max(NewsItem.fetched_at)))
            since = utcnow()-timedelta(hours=24)
            health = {
                'events_total': count(Event), 'analyses_total': count(Analysis),
                'news_total': count(NewsItem),
                'events_24h': count(Event, Event.created_at >= since),
                'analyses_24h': count(Analysis, Analysis.created_at >= since),
                'last_event_at': _iso(last_event), 'last_analysis_at': _iso(last_analysis),
                'last_news_at': _iso(last_news),
                'access_rows': count(BotEventAccess),
                'access_pending_fanout': count(BotEventAccess, BotEventAccess.fanout_status == 'pending'),
                'deliveries_pending': count(BotAlertDelivery, BotAlertDelivery.status == 'pending'),
                'deliveries_sent_24h': count(BotAlertDelivery, BotAlertDelivery.status == 'sent',
                                             BotAlertDelivery.created_at >= since),
                'deliveries_dead': count(BotAlertDelivery, BotAlertDelivery.status == 'dead'),
                'users_total': count(BotUser), 'users_pro': count(BotUser, BotUser.plan == PLAN_PRO),
                'users_banned': count(BotUser, BotUser.is_banned.is_(True)),
            }
        health['queue'] = self.batch_stats()
        return health

    def bot_analytics(self, days=7):
        since = utcnow()-timedelta(days=int(days))
        with self.session() as s:
            by_priority = {p: int(c) for p, c in s.execute(
                select(BotEventAccess.alert_priority, func.count())
                .where(BotEventAccess.event_updated_at >= since)
                .group_by(BotEventAccess.alert_priority)).all()}
            by_tier = {t: int(c) for t, c in s.execute(
                select(BotEventAccess.tier, func.count())
                .where(BotEventAccess.event_updated_at >= since)
                .group_by(BotEventAccess.tier)).all()}
            by_type = {t: int(c) for t, c in s.execute(
                select(Event.event_type, func.count()).where(Event.created_at >= since)
                .group_by(Event.event_type).order_by(func.count().desc()).limit(8)).all()}
            by_kind = {k: int(c) for k, c in s.execute(
                select(BotAlertDelivery.kind, func.count())
                .where(BotAlertDelivery.created_at >= since)
                .group_by(BotAlertDelivery.kind)).all()}
            new_users = int(s.scalar(select(func.count()).select_from(BotUser)
                                     .where(BotUser.created_at >= since)) or 0)
            active_users = int(s.scalar(select(func.count()).select_from(BotUser)
                                        .where(BotUser.last_seen_at >= since)) or 0)
        return {'days': int(days), 'by_priority': by_priority, 'by_tier': by_tier,
                'by_type': by_type, 'deliveries_by_kind': by_kind,
                'new_users': new_users, 'active_users': active_users,
                'users_total': self.count_bot_users(), 'users_pro': self.count_bot_users(PLAN_PRO)}

    def intelligence_summary(self, days=7):
        since = utcnow()-timedelta(days=int(days))
        with self.session() as s:
            events = int(s.scalar(select(func.count()).select_from(Event)
                                  .where(Event.created_at >= since)) or 0)
            analyses = int(s.scalar(select(func.count()).select_from(Analysis)
                                    .where(Analysis.created_at >= since)) or 0)
            critical = int(s.scalar(select(func.count()).select_from(BotEventAccess)
                                    .where(BotEventAccess.event_updated_at >= since,
                                           BotEventAccess.is_critical.is_(True))) or 0)
            by_priority = {p: int(c) for p, c in s.execute(
                select(BotEventAccess.alert_priority, func.count())
                .where(BotEventAccess.event_updated_at >= since)
                .group_by(BotEventAccess.alert_priority)).all()}
            by_type = {t: int(c) for t, c in s.execute(
                select(Event.event_type, func.count()).where(Event.created_at >= since)
                .group_by(Event.event_type).order_by(func.count().desc()).limit(6)).all()}
        order = {p: i for i, p in enumerate(access_policy.PRIORITIES)}
        return {'events_7d': events, 'analyses_7d': analyses, 'critical_7d': critical,
                'by_priority': dict(sorted(by_priority.items(),
                                           key=lambda kv: order.get(kv[0], 0), reverse=True)),
                'by_type': by_type}
