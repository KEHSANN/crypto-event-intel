"""Subscription, entitlement and per-user alert routing decisions.

Pure functions over plain dicts so every rule is unit-testable without a bot,
a database or a network. Nothing here talks to the pipeline: it only decides who
receives an alert that the pipeline already approved.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .config import (F_ADVANCED, F_CUSTOM_FILTERS, F_PRIORITY_CRITICAL, F_REALTIME,
                     F_SEARCH, F_WATCHLIST, PRIORITIES)

STATUS_ACTIVE = 'ACTIVE'
STATUS_EXPIRED = 'EXPIRED'
STATUS_TRIAL = 'TRIAL'
STATUS_NONE = 'NONE'
STATUS_BANNED = 'BANNED'

KIND_ALERT = 'ALERT'
KIND_WATCHLIST = 'WATCHLIST'

# UI-level asset buckets (Settings -> Assets).
ASSET_GROUPS = ('BTC', 'ETH', 'STABLES', 'OTHER')
STABLES = frozenset({'USDT', 'USDC', 'DAI', 'TUSD', 'FDUSD', 'PYUSD', 'USDE', 'BUSD', 'USDS'})

# UI-level event buckets (Settings -> Event Types) mapped from pipeline event types.
EVENT_GROUPS = ('SECURITY', 'REGULATION', 'ETF', 'INSTITUTIONAL', 'PARTNERSHIP',
                'LISTING', 'MACRO', 'OTHER')
EVENT_GROUP_MAP = {
    'EXCHANGE_HACK': 'SECURITY', 'SECURITY_INCIDENT': 'SECURITY',
    'REGULATION': 'REGULATION', 'LEGAL_ACTION': 'REGULATION',
    'ETF_APPROVAL': 'ETF', 'ETF_FLOWS': 'ETF',
    'INSTITUTIONAL_ADOPTION': 'INSTITUTIONAL', 'FUNDING': 'INSTITUTIONAL',
    'PARTNERSHIP': 'PARTNERSHIP', 'EXCHANGE_LISTING': 'LISTING',
    'MACRO': 'MACRO', 'STABLECOIN': 'MACRO',
}


def rank(priority):
    priority = str(priority or 'NONE').upper()
    return PRIORITIES.index(priority) if priority in PRIORITIES else 0


def highest(a, b):
    return a if rank(a) >= rank(b) else b


def asset_group(ticker):
    ticker = str(ticker or '').upper()
    if ticker == 'BTC':
        return 'BTC'
    if ticker == 'ETH':
        return 'ETH'
    if ticker in STABLES:
        return 'STABLES'
    return 'OTHER'


def event_group(event_type):
    return EVENT_GROUP_MAP.get(str(event_type or '').upper(), 'OTHER')


def _as_datetime(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace('Z', ''))
        except ValueError:
            return None
    return None


@dataclass(frozen=True)
class SubscriptionState:
    status: str
    plan: str
    expires_at: object = None
    days_left: int = 0
    active: bool = False

    def as_dict(self):
        return {'status': self.status, 'plan': self.plan, 'active': self.active,
                'days_left': self.days_left,
                'expires_at': self.expires_at.isoformat() if isinstance(self.expires_at, datetime) else None}


def subscription_state(user, now=None, default_plan='FREE'):
    """What the user's subscription is right now, decided on the stored dates."""
    now = now or datetime.utcnow()
    user = user or {}
    plan = str(user.get('plan') or default_plan).upper()
    status = str(user.get('status') or STATUS_ACTIVE).upper()
    expires = _as_datetime(user.get('subscription_expires_at'))
    if status == STATUS_BANNED:
        return SubscriptionState(STATUS_BANNED, plan, expires, 0, False)
    if plan == 'FREE' or not plan:
        return SubscriptionState(STATUS_ACTIVE, 'FREE', expires, 0, True)
    if expires is None:
        # A paid plan without an end date is treated as open-ended, on purpose:
        # manual admin grants should not silently expire.
        return SubscriptionState(STATUS_ACTIVE, plan, None, 0, True)
    if expires <= now:
        return SubscriptionState(STATUS_EXPIRED, plan, expires, 0, False)
    days = max(0, int((expires - now).total_seconds() // 86400))
    trial = bool(user.get('is_trial'))
    return SubscriptionState(STATUS_TRIAL if trial else STATUS_ACTIVE, plan, expires, days, True)


def effective_plan(user, config, now=None):
    """Plan whose limits apply right now. Expired paid plans fall back to FREE."""
    state = subscription_state(user, now, config.default_plan)
    if state.active and state.plan in config.plans:
        return config.plan(state.plan)
    return config.plan('FREE')


def has_feature(user, feature, config, now=None):
    return effective_plan(user, config, now).has(feature)


def min_priority_for(user, plan_spec):
    """Plan floor and user preference combined: the stricter one wins."""
    pref = str((user or {}).get('min_priority') or '').upper()
    floor = plan_spec.min_priority if plan_spec else 'NORMAL'
    if pref in PRIORITIES and pref != 'NONE':
        return highest(floor, pref)
    return floor


def asset_matches(prefs, assets):
    """Empty preference means every asset. UNKNOWN exposure is never filtered out."""
    prefs = {str(p).upper() for p in (prefs or []) if p}
    if not prefs:
        return True
    groups = {asset_group(a) for a in (assets or [])}
    if not groups:
        return True                      # unknown exposure is not a reason to hide
    return bool(groups & prefs)


def type_matches(prefs, event_type):
    prefs = {str(p).upper() for p in (prefs or []) if p}
    if not prefs:
        return True
    return event_group(event_type) in prefs


@dataclass(frozen=True)
class Routing:
    deliver: bool
    kind: str = KIND_ALERT
    delay_minutes: int = 0
    reason: str = ''
    plan: str = 'FREE'
    tags: tuple = field(default_factory=tuple)

    def as_dict(self):
        return {'deliver': self.deliver, 'kind': self.kind, 'delay_minutes': self.delay_minutes,
                'reason': self.reason, 'plan': self.plan, 'tags': list(self.tags)}


def route_alert(user, meta, config, *, now=None, sent_today=0, watch_hit=False):
    """Decide whether THIS user receives THIS alert, and after how long.

    `meta` is the alert envelope built from the analysis row:
        {'priority', 'event_type', 'assets', 'importance', 'event_id', 'is_critical'}
    A watchlist hit bypasses priority/asset/type filters but never bypasses the
    account state, the master alert switch or the plan's daily cap.
    """
    now = now or datetime.utcnow()
    user = user or {}
    meta = meta or {}
    state = subscription_state(user, now, config.default_plan)
    plan = effective_plan(user, config, now)

    if state.status == STATUS_BANNED:
        return Routing(False, reason='banned', plan=plan.code)
    if str(user.get('status') or STATUS_ACTIVE).upper() in {'BLOCKED', 'DELETED'}:
        return Routing(False, reason='unreachable', plan=plan.code)
    if not bool(user.get('alerts_enabled', True)):
        return Routing(False, reason='alerts_disabled', plan=plan.code)

    kind = KIND_WATCHLIST if watch_hit else KIND_ALERT
    tags = []
    if not watch_hit:
        floor = min_priority_for(user, plan)
        if rank(meta.get('priority')) < rank(floor):
            return Routing(False, reason='below_min_priority:' + floor, plan=plan.code)
        if not type_matches(user.get('preferred_event_types'), meta.get('event_type')):
            return Routing(False, reason='event_type_filtered', plan=plan.code)
        if not asset_matches(user.get('preferred_assets'), meta.get('assets')):
            return Routing(False, reason='asset_filtered', plan=plan.code)
    else:
        tags.append('watchlist')

    cap = int(plan.daily_alert_limit or 0)
    critical = str(meta.get('priority') or '').upper() == 'CRITICAL'
    if cap and sent_today >= cap and not (critical and plan.has(F_PRIORITY_CRITICAL)):
        return Routing(False, reason='daily_cap:' + str(cap), plan=plan.code)

    delay = 0 if plan.has(F_REALTIME) else max(0, int(plan.delay_minutes or 0))
    if delay and critical and plan.has(F_PRIORITY_CRITICAL):
        delay = 0
    if delay:
        tags.append('delayed')
    return Routing(True, kind=kind, delay_minutes=delay, reason='ok', plan=plan.code, tags=tuple(tags))


def due_at(now, delay_minutes):
    return now + timedelta(minutes=max(0, int(delay_minutes or 0)))


def plan_badge(plan_spec, state):
    """Short subscription badge for the dashboard header."""
    if state.status == STATUS_EXPIRED:
        return '⌛ EXPIRED'
    if state.status == STATUS_BANNED:
        return '🚫 SUSPENDED'
    label = (plan_spec.code if plan_spec else 'FREE')
    emoji = (plan_spec.emoji if plan_spec else '🆓')
    if state.days_left and state.plan != 'FREE':
        return f'{emoji} {label} · {state.days_left}d left'
    return f'{emoji} {label}'


FEATURE_LABELS = {
    F_REALTIME: 'Real-time alerts',
    F_SEARCH: 'Event search',
    F_WATCHLIST: 'Watchlist',
    F_CUSTOM_FILTERS: 'Custom filters',
    F_ADVANCED: 'Advanced intelligence',
    F_PRIORITY_CRITICAL: 'Critical priority routing',
}
