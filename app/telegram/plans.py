"""Exactly two plans. No FREE / ELITE / PREMIUM tier exists anywhere.

Single source of truth for "which plan may do what". Pure data + pure
functions: no Telegram, no DB, no settings import. Handlers, the dispatcher and
the admin panel ask this module instead of re-implementing `if plan == ...`.
"""
from __future__ import annotations

PLAN_NORMAL = 'NORMAL'
PLAN_PRO = 'PRO'
PLANS = (PLAN_NORMAL, PLAN_PRO)

# Subscription lifecycle for PRO. NORMAL is the default account and never
# carries a subscription row that can expire.
STATUS_ACTIVE = 'ACTIVE'
STATUS_EXPIRED = 'EXPIRED'
STATUS_CANCELLED = 'CANCELLED'
SUBSCRIPTION_STATUSES = (STATUS_ACTIVE, STATUS_EXPIRED, STATUS_CANCELLED)

# Feature keys used by require_feature(). A new PRO capability is a new key
# here, not a new branch inside a handler.
FEATURE_NEWS_LOW = 'news_low'                  # low-importance news browser
FEATURE_NEWS_ALL = 'news_all'                  # every event, every priority
FEATURE_FULL_ANALYSIS = 'full_analysis'
FEATURE_SEARCH = 'search'
FEATURE_WATCHLIST = 'watchlist'
FEATURE_CUSTOM_FILTERS = 'custom_filters'
FEATURE_REALTIME = 'realtime'
FEATURE_ADVANCED_INTELLIGENCE = 'advanced_intelligence'
FEATURE_RELATED_EVENTS = 'related_events'
FEATURE_CRITICAL_ALERTS = 'critical_alerts'
FEATURE_SOURCES = 'sources'
FEATURE_MY_ALERTS = 'my_alerts'                # own delivery history (both plans)

PRO_FEATURES = frozenset({
    FEATURE_NEWS_LOW, FEATURE_NEWS_ALL, FEATURE_FULL_ANALYSIS, FEATURE_SEARCH,
    FEATURE_WATCHLIST, FEATURE_CUSTOM_FILTERS, FEATURE_REALTIME,
    FEATURE_ADVANCED_INTELLIGENCE, FEATURE_RELATED_EVENTS,
    FEATURE_CRITICAL_ALERTS, FEATURE_SOURCES, FEATURE_MY_ALERTS,
})
NORMAL_FEATURES = frozenset({FEATURE_NEWS_LOW, FEATURE_MY_ALERTS})

PLAN_FEATURES = {PLAN_NORMAL: NORMAL_FEATURES, PLAN_PRO: PRO_FEATURES}
PLAN_LABELS = {PLAN_NORMAL: 'NeuroPulse', PLAN_PRO: 'NeuroPulse PRO'}


def normalize_plan(value) -> str:
    """Anything unrecognised degrades to NORMAL: access is never granted by typo."""
    plan = str(value or '').strip().upper()
    return plan if plan in PLANS else PLAN_NORMAL


def is_pro(plan) -> bool:
    return normalize_plan(plan) == PLAN_PRO


def has_feature(plan, feature: str) -> bool:
    return feature in PLAN_FEATURES[normalize_plan(plan)]


def features(plan) -> frozenset:
    return PLAN_FEATURES[normalize_plan(plan)]
