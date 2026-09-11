"""Central User Access Policy: who may see which event.

THE ONE RULE OF THIS FILE
-------------------------
Access is derived from what NeuroPulse already decided, never from a manual
per-article `premium = true` flag:

    AI / Heavy Analysis  ->  Event Importance
    Alert Policy         ->  Alert Priority
    THIS FILE            ->  User Access Tier

Three concepts stay strictly separate:

  * Event Importance  -> how material the event itself is (1..10)
  * Price Impact      -> whether an asset is likely to move (LOW..EXTREME/UNKNOWN)
  * User Access Tier  -> whether NORMAL may see it, or PRO only

Price Impact is recorded for display and is deliberately NOT an input to the
gate. importance=8 with price_impact=LOW is still an important event: it stays
hidden from NORMAL. Anything that would let asset magnitude decide visibility
belongs in impact_policy, not here.

Thresholds come from config (BOT_NORMAL_MAX_IMPORTANCE / BOT_NORMAL_MAX_PRIORITY)
and default to values derived from the existing pipeline policy rather than
hardcoded constants: see AccessThresholds.from_settings.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..pipeline import alert_policy
from .plans import PLAN_NORMAL, PLAN_PRO, normalize_plan

POLICY_VERSION = 'bot-access-policy-v1'

# Two access tiers. This is NOT a plan and NOT a priority: it is the visibility
# label the policy attaches to an event.
TIER_PUBLIC = 'PUBLIC'      # NORMAL and PRO
TIER_PRO_ONLY = 'PRO_ONLY'  # PRO only; NORMAL may at most see a locked teaser
TIERS = (TIER_PUBLIC, TIER_PRO_ONLY)

PRIORITIES = tuple(alert_policy.PRIORITIES)   # NONE, LOW, NORMAL, HIGH, CRITICAL
PRIORITY_NONE = 'NONE'
PRIORITY_CRITICAL = 'CRITICAL'

LOCKED_TEASER = '🔒 Important event available for PRO users'
UPGRADE_HINT = 'Upgrade to PRO to unlock every event, full analysis and real-time alerts.'


def priority_rank(priority) -> int:
    """Rank on the pipeline's own ladder. Unknown values rank as NONE."""
    return alert_policy.rank(normalize_priority(priority))


def normalize_priority(priority) -> str:
    value = str(priority or PRIORITY_NONE).strip().upper()
    return value if value in PRIORITIES else PRIORITY_NONE


@dataclass(frozen=True)
class AccessThresholds:
    """Configurable knobs. Nothing here is hardcoded at the call site."""
    normal_max_importance: float = 5.0
    normal_max_priority: str = 'LOW'
    show_locked_teaser: bool = True
    critical_alerts_for_normal: bool = False
    critical_alert_min_priority: str = PRIORITY_CRITICAL
    normal_max_age_days: int = 7

    @classmethod
    def from_settings(cls, settings) -> 'AccessThresholds':
        if settings is None:
            return cls()
        return cls(
            normal_max_importance=float(getattr(settings, 'bot_normal_max_importance', cls.normal_max_importance)),
            normal_max_priority=normalize_priority(getattr(settings, 'bot_normal_max_priority', cls.normal_max_priority)),
            show_locked_teaser=bool(getattr(settings, 'bot_normal_locked_teaser', cls.show_locked_teaser)),
            critical_alerts_for_normal=bool(getattr(settings, 'bot_critical_alerts_for_normal', cls.critical_alerts_for_normal)),
            critical_alert_min_priority=normalize_priority(
                getattr(settings, 'bot_critical_alert_min_priority', cls.critical_alert_min_priority)),
            normal_max_age_days=int(getattr(settings, 'bot_news_max_age_days', cls.normal_max_age_days)),
        )

    def as_dict(self) -> dict:
        return {'policy_version': POLICY_VERSION,
                'normal_max_importance': self.normal_max_importance,
                'normal_max_priority': self.normal_max_priority,
                'show_locked_teaser': self.show_locked_teaser,
                'critical_alerts_for_normal': self.critical_alerts_for_normal,
                'critical_alert_min_priority': self.critical_alert_min_priority,
                'normal_max_age_days': self.normal_max_age_days}


@dataclass(frozen=True)
class EventAccess:
    """Access verdict for one event. `price_impact` is carried, never used."""
    tier: str
    importance: float
    alert_priority: str
    price_impact: str = alert_policy.UNKNOWN
    novelty: str = 'NEW'
    is_critical: bool = False
    reasons: tuple = field(default_factory=tuple)

    @property
    def visible_to_normal(self) -> bool:
        return self.tier == TIER_PUBLIC

    @property
    def pro_only(self) -> bool:
        return self.tier == TIER_PRO_ONLY

    def as_dict(self) -> dict:
        return {'policy_version': POLICY_VERSION, 'tier': self.tier,
                'importance': round(float(self.importance), 2),
                'alert_priority': self.alert_priority, 'price_impact': self.price_impact,
                'novelty': self.novelty, 'is_critical': self.is_critical,
                'reasons': list(self.reasons)}


def classify(importance, alert_priority, is_critical=False, price_impact=alert_policy.UNKNOWN,
             novelty='NEW', thresholds: AccessThresholds = None) -> EventAccess:
    """Turn real pipeline output into a User Access Tier.

    NORMAL keeps an event only when BOTH signals say "not important":
      * event importance <= BOT_NORMAL_MAX_IMPORTANCE, and
      * alert priority   <= BOT_NORMAL_MAX_PRIORITY, and
      * the analyst did not flag it critical.
    Everything else is PRO_ONLY. Price impact never enters this decision.
    """
    t = thresholds or AccessThresholds()
    priority = normalize_priority(alert_priority)
    try:
        score = float(importance or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    reasons = []

    importance_ok = score <= t.normal_max_importance
    priority_ok = priority_rank(priority) <= priority_rank(t.normal_max_priority)
    critical_flag = bool(is_critical)

    if not importance_ok:
        reasons.append(f'importance {score:.1f} > NORMAL ceiling {t.normal_max_importance:.1f}')
    if not priority_ok:
        reasons.append(f'alert priority {priority} > NORMAL ceiling {t.normal_max_priority}')
    if critical_flag:
        reasons.append('analyst flagged the event as critical')

    tier = TIER_PUBLIC if (importance_ok and priority_ok and not critical_flag) else TIER_PRO_ONLY
    if tier == TIER_PUBLIC:
        reasons.append('low importance and low alert priority: visible to NORMAL')
    if str(price_impact).upper() in {'LOW', alert_policy.UNKNOWN} and tier == TIER_PRO_ONLY:
        reasons.append('price impact is not an access input; importance/priority decided this')
    return EventAccess(tier=tier, importance=score, alert_priority=priority,
                       price_impact=str(price_impact or alert_policy.UNKNOWN).upper(),
                       novelty=str(novelty or 'NEW').upper(), is_critical=critical_flag,
                       reasons=tuple(reasons))


def classify_pipeline_output(heavy=None, alert=None, event_importance=None,
                             thresholds: AccessThresholds = None) -> EventAccess:
    """Adapter over the shapes the pipeline already produces.

    `heavy` is the Heavy Analysis dict (impact_policy.apply_policy output) and
    `alert` is alert_policy.AlertDecision.as_dict(). Both are optional: an event
    that never reached Heavy Analysis has no alert decision, which correctly
    means priority NONE, i.e. news the Alert Policy did not consider important.
    """
    heavy = heavy or {}
    alert = alert or heavy.get('alert') or {}
    breakdown = alert.get('breakdown') or {}
    candidates = [event_importance, heavy.get('event_importance'), breakdown.get('importance')]
    importance = 0.0
    for value in candidates:
        try:
            importance = max(importance, float(value or 0.0))
        except (TypeError, ValueError):
            continue
    impact = breakdown.get('price_impact')
    if not impact:
        impact = alert_policy.price_impact_summary(heavy.get('assets') or {})['top']
    return classify(importance=importance,
                    alert_priority=alert.get('priority', PRIORITY_NONE),
                    is_critical=bool(heavy.get('is_critical')),
                    price_impact=impact,
                    novelty=breakdown.get('novelty') or heavy.get('novelty') or 'NEW',
                    thresholds=thresholds)


# ---------------------------------------------------------------- read access
def can_see_event(plan, access: EventAccess) -> bool:
    """Server-side visibility check. PRO sees everything; NORMAL only PUBLIC."""
    if normalize_plan(plan) == PLAN_PRO:
        return True
    return access.visible_to_normal


def can_see_full_analysis(plan) -> bool:
    return normalize_plan(plan) == PLAN_PRO


def can_see_teaser(plan, access: EventAccess, thresholds: AccessThresholds = None) -> bool:
    """NORMAL may learn that something exists, never what it says."""
    t = thresholds or AccessThresholds()
    return normalize_plan(plan) == PLAN_NORMAL and access.pro_only and t.show_locked_teaser


def visible_tiers(plan) -> tuple:
    """Tiers a plan may read. Used to build the SQL filter server-side."""
    return TIERS if normalize_plan(plan) == PLAN_PRO else (TIER_PUBLIC,)


# ------------------------------------------------------------- push delivery
def critical_recipient_plans(thresholds: AccessThresholds = None) -> tuple:
    """Which plans receive a CRITICAL Telegram push. Configurable, not implicit."""
    t = thresholds or AccessThresholds()
    return (PLAN_PRO, PLAN_NORMAL) if t.critical_alerts_for_normal else (PLAN_PRO,)


def should_push(plan, access: EventAccess, thresholds: AccessThresholds = None,
                user_min_priority=None, realtime_enabled=True) -> bool:
    """Push eligibility for one user, before anti-spam and rate limiting.

    PRO gets real-time delivery for anything the Alert Policy raised to the
    user's own minimum priority. NORMAL gets pushes only for CRITICAL, and only
    when the product policy enables it; the message body still hides PRO detail.
    """
    t = thresholds or AccessThresholds()
    plan = normalize_plan(plan)
    priority = access.alert_priority
    if priority == PRIORITY_NONE:
        return False
    floor = normalize_priority(user_min_priority or 'LOW')
    if plan == PLAN_PRO:
        if not realtime_enabled:
            # A muted PRO user still receives genuine CRITICAL events.
            return priority_rank(priority) >= priority_rank(PRIORITY_CRITICAL)
        return priority_rank(priority) >= priority_rank(floor)
    if PLAN_NORMAL not in critical_recipient_plans(t):
        return False
    return priority_rank(priority) >= priority_rank(t.critical_alert_min_priority)


def alignment_notes(settings) -> list:
    """Sanity-check the bot thresholds against the pipeline policy already in use.

    Returned as warnings, never as a crash: the pipeline owns these numbers.
    """
    notes = []
    if settings is None:
        return notes
    t = AccessThresholds.from_settings(settings)
    heavy_floor = float(getattr(settings, 'heavy_min_importance', 7.0))
    critical_floor = float(getattr(settings, 'critical_min_importance', heavy_floor))
    alert_floor = normalize_priority(getattr(settings, 'alert_min_priority', 'NORMAL'))
    if t.normal_max_importance >= heavy_floor:
        notes.append(f'BOT_NORMAL_MAX_IMPORTANCE ({t.normal_max_importance}) is at or above '
                     f'HEAVY_MIN_IMPORTANCE ({heavy_floor}): analysed events would leak to NORMAL')
    if t.normal_max_importance > critical_floor:
        notes.append(f'BOT_NORMAL_MAX_IMPORTANCE ({t.normal_max_importance}) exceeds '
                     f'CRITICAL_MIN_IMPORTANCE ({critical_floor}): critical-class events could reach NORMAL')
    if priority_rank(t.normal_max_priority) >= priority_rank(alert_floor):
        notes.append(f'BOT_NORMAL_MAX_PRIORITY ({t.normal_max_priority}) is at or above '
                     f'ALERT_MIN_PRIORITY ({alert_floor}): alerting events would be public')
    if priority_rank(t.critical_alert_min_priority) < priority_rank('HIGH'):
        notes.append(f'BOT_CRITICAL_ALERT_MIN_PRIORITY ({t.critical_alert_min_priority}) is below HIGH: '
                     'non-critical events would be pushed as critical')
    return notes
